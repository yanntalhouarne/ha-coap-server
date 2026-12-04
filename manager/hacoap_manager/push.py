"""Phone notifications (Web Push) for the alerts: a phone that installed the app subscribes, and
chooses which kinds of alerts it gets; each new alert is then sent to it, even with the app closed.

The push goes through the phone's push service (Apple's, Google's, Mozilla's or Microsoft's),
encrypted for that phone only (RFC 8291) and signed with this app's own key (VAPID, RFC 8292), so
nothing else is needed: no account, no outside library. Alerts raised together go out as one
notification, and the same alert goes to a phone at most once every REPEAT_S (a board that keeps
dropping off and coming back).

The key and the subscriptions are in push.json, readable only by this user and never in a
backup: a subscription is what lets anyone send that phone a notification."""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import struct
import time
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = logging.getLogger(__name__)

FILE_NAME = "push.json"
# Who to contact about this app's pushes, as the push services ask (never the user's own address)
SUBJECT = "https://github.com/yanntalhouarne/ha-coap-server"
# The push services a subscription may point to: the app only ever sends to these
PUSH_HOSTS = ("push.apple.com", "fcm.googleapis.com", "googleapis.com", "push.services.mozilla.com",
              "notify.windows.com")
MAX_SUBSCRIPTIONS = 20
TTL_S = 24 * 3600   # a phone that's off longer than this misses the push
REPEAT_S = 6 * 3600  # the same alert to the same phone at most this often
BATCH_S = 3.0        # alerts raised within this time go out as one notification
RECORD_SIZE = 4096
EVENT_KINDS = ("update", "restart")  # alerts about something that happened (alerts.EVENTS)
MAX_TEXT = 1000     # characters of an alert's message in a notification (a push carries about 4 KB)

# The kinds a phone chooses from: (group, what it is, the alert kinds in it, on by default)
GROUPS = (
    ("dry", "A plant needs water", ("dry",), True),
    ("tank", "A water tank is low, or watering didn't raise the soil", ("tank",), True),
    ("battery", "A low battery", ("battery",), True),
    ("offline", "A board stops answering", ("offline",), True),
    ("update", "An update failed", ("update",), True),
    ("network", "The network: the border router, a router gone, weak links", ("network", "border-router"), True),
    ("restart", "A board crashed or was restarted by its watchdog", ("restart",), False),
    ("sensor", "A sensor that doesn't measure, a board that stopped sampling", ("sensor", "sampling"), False),
    ("backup", "The daily backup couldn't be copied", ("backup",), False),
    ("firmware", "New firmware some boards don't run yet", ("firmware",), False),
)
DEFAULT_GROUPS = [g for g, _, _, on in GROUPS if on]
GROUP_OF = {kind: g for g, _, kinds, _ in GROUPS for kind in kinds}
SERVICES = {"apple": "Apple", "googleapis": "Google", "mozilla": "Mozilla", "windows": "Microsoft"}
TITLES = {"dry": "Needs water", "tank": "Water tank", "battery": "Low battery", "offline": "Not answering",
          "update": "Update failed", "network": "Network", "border-router": "Border router",
          "restart": "Board restarted", "sensor": "Sensor", "sampling": "Not sampling", "backup": "Backup",
          "firmware": "New firmware"}


class PushError(Exception):
    pass


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text):
    text = str(text).strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def subscription_id(endpoint):
    """A subscription's ID: the page works it out from its own endpoint to find itself in the list."""
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()[:16]


def _hkdf(salt, ikm, info, length):
    """HKDF-SHA256 with one block of output (RFC 5869): all RFC 8291 needs."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def encrypt(payload, p256dh, auth, sender_key=None, salt=None):
    """The body of a push (RFC 8291, aes128gcm): 'payload' encrypted for the subscription's key
    ('p256dh', 65 bytes) and secret ('auth', 16 bytes). 'sender_key' and 'salt' are new each time
    (given only by the tests)."""
    sender_key = sender_key or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    phone_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    sender_public = sender_key.public_key().public_bytes(serialization.Encoding.X962,
                                                         serialization.PublicFormat.UncompressedPoint)
    shared = sender_key.exchange(ec.ECDH(), phone_key)
    ikm = _hkdf(auth, shared, b"WebPush: info\x00" + p256dh + sender_public, 32)
    key = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    record = AESGCM(key).encrypt(nonce, payload + b"\x02", None)  # \x02: the last record, no padding
    return salt + struct.pack("!IB", RECORD_SIZE, len(sender_public)) + sender_public + record


class PushService:
    def __init__(self, data_dir, client_factory=None):
        self.path = Path(data_dir) / FILE_NAME
        self._client_factory = client_factory  # the tests give a fake push service
        self._client = None
        self._state = self._load()

    # ------------------------------------------------------------ stored state

    def _load(self):
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        state.setdefault("subscriptions", {})
        if not state.get("vapid_key"):
            key = ec.generate_private_key(ec.SECP256R1())
            state["vapid_key"] = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()).decode("ascii")
            self._state = state
            self._save()
        return state

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, indent=2), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)  # Windows: the per-user data folder is already private
        tmp.replace(self.path)

    @property
    def _key(self):
        return serialization.load_pem_private_key(self._state["vapid_key"].encode("ascii"), password=None)

    def public_key(self):
        """The app's key, as a page subscribes with it (applicationServerKey)."""
        return b64url(self._key.public_key().public_bytes(serialization.Encoding.X962,
                                                          serialization.PublicFormat.UncompressedPoint))

    def describe(self):
        """The subscriptions as the page shows them (never their endpoint or keys)."""
        subs = [{"id": sub_id, "device": s["device"], "groups": s["groups"], "created": s["created"],
                 "last_ok": s.get("last_ok"), "last_error": s.get("last_error", ""),
                 "service": SERVICES.get(s.get("service", ""), s.get("service", ""))}
                for sub_id, s in self._state["subscriptions"].items()]
        return {"public_key": self.public_key(),
                "groups": [{"group": g, "label": label, "default": on} for g, label, _, on in GROUPS],
                "subscriptions": sorted(subs, key=lambda s: -s["created"])}

    # ------------------------------------------------------------ subscriptions

    @staticmethod
    def _checked_groups(groups):
        known = [g for g, *_ in GROUPS]
        if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
            raise PushError("The alert kinds are a list")
        unknown = [g for g in groups if g not in known]
        if unknown:
            raise PushError(f"No such kind of alert: {', '.join(unknown)}")
        return [g for g in known if g in groups]

    def subscribe(self, subscription, groups=None, device=""):
        """A phone's subscription (as PushManager.subscribe() gives it, in JSON): added, or its
        kinds changed when it's there already. Returns its ID."""
        if not isinstance(subscription, dict):
            raise PushError("No subscription")
        endpoint = str(subscription.get("endpoint") or "")
        parts = urlsplit(endpoint)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not any(host == h or host.endswith("." + h) for h in PUSH_HOSTS):
            raise PushError("That isn't a push service the app knows (Apple's, Google's, Mozilla's or Microsoft's)")
        if len(endpoint) > 2048:
            raise PushError("The subscription's address is too long")
        keys = subscription.get("keys") or {}
        try:
            p256dh, auth = unb64url(keys.get("p256dh", "")), unb64url(keys.get("auth", ""))
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
        except (ValueError, TypeError) as exc:
            raise PushError("The subscription's key isn't valid") from exc
        if len(auth) != 16:
            raise PushError("The subscription's secret isn't valid")
        sub_id = subscription_id(endpoint)
        subs = self._state["subscriptions"]
        if sub_id not in subs and len(subs) >= MAX_SUBSCRIPTIONS:
            raise PushError(f"At most {MAX_SUBSCRIPTIONS} devices get notifications: remove one first")
        old = subs.get(sub_id, {})
        subs[sub_id] = {**old, "endpoint": endpoint, "p256dh": b64url(p256dh), "auth": b64url(auth),
                        "groups": self._checked_groups(groups) if groups is not None else old.get("groups", DEFAULT_GROUPS),
                        "device": device or old.get("device", ""), "created": old.get("created", time.time()),
                        "service": host.split(".")[-2] if host.count(".") else host}
        self._save()
        return sub_id

    def choose(self, sub_id, groups):
        sub = self._state["subscriptions"].get(sub_id)
        if sub is None:
            raise KeyError(sub_id)
        sub["groups"] = self._checked_groups(groups)
        self._save()

    def remove(self, sub_id):
        if self._state["subscriptions"].pop(sub_id, None) is None:
            raise KeyError(sub_id)
        self._save()

    # ------------------------------------------------------------ sending

    def _vapid(self, endpoint):
        parts = urlsplit(endpoint)
        header = b64url(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        claims = b64url(json.dumps({"aud": f"{parts.scheme}://{parts.netloc}", "exp": int(time.time()) + 12 * 3600,
                                    "sub": SUBJECT}, separators=(",", ":")).encode())
        signing_input = f"{header}.{claims}".encode("ascii")
        r, s = decode_dss_signature(self._key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
        token = f"{header}.{claims}.{b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
        return f"vapid t={token}, k={self.public_key()}"

    def _http(self):
        if self._client is None:
            import httpx
            self._client = self._client_factory() if self._client_factory else httpx.AsyncClient(timeout=15)
        return self._client

    async def close(self):
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.aclose()
            self._client = None

    async def send(self, sub_id, message, urgency="normal"):
        """Sends 'message' ({title, body, url, tag}) to one subscription. True when its push
        service took it; a subscription the service says is gone is removed."""
        sub = self._state["subscriptions"].get(sub_id)
        if sub is None:
            return False
        body = encrypt(json.dumps(message).encode("utf-8"), unb64url(sub["p256dh"]), unb64url(sub["auth"]))
        headers = {"TTL": str(TTL_S), "Urgency": urgency, "Content-Encoding": "aes128gcm",
                   "Content-Type": "application/octet-stream", "Authorization": self._vapid(sub["endpoint"])}
        try:
            response = await self._http().post(sub["endpoint"], content=body, headers=headers)
            status, text = response.status_code, response.text[:200]
        except Exception as exc:  # noqa: BLE001 - the network, the push service down: try next time
            status, text = None, str(exc) or type(exc).__name__
        if status in (404, 410):
            log.info("a phone's notifications ended (%s): removed", sub.get("device"))
            self._state["subscriptions"].pop(sub_id, None)
            self._save()
            return False
        if status is not None and 200 <= status < 300:
            sub["last_ok"], sub["last_error"] = time.time(), ""
        else:
            sub["last_error"] = f"{status or 'no answer'}: {text}".strip()
            log.warning("push to %s failed: %s", sub.get("device"), sub["last_error"])
        self._save()
        return bool(status and 200 <= status < 300)

    def _link(self, alert):
        if alert.get("device_id"):
            return f"/#device/{alert['device_id']}"
        if alert.get("kind") == "border-router":
            return "/#border-router"
        return "/#dashboard"

    @staticmethod
    def _actions(alert):
        """The buttons under one alert's notification (Android and computers show them, two at most;
        an iPhone doesn't): Water now for a dry plant, Snooze for a state that lasts, Dismiss for
        something that happened. Tapping the notification itself opens its page."""
        if alert.get("id") is None:
            return []
        if alert["kind"] == "dry" and alert.get("device_id"):
            return [{"action": "water", "title": "Water now"}, {"action": "snooze", "title": "Snooze 1 day"}]
        if alert["kind"] in EVENT_KINDS:
            return [{"action": "dismiss", "title": "Dismiss"}]
        return [{"action": "snooze", "title": "Snooze 1 day"}]

    def message_for(self, alerts):
        """One notification for these alerts (a few at once: counted, the first ones shown)."""
        if len(alerts) == 1:
            alert = alerts[0]
            message = {"title": TITLES.get(alert["kind"], "ha-coap"), "body": alert["message"][:MAX_TEXT],
                       "url": self._link(alert), "tag": alert.get("key", "")}
            actions = self._actions(alert)
            if actions:
                message.update(alert_id=alert["id"], actions=actions)
            return message
        shown = "\n".join(a["message"][:MAX_TEXT // 3] for a in alerts[:3])
        more = f"\nand {len(alerts) - 3} more" if len(alerts) > 3 else ""
        return {"title": f"{len(alerts)} new alerts", "body": shown + more, "url": "/#dashboard", "tag": "hacoap-alerts"}

    async def send_alerts(self, alerts, now=None):
        """Each subscription gets the alerts of the kinds it chose, those it didn't get lately."""
        now = time.time() if now is None else now
        sent = 0
        for sub_id, sub in list(self._state["subscriptions"].items()):
            recent = {k: t for k, t in sub.get("sent", {}).items() if now - t < REPEAT_S}
            chosen = [a for a in alerts if GROUP_OF.get(a["kind"]) in sub["groups"] and a.get("key") not in recent]
            sub["sent"] = recent
            if not chosen:
                continue
            for alert in chosen:
                recent[alert.get("key", "")] = now
            urgent = any(a["kind"] in ("offline", "border-router") or a.get("key") == "network:silent" for a in chosen)
            if await self.send(sub_id, self.message_for(chosen), urgency="high" if urgent else "normal"):
                sent += 1
        self._save()
        return sent


async def watch(service, events):
    """Sends each new alert to the phones, a burst as one notification (runs while the app does)."""
    loop = asyncio.get_running_loop()
    with events.subscribe() as queue:
        while True:
            event = await queue.get()
            if event["type"] != "alert":
                continue
            batch = [event["alert"]]
            deadline = loop.time() + BATCH_S
            while (left := deadline - loop.time()) > 0:
                try:
                    event = await asyncio.wait_for(queue.get(), left)
                except asyncio.TimeoutError:
                    break
                if event["type"] == "alert":
                    batch.append(event["alert"])
            try:
                await service.send_alerts(batch)
            except Exception:  # noqa: BLE001 - the next alerts still go
                log.exception("sending alerts to phones")
