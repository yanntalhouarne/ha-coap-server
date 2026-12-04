"""The app on a phone: HTTPS with the app's own certificate authority (tls.py), and phone
notifications (push.py): the encryption, the signature, who gets which alert, and the routes."""

import asyncio
import datetime
import io
import json
import socket
import ssl
import time
import zipfile

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from hacoap_manager import backup, push, remote, tls
from hacoap_manager.app import create_app, create_services
from hacoap_manager.events import EventBus

CHANGE = {"X-HACoap": "1"}
HOME = {"network": "192.168.50.0/24", "address": "192.168.50.178", "interface": "eth0", "kind": "lan"}
SERVER = "http://192.168.50.178:8710"
PASSWORD = "correct horse battery"
ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"


# ------------------------------------------------------------------ HTTPS

def test_the_authority_vouches_only_for_private_addresses(tmp_path):
    certs = tls.Certificates(tmp_path)
    key, ca = certs.authority()
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    constraints = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert constraints.critical
    permitted = {str(n.value) for n in constraints.value.permitted_subtrees}
    assert "192.168.0.0/16" in permitted and "10.0.0.0/8" in permitted and "local" in permitted
    assert not any(n in permitted for n in ("0.0.0.0/0", "com", ""))
    # Made once: the phones that trust it keep working
    assert tls.Certificates(tmp_path).authority()[1] == ca
    assert (tmp_path / "https" / "ca-key.pem").is_file()


def test_the_server_certificate_covers_its_addresses(tmp_path):
    certs = tls.Certificates(tmp_path)
    assert certs.ensure(["192.168.50.178", "10.147.17.5"]) is True
    assert certs.ensure(["10.147.17.5", "192.168.50.178"]) is False  # the same: kept
    cert = x509.load_pem_x509_certificate(certs.cert_file.read_bytes())
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert {str(ip) for ip in names.get_values_for_type(x509.IPAddress)} >= {"192.168.50.178", "10.147.17.5", "127.0.0.1"}
    assert cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value[0].dotted_string == "1.3.6.1.5.5.7.3.1"
    assert (cert.not_valid_after_utc - cert.not_valid_before_utc).days <= 398  # what iPhones accept
    cert.verify_directly_issued_by(certs.authority()[1])
    # A new address: made again
    assert certs.ensure(["192.168.50.178", "10.147.17.5", "10.147.17.9"]) is True


def test_the_server_certificate_is_renewed_before_it_expires(tmp_path):
    later = [datetime.datetime.now(datetime.timezone.utc)]
    certs = tls.Certificates(tmp_path, now=lambda: later[0])
    certs.ensure(["192.168.50.178"])
    later[0] += datetime.timedelta(days=tls.SERVER_DAYS - 20)
    assert certs.ensure(["192.168.50.178"]) is True


@pytest.mark.parametrize("host", ["Mac-1764706532917.local", "a" * 70, "my_pc"])
def test_any_computer_name(tmp_path, monkeypatch, host):
    """A long computer name (a CI runner's) or one that isn't a DNS name: certificates all the same."""
    monkeypatch.setattr(tls.socket, "gethostname", lambda: host)
    certs = tls.Certificates(tmp_path)
    assert certs.ensure(["192.168.50.178"]) is True
    assert len(certs.describe()["name"]) <= 64


def test_a_python_client_trusting_the_authority_accepts_the_certificate(tmp_path):
    """A real TLS handshake: a client that trusts only the authority, to the server's address."""
    certs = tls.Certificates(tmp_path)
    certs.ensure(["127.0.0.1"])
    server_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server_ctx.load_cert_chain(certs.cert_file, certs.key_file)
    client_ctx = ssl.create_default_context(cadata=certs.authority_der())
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    async def run():
        async def handle(reader, writer):
            writer.write(b"ok")
            await writer.drain()
            writer.close()
        server = await asyncio.start_server(handle, sock=listener, ssl=server_ctx)
        async with server:
            reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client_ctx)
            data = await reader.read(2)
            writer.close()
            return data
    assert asyncio.run(run()) == b"ok"


async def test_the_listener_serves_https_next_to_http(tmp_path):
    services = create_services(tmp_path / "data", discover=None)
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        app = create_app(services, background_tasks=False, port=port)
        listener = remote.RemoteListener(app, port, services.certificates)
        await listener.apply(["127.0.0.1"])
        try:
            assert listener.secure == ["127.0.0.1"]
            trusted = ssl.create_default_context(cadata=services.certificates.authority_der())
            async with httpx.AsyncClient(verify=trusted) as http:
                assert (await http.get(f"https://127.0.0.1:{port + 1}/api/status")).status_code == 200
                assert (await http.get(f"http://127.0.0.1:{port}/api/status")).status_code == 200
            async with httpx.AsyncClient() as untrusting:  # the system's authorities only: refused
                with pytest.raises(httpx.ConnectError):
                    await untrusting.get(f"https://127.0.0.1:{port + 1}/api/status")
        finally:
            await listener.stop()
        assert listener.secure == []
    finally:
        services.console.close()
        services.db.close()


# ------------------------------------------------------------------ the push itself

def decrypt(body, phone_key, auth):
    """What the phone does with a push (RFC 8291): the test's way to read what the app sent."""
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    sender_public = body[21:21 + idlen]
    record = body[21 + idlen:]
    phone_public = phone_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = phone_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_public))
    ikm = push._hkdf(auth, shared, b"WebPush: info\x00" + phone_public + sender_public, 32)
    key = push._hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = push._hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    plain = AESGCM(key).decrypt(nonce, record, None)
    assert rs == push.RECORD_SIZE and plain.endswith(b"\x02")
    return plain[:-1]


def test_the_rfc_8291_example():
    u = push.unb64url
    sender = ec.derive_private_key(int.from_bytes(u("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
    body = push.encrypt(b"When I grow up, I want to be a watermelon",
                        u("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"),
                        u("BTBZMqHH6r4Tts7J_aSIgg"), sender_key=sender, salt=u("DGv6ra1nlYgDCS1FRnbzlw"))
    assert push.b64url(body) == ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmY"
                                 "WAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexS"
                                 "gSxsj_Qulcy4a-fN")


class FakePushService:
    """A push service: keeps what it was sent, answers with 'status'."""

    def __init__(self):
        self.sent = []
        self.status = 201

    def __call__(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        self.sent.append(request)
        return httpx.Response(self.status, text="")


def a_phone(endpoint=ENDPOINT):
    key = ec.generate_private_key(ec.SECP256R1())
    auth = b"0123456789abcdef"
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return key, auth, {"endpoint": endpoint, "keys": {"p256dh": push.b64url(public), "auth": push.b64url(auth)}}


def read_push(service, request, phone_key, auth):
    # Signed with the app's key, for the push service's origin
    scheme, rest = request.headers["authorization"].split(" ", 1)
    fields = dict(part.strip().split("=", 1) for part in rest.split(","))
    assert scheme == "vapid" and fields["k"] == service.public_key()
    header, claims, signature = fields["t"].split(".")
    claims_json = json.loads(push.unb64url(claims))
    assert claims_json["aud"] == "https://fcm.googleapis.com" and claims_json["exp"] > time.time()
    assert claims_json["sub"].startswith(("https://", "mailto:"))
    raw = push.unb64url(signature)
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), push.unb64url(service.public_key()))
    public.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                  f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert request.headers["content-encoding"] == "aes128gcm" and int(request.headers["ttl"]) > 0
    return json.loads(decrypt(request.content, phone_key, auth))


def alert(kind, key, message, device_id="aa"):
    return {"id": 1, "key": key, "kind": kind, "device_id": device_id, "message": message, "raised": time.time()}


async def test_a_phone_gets_the_alerts_it_chose(tmp_path):
    fake = FakePushService()
    service = push.PushService(tmp_path, client_factory=fake)
    phone_key, auth, subscription = a_phone()
    sub_id = service.subscribe(subscription, ["dry", "battery"], "Safari on iPhone")
    assert sub_id == push.subscription_id(ENDPOINT)
    await service.send_alerts([alert("offline", "offline:aa", "Basil stopped answering")])
    assert fake.sent == []  # not chosen
    await service.send_alerts([alert("dry", "dry:aa", "Basil needs water (soil under 30 %)")])
    message = read_push(service, fake.sent[-1], phone_key, auth)
    assert message == {"title": "Needs water", "body": "Basil needs water (soil under 30 %)", "url": "/#device/aa", "tag": "dry:aa",
                       "alert_id": 1, "actions": [{"action": "water", "title": "Water now"}, {"action": "snooze", "title": "Snooze 1 day"}]}
    # The same alert again soon (watered, then dry again): not sent twice
    await service.send_alerts([alert("dry", "dry:aa", "Basil needs water (soil under 30 %)")])
    assert len(fake.sent) == 1
    # A few at once: one notification
    await service.send_alerts([alert("dry", "dry:bb", "Mint needs water"), alert("battery", "battery:cc", "Fern's battery is low"),
                               alert("battery", "battery:dd", "Sage's battery is low"), alert("dry", "dry:ee", "Thyme needs water")])
    message = read_push(service, fake.sent[-1], phone_key, auth)
    assert message["title"] == "4 new alerts" and "Mint needs water" in message["body"] and "and 1 more" in message["body"]
    assert "actions" not in message  # several at once: tapping it opens them
    assert len(fake.sent) == 2
    state = service.describe()
    assert state["subscriptions"][0]["last_ok"] and state["subscriptions"][0]["service"] == "Google"
    assert "endpoint" not in json.dumps(state) and "p256dh" not in json.dumps(state)


def test_the_buttons_under_a_notification(tmp_path):
    service = push.PushService(tmp_path)
    buttons = lambda kind: [a["action"] for a in service.message_for([alert(kind, f"{kind}:aa", "…")]).get("actions", [])]
    assert buttons("dry") == ["water", "snooze"]          # a dry plant: water it from there
    assert buttons("battery") == ["snooze"] and buttons("offline") == ["snooze"]  # a state: back tomorrow if it lasts
    assert buttons("update") == ["dismiss"] and buttons("restart") == ["dismiss"]  # something that happened
    assert "actions" not in service.message_for([{**alert("dry", "dry:aa", "…"), "id": None}])


async def test_a_subscription_that_ended_is_removed(tmp_path):
    fake = FakePushService()
    service = push.PushService(tmp_path, client_factory=fake)
    sub_id = service.subscribe(a_phone()[2], ["dry"])
    fake.status = 410
    assert await service.send(sub_id, {"title": "t", "body": "b"}) is False
    assert service.describe()["subscriptions"] == []
    sub_id = service.subscribe(a_phone()[2], ["dry"])
    fake.status = 500
    assert await service.send(sub_id, {"title": "t", "body": "b"}) is False
    assert service.describe()["subscriptions"][0]["last_error"].startswith("500")


def test_only_real_push_services(tmp_path):
    service = push.PushService(tmp_path)
    for endpoint in ("http://fcm.googleapis.com/x", "https://192.168.50.1/x", "https://evil.example/fcm.googleapis.com",
                     "https://fcm.googleapis.com.evil.example/x", "https://localhost:8710/api/quit"):
        with pytest.raises(push.PushError):
            service.subscribe(a_phone(endpoint)[2])
    for endpoint in ("https://web.push.apple.com/abc", "https://updates.push.services.mozilla.com/wpush/v2/abc",
                     "https://wns2-db5p.notify.windows.com/w/?token=abc", ENDPOINT):
        service.subscribe(a_phone(endpoint)[2])
    bad = a_phone()[2]
    bad["keys"]["p256dh"] = push.b64url(b"\x04" + b"\x00" * 64)
    with pytest.raises(push.PushError):
        service.subscribe(bad)
    with pytest.raises(push.PushError):
        service.subscribe(a_phone()[2], ["dry", "everything"])


async def test_watch_sends_a_burst_as_one(tmp_path, monkeypatch):
    monkeypatch.setattr(push, "BATCH_S", 0.2)
    fake = FakePushService()
    service = push.PushService(tmp_path, client_factory=fake)
    phone_key, auth, subscription = a_phone()
    service.subscribe(subscription, ["dry"])
    events = EventBus()
    task = asyncio.create_task(push.watch(service, events))
    await asyncio.sleep(0.05)
    events.publish("alert", alert=alert("dry", "dry:aa", "Basil needs water"))
    events.publish("device", device={})
    events.publish("alert", alert=alert("dry", "dry:bb", "Mint needs water"))
    await asyncio.sleep(0.5)
    task.cancel()
    assert len(fake.sent) == 1 and read_push(service, fake.sent[0], phone_key, auth)["title"] == "2 new alerts"


# ------------------------------------------------------------------ the routes

@pytest.fixture
def services(tmp_path):
    services = create_services(tmp_path / "data", discover=None)
    services.remote = remote.RemoteAccess(tmp_path / "data", networks=lambda: [HOME])
    yield services
    services.console.close()
    services.db.close()


def client_for(services, address="127.0.0.1", base_url="http://127.0.0.1:8710"):
    app = create_app(services, background_tasks=False, on_quit=lambda: None, port=8710)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(address, 50000)), base_url=base_url)


async def test_subscribing_from_the_page(services):
    fake = FakePushService()
    services.push._client_factory = fake
    async with client_for(services) as local:
        state = (await local.get("/api/push")).json()
        assert state["subscriptions"] == [] and len(push.unb64url(state["public_key"])) == 65
        defaults = [g["group"] for g in state["groups"] if g["default"]]
        assert "dry" in defaults and "restart" not in defaults
        phone_key, auth, subscription = a_phone()
        assert (await local.post("/api/push/subscriptions", json={"subscription": subscription})).status_code == 403  # no header
        made = await local.post("/api/push/subscriptions", json={"subscription": subscription, "groups": defaults},
                                headers={**CHANGE, "User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/131.0 Mobile"})
        assert made.status_code == 200, made.text
        sub_id = made.json()["id"]
        assert made.json()["subscriptions"][0]["device"] == "Chrome on Android"
        chosen = await local.put(f"/api/push/subscriptions/{sub_id}", json={"groups": ["tank"]}, headers=CHANGE)
        assert chosen.json()["subscriptions"][0]["groups"] == ["tank"]
        test = await local.post(f"/api/push/subscriptions/{sub_id}/test", headers=CHANGE)
        assert test.status_code == 200 and read_push(services.push, fake.sent[-1], phone_key, auth)["tag"] == "hacoap-test"
        fake.status = 500
        failed = await local.post(f"/api/push/subscriptions/{sub_id}/test", headers=CHANGE)
        assert failed.status_code == 502 and "500" in failed.json()["detail"]
        assert (await local.post("/api/push/subscriptions/nope/test", headers=CHANGE)).status_code == 404
        assert (await local.delete(f"/api/push/subscriptions/{sub_id}", headers=CHANGE)).json()["subscriptions"] == []
    # Never in a backup: anyone holding a subscription can send that phone notifications
    names = zipfile.ZipFile(io.BytesIO(backup.create_backup(services.data_dir, services.db, services.settings))).namelist()
    assert not any("push" in name or "https" in name for name in names)


async def test_a_dashboard_link_has_no_notifications_and_signed_out_phones_get_the_certificate(services):
    async with client_for(services) as local:
        assert (await local.get("/ca.crt")).status_code == 404  # other devices off: nothing to trust
        await local.put("/api/remote-access", json={"enabled": True, "networks": ["192.168.50.0/24"], "password": PASSWORD},
                        headers=CHANGE)
        key = (await local.post("/api/remote-access/links", json={"name": "HA"}, headers=CHANGE)).json()["link"]["key"]
        state = (await local.get("/api/remote-access")).json()
        assert state["certificate"]["fingerprint"].count(":") == 31
    async with client_for(services, "192.168.50.20", SERVER) as phone:
        assert (await phone.get("/api/push")).status_code == 401  # not signed in
        crt = await phone.get("/ca.crt")  # before signing in: it's what makes the secure address work
        assert crt.status_code == 200 and crt.headers["content-type"] == "application/x-x509-ca-cert"
        assert x509.load_der_x509_certificate(crt.content).extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        assert (await phone.get("/api/push", headers={"X-HACoap-Key": key})).status_code == 403
        assert (await phone.get("/sw.js", headers={"X-HACoap-Key": key})).status_code == 403
    async with client_for(services, "10.0.0.7", "http://192.168.50.178:8710") as outsider:
        assert (await outsider.get("/ca.crt")).status_code == 403  # not a chosen network
    async with client_for(services) as local:
        worker = await local.get("/sw.js")
        assert worker.status_code == 200 and "showNotification" in worker.text
        assert worker.headers["content-type"].startswith("text/javascript")
