"""HTTPS for other devices: a phone installs the app (and gets its notifications) only from a
secure address. The app makes its own certificate authority, once, and signs with it a
certificate for its addresses in the chosen networks; each phone trusts that authority once
(Settings → Other devices: the certificate and the steps for iPhone and Android).

The authority can only vouch for private addresses and local names (a name constraint), so its
key, if it ever leaked, couldn't be used to pass for any website on the phones that trust it. Its
key stays in the data folder's https/ (readable only by this user, never in a backup). The
server's certificate is made again when an address isn't in it any more, and a month before it
expires (it lasts 397 days, what Apple's phones accept)."""

import datetime
import hashlib
import ipaddress
import logging
import os
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

log = logging.getLogger(__name__)

FOLDER = "https"
CA_NAME = "ha-coap fleet manager"
CA_DAYS = 3650
SERVER_DAYS = 397
RENEW_DAYS = 30
PORT_OFFSET = 1  # HTTPS listens on the app's port + 1 (8711), plain HTTP stays on its port
# What the authority may vouch for: private and ZeroTier/Tailscale-style addresses, and local names
PERMITTED_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.0/8",
                      "fc00::/7", "::1/128")
PERMITTED_DOMAINS = ("local", "home.arpa", "lan", "localhost", "internal")


def _write_private(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass  # Windows: the per-user data folder is already private
    tmp.replace(path)


def _host_label():
    """This computer's name as one label ("hacoap"), or '' when it isn't a usable DNS name."""
    name = socket.gethostname().split(".")[0].lower()
    valid = name and len(name) <= 63 and all(c.isalnum() or c == "-" for c in name) and not name.startswith("-")
    return name if valid else ""


def _common_name(text, fallback):
    """A certificate's common name: at most 64 characters (a long computer name: the fallback)."""
    return text if len(text) <= 64 else fallback


class Certificates:
    """The authority and the server's certificate, in data_dir/https/."""

    def __init__(self, data_dir, now=None):
        self.folder = Path(data_dir) / FOLDER
        self._now = now or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self._ca = None  # (key, certificate)

    @property
    def cert_file(self):
        return self.folder / "server.pem"

    @property
    def key_file(self):
        return self.folder / "server-key.pem"

    # ------------------------------------------------------------ the authority

    def authority(self):
        """(key, certificate), made the first time."""
        if self._ca is not None:
            return self._ca
        key_path, cert_path = self.folder / "ca-key.pem", self.folder / "ca.pem"
        if key_path.exists() and cert_path.exists():
            key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            self._ca = (key, cert)
            return self._ca
        self.folder.mkdir(parents=True, exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        host = _host_label()
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, _common_name(f"{CA_NAME}{f' ({host})' if host else ''}", CA_NAME)),
                          x509.NameAttribute(NameOID.ORGANIZATION_NAME, CA_NAME)])
        now = self._now()
        domains = list(PERMITTED_DOMAINS) + ([host] if host and host not in PERMITTED_DOMAINS else [])
        constraints = x509.NameConstraints(
            permitted_subtrees=[x509.IPAddress(ipaddress.ip_network(n)) for n in PERMITTED_NETWORKS]
            + [x509.DNSName(d) for d in domains], excluded_subtrees=None)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(hours=1)).not_valid_after(now + datetime.timedelta(days=CA_DAYS))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                             data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                             crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
                .add_extension(constraints, critical=True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .sign(key, hashes.SHA256()))
        _write_private(key_path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        log.info("made a certificate authority for HTTPS (%s)", self.fingerprint(cert))
        self._ca = (key, cert)
        return self._ca

    def authority_der(self):
        """The authority's certificate, as a phone installs it (.crt)."""
        return self.authority()[1].public_bytes(serialization.Encoding.DER)

    @staticmethod
    def fingerprint(cert):
        """SHA-256, as phones show it: "AB:CD:..."."""
        digest = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest().upper()
        return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))

    def describe(self):
        """What the page shows about the authority (never its key)."""
        cert = self.authority()[1]
        return {"name": cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value,
                "fingerprint": self.fingerprint(cert),
                "made": cert.not_valid_before_utc.timestamp(), "expires": cert.not_valid_after_utc.timestamp()}

    # ------------------------------------------------------------ the server's certificate

    def _server(self):
        try:
            return x509.load_pem_x509_certificate(self.cert_file.read_bytes())
        except (OSError, ValueError):
            return None

    def _covers(self, cert, addresses):
        if cert is None:
            return False
        ca_cert = self.authority()[1]
        if cert.issuer != ca_cert.subject:
            return False
        try:
            cert.verify_directly_issued_by(ca_cert)
        except Exception:  # noqa: BLE001 - signed by another authority
            return False
        if cert.not_valid_after_utc - self._now() < datetime.timedelta(days=RENEW_DAYS):
            return False
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        ips = {str(ip) for ip in names.get_values_for_type(x509.IPAddress)}
        return all(a in ips for a in addresses)

    def ensure(self, addresses):
        """A server certificate for 'addresses' (and this computer's local names): made again if
        it doesn't cover them or expires within a month. True when it was made just now."""
        addresses = sorted({str(ipaddress.ip_address(a)) for a in addresses})
        if self._covers(self._server(), addresses) and self.key_file.exists():
            return False
        ca_key, ca_cert = self.authority()
        key = ec.generate_private_key(ec.SECP256R1())
        host = _host_label()
        dns = [x509.DNSName("localhost")] + ([x509.DNSName(f"{host}.local")] if host else [])
        ips = [x509.IPAddress(ipaddress.ip_address(a)) for a in addresses + ["127.0.0.1"] if a]
        unique_ips = list({str(ip.value): ip for ip in ips}.values())
        now = self._now()
        cert = (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, _common_name(f"{host or 'ha-coap'} fleet manager", "ha-coap fleet manager"))]))
                .issuer_name(ca_cert.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(hours=1)).not_valid_after(now + datetime.timedelta(days=SERVER_DAYS))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                             data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                             crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectAlternativeName(dns + unique_ips), critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                .sign(ca_key, hashes.SHA256()))
        _write_private(self.key_file, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                        serialization.NoEncryption()))
        # The chain: the server's certificate, then the authority's
        self.cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + ca_cert.public_bytes(serialization.Encoding.PEM))
        log.info("made the HTTPS certificate for %s", ", ".join(addresses) or "this computer")
        return True
