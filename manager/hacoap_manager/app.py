"""The web server: the API under /api, the live event WebSocket, and the page itself.

It listens on this computer (127.0.0.1), and also on its addresses in the networks chosen
for other devices when that's on (remote.py): those must sign in first. Two checks keep
other websites open in the same browser from using it: the Host header must name this
computer (against DNS rebinding), and every change must carry an 'X-HACoap: 1' header,
which a page from another site can't add without the server's permission (against
cross-site requests).
"""

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route

import re

from . import (__version__, aiproviders, assistant, autostart, backup, coap, config, demo, discovery, feed, fleet,
               homeassistant, housekeeping,
               grafana, kconfig, keybackup, mcuboot, metrics, naming, otctl, push, remote, report, serial_ports, signing, summary,
               swd, tls, weather)
from . import linkhealth, mcpserver
from .alerts import AlertService
from .autowater import AutoWatering, RuleError, checked_rule, rule_of
from .autowater import watch as autowater_watch
from .appupdate import UpdateCheck
from .borderrouter import BorderRouterService, BorderRouterSetupError, describe_registry
from .builds import VARIANTS, AlreadyBuilt, BuildError, BuildRunner
from .console import ConsoleError, SerialConsole
from .db import Database, current_actor
from .doctor import Doctor
from .events import EventBus
from .images import ImageLibrary, build_commit, build_images, changes, find_repository
from .inventory import Inventory, InventoryError
from .network import NetworkError, NetworkService
from .network import changes_with_reasons, round_trip_history
from .network import signal_history as network_signal_history_of
from .pictures import PhotoStore, PictureError
from .setup_tools import SetupError, SetupRunner
from .updates import UpdateError, UpdateManager

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
CHANGE_HEADER = "x-hacoap"
SIGNED_OUT_PATHS = ("/login", "/api/login", "/static/", "/v/", "/ca.crt")  # the sign-in page and what it loads, the
# HTTPS certificate authority (a phone installs it before it opens the secure address)
# What a revoked dashboard link shows instead of the password page (inside a dashboard, no one would sign in there)
LINK_REVOKED_PAGE = ("<!doctype html><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width\">"
                     "<title>HA-CoAP</title><body style=\"font-family:sans-serif;padding:1.5rem;color:#888\">"
                     "<p>This dashboard link doesn't work any more: it was revoked, or the app doesn't accept other "
                     "devices now. Make a new one in the app's Settings, Other devices.</p></body>")
# Never from another device: turning other devices on or off, their networks and the password
# (the rest of Other devices takes the password again, from a signed-in device), and quitting
LOCAL_ONLY = [(("PUT",), "/api/remote-access"), (("POST",), "/api/quit")]
CONFIRM_HEADER = "X-HACoap-Password"  # the password typed again, for a change from another device
EVENTS_SESSION_CHECK_S = 15  # how soon a signed-out device's live events stop
DAY_S = 86400


@dataclass
class Services:
    data_dir: Path
    settings: config.Settings
    db: Database
    events: EventBus
    inventory: Inventory
    images: ImageLibrary
    updates: UpdateManager
    repository: Path
    builds: BuildRunner
    network: NetworkService
    console: SerialConsole
    setup: SetupRunner
    alerts: AlertService
    signing: signing.SigningCheck
    photos: PhotoStore
    app_update: UpdateCheck
    doctor: Doctor
    ha_token: homeassistant.TokenStore
    launch: dict = None   # how this app was started (for starting it with the computer)
    demo: bool = False    # this app is the demo (simulated boards, a throwaway data folder)
    remote: "remote.RemoteAccess" = None  # other devices (off unless chosen)
    border_router: BorderRouterService = None  # the border router in Docker here
    autowater: AutoWatering = None  # the automatic watering rules
    backup_copy: dict = None  # the last copy of a backup to settings.backup_copy_dir: {time, ok, message, name}
    push: "push.PushService" = None  # phone notifications (Web Push)
    certificates: "tls.Certificates" = None  # HTTPS for other devices
    weather: "weather.WeatherService" = None  # the weather where the plants are
    assistant: "assistant.Assistant" = None  # the AI assistant (the Ask page)


def create_services(data_dir, discover=discovery.discover):
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    report.install()
    settings = config.load_settings(data_dir)
    db = Database(data_dir / "manager.db")
    events = EventBus()
    inventory = Inventory(db, settings, events, discover)
    images = ImageLibrary(data_dir, db)
    updates = UpdateManager(db, images, inventory, settings, events)
    repository = find_repository()
    builds = BuildRunner(repository, data_dir, db, images, events)
    db.interrupted_builds()
    if not db.profiles():
        db.save_profile("Production", "battery", {}, "The firmware as configured in the repository")
    network = NetworkService(data_dir, db, settings, events)
    setup = SetupRunner(repository, events)
    builds.other_busy = setup.busy                                                 # one script at a time
    setup.other_busy = lambda: "build" if builds.running() else None
    alerts = AlertService(db, inventory, settings, events)
    alerts.network = network
    updates.on_failure = lambda job, target: alerts.update_failed(job.id, target.device_id, target.label, target.message)
    updates.on_success = lambda job, target: alerts.update_succeeded(target.device_id)
    inventory.on_restart = alerts.restarted
    inventory.on_pushed = lambda device: alerts.scan()  # a plant that needs water, a board unplugged: at once
    border_router = BorderRouterService(data_dir, settings, events)
    border_router.on_board_joined = inventory.discover  # a board that joined over the air: in the list
    signing_check = signing.SigningCheck(repository, data_dir)
    inventory.boot_key = boot_key_of(db, images, signing_check)
    inventory.updating = lambda device_id: any(t.device_id == device_id for t in (updates.running_job() or NO_JOB).targets)
    services = Services(data_dir, settings, db, events, inventory, images, updates, repository, builds, network,
                        SerialConsole(events), setup, alerts, signing_check,
                        PhotoStore(data_dir), UpdateCheck(), Doctor(db, settings, discover),
                        homeassistant.TokenStore(data_dir), remote=remote.RemoteAccess(data_dir),
                        border_router=border_router, autowater=AutoWatering(db, inventory, events, alerts, updates),
                        push=push.PushService(data_dir), certificates=tls.Certificates(data_dir),
                        weather=weather.WeatherService(db, settings))
    services.assistant = assistant.Assistant(services)
    return services


class NO_JOB:  # noqa: N801 (no update running: no targets)
    targets = ()


def boot_key_of(db, images, signing_check):
    """(image_hash) -> the key a board's bootloader takes: MCUboot only starts an image signed with
    its key, so it's the one that signed the image the board runs. 'yours', 'development', or None
    when not known (an image not in the library, or a key this computer can't check). Remembered
    per image: it doesn't change."""
    known = {}

    def boot_key(image_hash):
        if image_hash not in known:
            if db.image(image_hash) is None:
                return None  # not remembered: it may be added to the library later
            signer = signing_check.check(image_hash, lambda: images.data(image_hash))["signer"]
            known[image_hash] = signer if signer in ("yours", "development") else None
        return known[image_hash]
    return boot_key


def _host_name(host_header):
    if host_header.startswith("["):
        return host_header[: host_header.find("]") + 1]
    return host_header.rsplit(":", 1)[0]


def _bad_request(exc):
    return HTTPException(status_code=400, detail=str(exc))


def _is_ip(text):
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def _access(services, client, host_header, cookies, key=None):
    """'local' for this computer (and SSH tunnels to it), 'remote' for a signed-in device on a
    chosen network, 'link' for a dashboard link's key there (the plants only), 'sign-in' for a
    device that isn't signed in yet, or None."""
    host = _host_name(host_header)
    address = client.host if client else ""
    if host in LOCAL_HOSTS and (remote.is_loopback(address) or not _is_ip(address)):  # not an IP: a test client
        return "local"
    access = services.remote
    if access is None or not access.allows(address) or host not in access.addresses():
        return None
    if access.session(cookies.get(remote.COOKIE)):
        return "remote"
    if key and access.link(key, address):
        return "link"
    return "sign-in"


# What each field a device's page changes is called, and its unit, for the activity log
EDITED = {"name": ("node name", ""), "plant": ("plant name", ""), "location": ("room", ""), "address": ("address", ""),
          "water_below": ("watering target", " %"), "tank_ml": ("tank size", " ml"), "pump_ml_s": ("pump flow", " ml/s"),
          "tags": ("tags", "")}


def described_changes(before, fields):
    """What changed, in words: ["plant “basil” → “Thai basil”", "notes changed", ...]."""
    changes = []
    for field, value in fields.items():
        old = before.get(field)
        if field == "watering":
            old_rule = {k: v for k, v in (json.loads(old) if old else {"on": False}).items() if k not in ("tz", "utc_offset_min")}
            new_rule = {k: v for k, v in json.loads(value).items() if k not in ("tz", "utc_offset_min")}
            if bool(old_rule.get("on")) != bool(new_rule.get("on")):
                changes.append(f"automatic watering {'on' if new_rule.get('on') else 'off'}")
            elif old_rule != new_rule:
                changes.append("automatic watering's limits")
            continue
        if field == "notes":
            if (old or "") != (value or ""):
                changes.append("notes")
            continue
        if field not in EDITED or (old in (None, "") and value in (None, "")) or old == value:
            continue
        label, unit = EDITED[field]
        shown = lambda v: "none" if v in (None, "") else (f"{v:g}{unit}" if isinstance(v, float) else  # noqa: E731
                                                          f"{v}{unit}" if unit else f"“{v}”")
        changes.append(f"{label} {shown(old)} → {shown(value)}")
    return changes


def _actor(services, access, request, link):
    """Who a request comes from, for the activity log: "this computer", a signed-in device's
    browser ("Chrome on Android"), or a dashboard link by its name."""
    if access == "local":
        return "this computer"
    if access == "remote":
        session = services.remote.session(request.cookies.get(remote.COOKIE)) or {}
        return remote.browser_name(session.get("device", ""))
    if access == "link" and link:
        return f"the link “{link['name']}”"
    return ""


# What a dashboard link opens: the page, and the plants (simple view) with watering, beeping and
# naming them; the network map and the charts, to look at. Never updates, builds, settings,
# backups, the border router...
LINK_ALLOWED = [
    (("GET", "HEAD"), re.compile(r"^/$")),
    (("GET", "HEAD"), re.compile(r"^/api/(devices|wall|alerts|status|activity-feed|images|updates|setup|away)$")),
    (("PUT",), re.compile(r"^/api/away$")),  # going away (or back): it only sets the date the plants are checked for
    (("GET", "HEAD"), re.compile(r"^/api/devices/[^/]+/(details|photo)$")),
    # Read-only: the network's map (mesh, tree, floor plan) and its history, and the charts
    (("GET", "HEAD"), re.compile(r"^/api/(network|network/history|network/signal-history|network/round-trips|network/floorplan|"
                                 r"network/board-links|network/markers|graph|readings\.csv)$")),
    (("GET", "HEAD"), re.compile(r"^/api/network/history/[^/]+$")),
    (("POST",), re.compile(r"^/api/devices/[^/]+/(pump|ping|tank/refilled)$")),
    (("GET", "HEAD"), re.compile(r"^/api/devices/[^/]+/care$")),
    (("GET", "HEAD"), re.compile(r"^/api/(weather|devices/[^/]+/weather)$")),  # (where the plants are left out)
    (("GET", "HEAD"), re.compile(r"^/api/firmware/newest$")),  # the notice of a newer build
    # Updating the boards behind to the image the fleet should run, with the default options (never
    # another image, never other options), and cancelling it: not from a view-only link
    (("POST",), re.compile(r"^/api/firmware/update-all$")),
    (("POST",), re.compile(r"^/api/updates/[^/]+/cancel$")),
    (("POST",), re.compile(r"^/api/care/\d+/done$")),  # a care task done (adding or removing them: the full app)
    (("POST",), re.compile(r"^/api/network/refresh$")),  # reading the network again (it changes nothing)
    (("POST",), re.compile(r"^/api/alerts/(dismiss|\d+/dismiss|\d+/snooze)$")),
    (("PATCH",), re.compile(r"^/api/devices/[^/]+$")),  # its plant's name only (edit_device)
]
LINK_EVENTS = {"device", "devices", "alert", "alerts", "network", "traffic", "job"}  # what its page is told live
# What a view-only link may still ask with a POST: it only looks
VIEW_ONLY_POSTS = {"/api/network/refresh"}
LINK_NETWORK_GAP_S = 60  # from a link, a network reading this soon after the last one is that one
MARKER_TEXT_MAX = 200    # a marked change's words
MARKER_PAST_DAYS = 90    # how far back a change can be marked (the data before it is kept about that long)


def _link_allows(method, path):
    return any(method in methods and pattern.match(path) for methods, pattern in LINK_ALLOWED)


# What a link for the HA CoAP integration opens: the boards' firmware, and updating one of them
# to the release image (never another image); the plants' water tanks, battery forecasts, care
# tasks and photos, with a tank refilled and a care task done (adding or removing them: the full app)
HA_LINK_ALLOWED = [
    (("GET", "HEAD"), re.compile(r"^/api/ha/(firmware|plants)$")),
    (("GET", "HEAD"), re.compile(r"^/api/devices/[^/]+/photo$")),
    (("POST",), re.compile(r"^/api/ha/update$")),
    (("POST",), re.compile(r"^/api/devices/[^/]+/tank/refilled$")),
    (("POST",), re.compile(r"^/api/care/\d+/done$")),
]


def _ha_link_allows(method, path):
    return any(method in methods and pattern.match(path) for methods, pattern in HA_LINK_ALLOWED)


def _session_cookie(response, token):
    """The session's cookie. Lax, not Strict: an app installed on a phone opens from the home
    screen as if from another site, and a Strict cookie wouldn't come with that first page (the
    sign-in page each time). Other sites still can't change anything: every change needs the
    X-HACoap header, which they can't add."""
    response.set_cookie(remote.COOKIE, token, max_age=remote.SESSION_DAYS * DAY_S, httponly=True, samesite="lax")


def _link_key(request):
    return request.headers.get(remote.KEY_HEADER) or request.query_params.get("key")


def create_app(services, background_tasks=True, on_quit=None, port=None):
    listener = None
    grafana_proxy = grafana.GrafanaProxy(services.settings.grafana_url)
    mcp_endpoint = mcpserver.Endpoint(services, __version__)  # /mcp: Claude Desktop, Claude Code (mcpserver.py)

    async def follow_remote_access():
        """Listens for other devices on this computer's addresses in the chosen networks, as
        they come and go."""
        while True:
            with contextlib.suppress(Exception):
                await listener.apply(services.remote.addresses())
            await asyncio.sleep(30)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        nonlocal listener
        tasks = []
        if background_tasks:
            tasks = [asyncio.create_task(_auto_refresh(services)), asyncio.create_task(_auto_backup(services)),
                     asyncio.create_task(_auto_alerts(services)), asyncio.create_task(_watch_border_router(services)),
                     asyncio.create_task(_auto_ping(services)),
                     asyncio.create_task(autowater_watch(services.autowater))]
            if services.push is not None:
                tasks.append(asyncio.create_task(push.watch(services.push, services.events)))
            if services.weather is not None:
                tasks.append(asyncio.create_task(weather.watch(services.weather)))
            if port and services.remote is not None:
                listener = remote.RemoteListener(app, port, services.certificates)
                tasks.append(asyncio.create_task(follow_remote_access()))
        yield
        for task in tasks:
            task.cancel()
        if listener is not None:
            await listener.stop()
        await grafana_proxy.close()
        await mcp_endpoint.close()
        if services.push is not None:
            await services.push.close()
        if services.weather is not None:
            await services.weather.close()
        services.inventory.close()
        services.db.close()

    app = FastAPI(title="HA-CoAP Fleet Manager", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    s = services
    app.state.grafana = grafana_proxy  # the tests swap its client for a fake Grafana

    async def mcp_guard(request, call_next):
        """An AI client (/mcp, mcpserver.py): its key as a bearer token (an MCP client can't send the
        app's header, and doesn't need to: a page from another site can't send the key), from this
        computer or a chosen network. Never a browser's session: the key says which client it is."""
        auth = request.headers.get("authorization", "")
        key = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        address = request.client.host if request.client else ""
        access = _access(s, request.client, request.headers.get("host", ""), {}, key)
        if access is None:
            return JSONResponse({"detail": "This app only answers on this computer (127.0.0.1)"}, status_code=403)
        link = s.remote.link(key, address, even_off=access == "local")             if s.remote is not None and access in ("local", "link") else None
        if (link or {}).get("kind") != "ai":
            # 403, not 401: a 401 sends MCP clients looking for an OAuth sign-in the app doesn't have
            return JSONResponse({"detail": "This needs an AI client key: Settings → AI assistant, in the app"},
                                status_code=403)
        request.state.access = "ai"
        request.state.view_only = False
        request.state.mcp_actor = f"the AI client “{link['name']}”"
        request.state.base_url = f"{request.url.scheme}://{request.headers.get('host', '')}"
        return await call_next(request)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path == mcpserver.PATH:
            return await mcp_guard(request, call_next)
        key = _link_key(request)
        access = _access(s, request.client, request.headers.get("host", ""), request.cookies, key)
        if access is None:
            return JSONResponse({"detail": "This app only answers on this computer (127.0.0.1)"}, status_code=403)
        if access == "sign-in" and key and not path.startswith(SIGNED_OUT_PATHS):
            # A dashboard link that was revoked (or other devices turned off): say so, no password page
            if path.startswith("/api/"):
                return JSONResponse({"detail": "This dashboard link doesn't work any more"}, status_code=401)
            return HTMLResponse(LINK_REVOKED_PAGE, status_code=401)
        link = s.remote.link(key, request.client.host if request.client else "") if access == "link" else None
        if access == "link" and (link or {}).get("kind") == "ai":
            return JSONResponse({"detail": "An AI client key only opens /mcp"}, status_code=403)
        if access == "link" and (link or {}).get("kind") == "home_assistant":
            if not _ha_link_allows(request.method, path):
                return JSONResponse({"detail": "A Home Assistant link only reads and updates the boards' firmware"},
                                    status_code=403)
        elif access == "link" and not _link_allows(request.method, path):
            return JSONResponse({"detail": "A dashboard link only opens the plants"}, status_code=403)
        view_only = bool((link or {}).get("view_only"))
        if view_only and request.method not in ("GET", "HEAD") and not (request.method == "POST" and path in VIEW_ONLY_POSTS):
            return JSONResponse({"detail": "This dashboard link is view only"}, status_code=403)
        if access == "sign-in" and not path.startswith(SIGNED_OUT_PATHS):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Sign in first"}, status_code=401)
            return Response(status_code=303, headers={"Location": "/login"})
        if access != "local" and any(request.method in methods and path == p for methods, p in LOCAL_ONLY):
            return JSONResponse({"detail": "Only on the computer the app runs on"}, status_code=403)
        if request.method not in ("GET", "HEAD"):
            if path == grafana.PREFIX or path.startswith(grafana.PREFIX + "/"):
                # Grafana's page doesn't send the app's header: a change must come from the page itself
                if not grafana.same_origin(request):
                    return JSONResponse({"detail": "A change to Grafana from another site"}, status_code=403)
            elif request.headers.get(CHANGE_HEADER) != "1":
                return JSONResponse({"detail": f"Missing {CHANGE_HEADER} header"}, status_code=403)
        request.state.access = access
        request.state.view_only = view_only
        token = current_actor.set(_actor(s, access, request, link))  # what it does is noted with who did it
        try:
            response = await call_next(request)
        finally:
            current_actor.reset(token)
        if access == "remote" and path == "/" and response.status_code == 200:
            # 30 days after its last use, as the server counts them (not after signing in)
            _session_cookie(response, request.cookies.get(remote.COOKIE))
        if request.url.path.startswith(("/static/", "/v/")):
            # The browser checks with the app each time (a 304 when unchanged), so a new
            # version's page is never run with an older cached script.
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ------------------------------------------------------------ status and settings

    @app.get("/metrics")
    async def prometheus_metrics():
        """The fleet's numbers for Prometheus (metrics.py): read on this computer, or by a signed-in device."""
        samples = await asyncio.to_thread(metrics.collect, s.db, s.inventory, s.db.open_alerts(), __version__)
        return Response(metrics.render(samples), media_type="text/plain; version=0.0.4; charset=utf-8")

    @app.get("/api/status")
    async def status(request: Request):
        return {
            "version": __version__,
            "code": static_version(),  # the page's code (its /v/<version>/): a page with another loads again
            "demo": s.demo,
            "access": request.state.access,  # "remote" on another device (signed in)
            "view_only": request.state.view_only,  # a view-only dashboard link
            "data_dir": str(s.data_dir),
            "repository": str(s.repository) if s.repository else None,
            "discovery_available": discovery.discovery_available(),
            "update_running": s.updates.running_job() is not None,
            "settings": s.settings.as_dict(),
            # Grafana on this computer, under /grafana/ (its Charts links show then)
            "grafana": request.state.access in ("local", "remote") and await _grafana().available(),
        }

    def _grafana():
        grafana_proxy.url = (s.settings.grafana_url or "").rstrip("/")
        return grafana_proxy

    GRAFANA_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

    @app.api_route(grafana.PREFIX, methods=GRAFANA_METHODS)
    async def grafana_root():
        return Response(status_code=307, headers={"Location": f"{grafana.PREFIX}/"})

    @app.api_route(grafana.PREFIX + "/{rest:path}", methods=GRAFANA_METHODS)
    async def grafana_pass(request: Request, rest: str):
        """Grafana (grafana.py), for this computer and signed-in devices: not for dashboard links."""
        if request.state.access not in ("local", "remote"):
            return JSONResponse({"detail": "Grafana is for this computer and signed-in devices"}, status_code=403)
        if not _grafana().url:
            return JSONResponse({"detail": "No Grafana set up (Settings: Grafana)"}, status_code=404)
        return await _grafana().forward(request, rest)

    @app.put("/api/settings")
    async def put_settings(values: dict):
        container = str(values.get("border_router_container", "")).strip()
        if container and not otctl.valid_container(container):
            raise _bad_request(f"'{container}' isn't a Docker container name")
        for key in ("grafana_board_panels", "grafana_network_panels"):
            if key in values:
                chosen = values[key]
                if not isinstance(chosen, list) or len(chosen) > 30 or not all(
                        isinstance(p, int) and not isinstance(p, bool) and 0 < p < 1000 for p in chosen):
                    raise _bad_request("The charts: a list of the dashboard's panel numbers")
        try:
            s.settings.update(values)
        except (TypeError, ValueError) as exc:
            raise _bad_request(exc)
        config.save_settings(s.data_dir, s.settings)
        return s.settings.as_dict()

    # ------------------------------------------------------------ devices

    @app.get("/api/devices")
    async def devices():
        return s.inventory.devices()

    @app.post("/api/devices")
    async def add_device(body: dict):
        address = str(body.get("address", "")).strip()
        if not address:
            raise _bad_request("An address is needed")
        try:
            return s.inventory.describe(await s.inventory.add_by_address(address))
        except InventoryError as exc:
            raise _bad_request(exc)

    @app.patch("/api/devices/{device_id}")
    async def edit_device(device_id: str, body: dict, request: Request):
        if getattr(request.state, "access", None) == "link" and set(body) - {"plant"}:
            raise HTTPException(403, "A dashboard link only names the plant")  # not its address, notes...
        if s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        fields = {k: str(v).strip() for k, v in body.items() if k in ("name", "notes", "address", "location", "plant")}
        if "name" in fields and not fields["name"]:  # a node name cleared: the board's own again
            fields["name"] = f"{discovery.NAME_PREFIX}-{device_id}"
        if "water_below" in body:
            value = body["water_below"]
            try:
                fields["water_below"] = None if value in (None, "") else int(value)
            except (TypeError, ValueError):
                raise _bad_request("The watering target is a percentage, from 0 to 100") from None
            if fields["water_below"] is not None and not 0 <= fields["water_below"] <= 100:
                raise _bad_request("The watering target is a percentage, from 0 to 100")
        for name, kind, low, high, what in (("tank_ml", int, 10, 1_000_000, "The tank's size is in ml, from 10"),
                                            ("pump_ml_s", float, 0.1, 1000, "The pump's flow is in ml per second")):
            if name in body:
                value = body[name]
                try:
                    fields[name] = None if value in (None, "", 0, "0") else kind(float(value))
                except (TypeError, ValueError):
                    raise _bad_request(what) from None
                if fields[name] is not None and not low <= fields[name] <= high:
                    raise _bad_request(what)
        if "watering" in body:
            try:
                fields["watering"] = json.dumps(checked_rule(body["watering"], rule_of(s.db.device(device_id))))
            except RuleError as exc:
                raise _bad_request(exc)
        if "tank_ml" in fields and fields["tank_ml"] and not s.db.device(device_id)["tank_ml"]:
            fields["tank_filled"] = time.time()  # a tank just set up: full from now
        if "tags" in body:
            tags = body["tags"] if isinstance(body["tags"], list) else str(body["tags"]).split(",")
            fields["tags"] = ",".join(sorted({t.strip().lower() for t in tags if t.strip()}))
        changes = described_changes(s.db.device(device_id), fields)
        device = s.db.upsert_device(device_id, **fields)
        if changes:
            s.db.add_activity(device_id, "edit", "Changed: " + ", ".join(changes))
        s.events.publish("device", device=s.inventory.describe(device))
        s.alerts.scan()
        return s.inventory.describe(device)

    @app.delete("/api/devices/{device_id}")
    async def delete_device(device_id: str):
        if not s.db.delete_device(device_id):
            raise HTTPException(404, "Unknown device")
        s.photos.delete(device_id)
        s.events.publish("devices")
        return {"deleted": device_id}

    @app.post("/api/devices/remove-simulated")
    async def remove_simulated():
        """Removes the simulated boards (at a loopback address, such as 127.0.0.2) and their history."""
        removed = []
        for device in s.db.devices():
            try:
                simulated = ipaddress.ip_address(device["address"].split("%")[0]).is_loopback
            except ValueError:
                continue
            if simulated:
                s.db.purge_device(device["device_id"])
                s.photos.delete(device["device_id"])
                removed.append(device["device_id"])
        if removed:
            s.events.publish("devices")
            s.alerts.scan()
        return {"removed": removed}

    @app.get("/api/devices/{device_id}/photo")
    async def device_photo(device_id: str):
        found = s.photos.read(device_id) if s.db.device(device_id) else None
        if found is None:
            raise HTTPException(404, "No photo")
        data, content_type = found
        return Response(data, media_type=content_type, headers={"Cache-Control": "no-cache"})

    @app.post("/api/devices/{device_id}/photo")
    async def set_device_photo(device_id: str, request: Request, taken: float = 0):
        """Adds a photo to the device's timeline. 'taken': when (Unix time; the file's date, or now)."""
        if s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        if not 946684800 <= taken <= time.time() + DAY_S:  # after 2000, and not in the future
            taken = time.time()
        try:
            s.photos.add(device_id, await request.body(), taken)
        except PictureError as exc:
            raise _bad_request(exc)
        return _photo_changed(device_id, True)

    def _photo_changed(device_id, any_left):
        device = s.inventory.describe(s.db.upsert_device(device_id, photo=time.time() if any_left else None))
        s.events.publish("device", device=device)
        return device

    @app.get("/api/devices/{device_id}/photos")
    async def device_photos(device_id: str):
        if s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        try:
            return [{"taken": t} for t in s.photos.timeline(device_id)]
        except PictureError as exc:
            raise _bad_request(exc)

    @app.get("/api/devices/{device_id}/photos/{taken}")
    async def device_photo_taken(device_id: str, taken: int):
        found = s.photos.read(device_id, taken) if s.db.device(device_id) else None
        if found is None:
            raise HTTPException(404, "No such photo")
        data, content_type = found
        return Response(data, media_type=content_type, headers={"Cache-Control": "max-age=86400"})

    @app.delete("/api/devices/{device_id}/photos/{taken}")
    async def delete_device_photo_taken(device_id: str, taken: int):
        if s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        try:
            left = s.photos.remove(device_id, taken)
        except PictureError as exc:
            raise _bad_request(exc)
        return _photo_changed(device_id, left > 0)

    @app.delete("/api/devices/{device_id}/photo")
    async def delete_device_photo(device_id: str):
        """Removes all of the device's photos."""
        if s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        s.photos.delete(device_id)
        return _photo_changed(device_id, False)

    @app.post("/api/discover")
    async def discover():
        if not discovery.discovery_available():
            raise _bad_request("Discovery needs the zeroconf package")
        found = await s.inventory.discover()
        s.events.publish("devices")
        return {"found": found}

    @app.post("/api/devices/{device_id}/refresh")
    async def refresh(device_id: str):
        try:
            device = s.inventory.describe(await s.inventory.refresh(device_id))
        except InventoryError as exc:
            raise _bad_request(exc)
        s.alerts.scan()
        return device

    @app.post("/api/refresh")
    async def refresh_all():
        devices = await s.inventory.refresh_all()
        s.alerts.scan()
        return devices

    @app.post("/api/devices/{device_id}/flashed")
    async def device_flashed(device_id: str, body: dict):
        """A board flashed over SWD from another computer (scripts/flash-swd.ps1): the image it runs
        now, so its firmware and bootloader key show before the app can read it (a board that has to
        join first, say), and the flash in its timeline. Its next read confirms it."""
        if s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        image_hash = str(body.get("image_hash", "")).strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", image_hash):
            raise _bad_request("image_hash: the image's SHA-256 (64 hex digits), as imgtool's 'Image digest' gives it")
        image = s.db.image(image_hash)
        fields = {"image_hash": image_hash}
        if image is not None:
            fields["image_version"] = image["version"]
        commit = str(body.get("git_commit") or (image or {}).get("git_commit") or "").strip()
        if re.fullmatch(r"[0-9a-f]{7,40}", commit):
            fields["fw_version"] = commit
        device = s.db.upsert_device(device_id, **fields)
        key = s.inventory.boot_key(image_hash) if s.inventory.boot_key else None
        by = str(body.get("by", "")).strip()[:60]
        s.db.add_activity(device_id, "update", "Flashed over SWD" + (f" from {by}" if by else "") +
                          f": {'v' + image['version'] + ' · ' if image else ''}{image_hash[:8]}" +
                          (f" ({commit})" if "fw_version" in fields else "") +
                          {"yours": ", its bootloader with your key", "development": ", its bootloader with the development key"}.get(key, ""))
        s.alerts.update_succeeded(device_id)  # its failed updates are behind it
        described = s.inventory.describe(device)
        s.events.publish("device", device=described)
        return described

    @app.post("/api/devices/{device_id}/slots")
    async def slots(device_id: str, body: dict = None):
        body = body or {}
        try:
            return await s.inventory.read_slots(device_id, body.get("transport", "udp"), body.get("serial_port", ""))
        except InventoryError as exc:
            raise _bad_request(exc)

    # ------------------------------------------------------------ the board's own settings (mcumgr group 64)

    def _not_updating(device_ids):
        job = s.updates.running_job()
        if job is not None and any(t.device_id in device_ids for t in job.targets):
            raise _bad_request("An update is running on this board: wait for it to finish")

    @app.post("/api/devices/{device_id}/board-settings/read")
    async def board_settings(device_id: str, body: dict = None):
        body = body or {}
        _not_updating([device_id])
        try:
            return await s.inventory.board_settings(device_id, body.get("transport", "udp"), body.get("serial_port", ""))
        except InventoryError as exc:
            raise _bad_request(exc)

    @app.put("/api/devices/{device_id}/board-settings")
    async def set_board_settings(device_id: str, body: dict):
        _not_updating([device_id])
        values = body.get("values")
        if not isinstance(values, dict) or not values:
            raise _bad_request("No settings to change")
        try:
            return await s.inventory.set_board_settings(device_id, values, body.get("transport", "udp"),
                                                        body.get("serial_port", ""))
        except (InventoryError, ValueError, TypeError) as exc:
            raise _bad_request(exc)

    @app.post("/api/devices/{device_id}/board-settings/sample")
    async def sample_soil(device_id: str, body: dict = None):
        body = body or {}
        _not_updating([device_id])
        try:
            return await s.inventory.sample_soil(device_id, body.get("transport", "udp"), body.get("serial_port", ""))
        except InventoryError as exc:
            raise _bad_request(exc)

    @app.post("/api/devices/{device_id}/forget-network")
    async def forget_network(device_id: str, body: dict = None):
        body = body or {}
        _not_updating([device_id])
        try:
            return await s.inventory.forget_network(device_id, body.get("transport", "udp"), body.get("serial_port", ""))
        except InventoryError as exc:
            raise _bad_request(exc)

    @app.post("/api/board-settings")
    async def set_fleet_settings(body: dict):
        device_ids = [str(d) for d in body.get("device_ids", [])]
        values = body.get("values")
        if not device_ids or not isinstance(values, dict) or not values:
            raise _bad_request("Choose the boards and the settings to change")
        _not_updating(device_ids)
        try:
            return {"results": await s.inventory.set_fleet_settings(device_ids, values)}
        except (ValueError, TypeError) as exc:
            raise _bad_request(exc)

    @app.get("/api/devices/{device_id}/timeline")
    async def device_timeline(device_id: str, limit: int = 300):
        device = s.db.device(device_id)
        if device is None:
            raise HTTPException(404, "Unknown device")
        return feed.device_timeline(s.db, device, s.photos, max(1, min(limit, 1000)))

    @app.get("/api/graph")
    async def graph(metric: str = "soil_moisture", days: int = 7, device_ids: str = ""):
        try:
            return await asyncio.to_thread(fleet.graph, s.db, s.inventory, metric, max(1, min(days, 365)),
                                           [d for d in device_ids.split(",") if d])
        except ValueError as exc:
            raise _bad_request(exc)

    @app.get("/api/fleet-health")
    async def fleet_health():
        return await asyncio.to_thread(fleet.fleet_health, s.db, s.inventory)

    @app.get("/api/devices/{device_id}/details")
    async def device_details(device_id: str, days: int = 30):
        device = s.db.device(device_id)
        if device is None:
            raise HTTPException(404, "Unknown device")
        since = time.time() - max(1, min(days, 365)) * 86400
        target = fleet.water_target(device, s.settings)
        effect_since = time.time() - 90 * 86400
        described = s.inventory.describe(device)
        return {"device": described, "autowater": s.autowater.explain(described),
                "health": {**fleet.device_health(s.db, device, s.db.release_image(), target=target, weather=s.weather),
                           "pump_effect": fleet.pump_effect(s.db.readings(device_id, effect_since),
                                                            s.db.activity(device_id, effect_since))},
                "readings": s.db.readings(device_id, since), "links": s.db.link_samples(device_id, since),
                "updates": s.db.updates(device_id, limit=50), "network_events": s.db.network_events_for(device_id),
                "activity": s.db.activity(device_id, since), "care": s.db.care_tasks(device_id),
                "watering_report": fleet.watering_report(
                    s.db.readings(device_id, time.time() - fleet.REPORT_DAYS * 86400),
                    s.db.activity_kind_since(device_id, "pump", time.time() - fleet.REPORT_DAYS * 86400)),
                "restarts": s.db.recent_activity(device_id, "restart", 20),
                "round_trips": s.db.round_trips_for(device_id, since),
                "drain": await asyncio.to_thread(fleet.battery_drain, s.db, device)}

    @app.post("/api/devices/{device_id}/tank/refilled")
    async def tank_refilled(device_id: str):
        """Its water tank is full again: it's counted from now."""
        device = s.db.device(device_id)
        if device is None:
            raise HTTPException(404, "Unknown device")
        if not device["tank_ml"]:
            raise _bad_request("Set its tank's size first (on its page, Watering)")
        device = s.inventory.describe(s.db.upsert_device(device_id, tank_filled=time.time()))
        s.db.add_activity(device_id, "tank", "Water tank refilled")
        s.events.publish("device", device=device)
        s.alerts.scan()
        return device

    @app.post("/api/devices/{device_id}/pump")
    async def pump(device_id: str, body: dict):
        on = body.get("on")
        try:
            result = await s.inventory.pump(device_id, on=None if on is None else bool(on), seconds=body.get("seconds"))
        except InventoryError as exc:
            raise _bad_request(exc)
        if on:
            s.db.add_activity(device_id, "pump", f"Pump started from the app ({result['duration']} s)")
        return result

    @app.post("/api/slots/read-all")
    async def read_all_slots():
        return await s.inventory.read_all_slots()

    @app.get("/api/dashboard")
    async def dashboard():
        return await asyncio.to_thread(fleet.dashboard, s.db, s.inventory, s.network.last(), s.weather)

    @app.get("/api/firmware/newest")
    async def newest_firmware():
        """The newest build, and the boards not running it yet (null when every board runs it):
        the dashboard's and the Devices view's notice, with its Update button."""
        return await asyncio.to_thread(fleet.newest_build, s.db, s.inventory.devices())

    @app.post("/api/firmware/update-all")
    async def update_all_firmware(body: dict = None):
        """Updates the boards not running the image the fleet should run (fleet_image) to it, with
        the default options: one after the other, stopping at the first failure, low batteries
        skipped, a test the bootloader takes back if it fails. 'image_hash', when given, must be
        that image (what the page showed, not a newer build since). A dashboard link may ask this,
        not for another image or other options."""
        newest = await asyncio.to_thread(fleet.newest_build, s.db, s.inventory.devices())
        if newest is None:
            raise _bad_request("Every board runs the newest firmware already")
        wanted = str((body or {}).get("image_hash", "") or "")
        if wanted and wanted != newest["image_hash"]:
            raise HTTPException(409, f"The firmware to update to is now {newest['version']}: look again")
        return await start_update({"image_hash": newest["image_hash"],
                                   "targets": [{"device_id": b["device_id"]} for b in newest["boards"]],
                                   "stop_on_failure": True, "staged": False, "ignore_battery": False, "permanent": False})

    @app.get("/api/wall")
    async def wall():
        return await asyncio.to_thread(fleet.wall, s.db, s.inventory, None, s.weather)

    # ------------------------------------------------------------ the weather (weather.py)

    @app.get("/api/weather")
    async def weather_state(request: Request, since: float = None, until: float = None):
        """The weather's hours (the last 7 days, or since/until), now and the coming days; where
        the plants are only for this computer and signed-in devices (not a dashboard link)."""
        if s.weather is None:
            return {"enabled": False}
        return await asyncio.to_thread(s.weather.describe, since, until, request.state.access in ("local", "remote"))

    @app.get("/api/weather/places")
    async def weather_places(q: str = ""):
        try:
            return await s.weather.places(q)
        except weather.WeatherError as exc:
            raise HTTPException(502, str(exc))

    @app.put("/api/weather")
    async def put_weather(request: Request, body: dict):
        """Where the plants are ({place, latitude, longitude}, from the places found), or {place: ''}: none."""
        try:
            await s.weather.set_place(body.get("place"), body.get("latitude"), body.get("longitude"))
        except ValueError as exc:
            raise _bad_request(exc)
        except weather.WeatherError as exc:
            config.save_settings(s.data_dir, s.settings)  # the place is kept: the next hourly try fetches it
            raise HTTPException(502, str(exc))
        config.save_settings(s.data_dir, s.settings)
        return await weather_state(request)

    @app.get("/api/devices/{device_id}/weather")
    async def device_weather(device_id: str):
        """Its drying day by day with each day's weather, and how they go together."""
        if s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        return await asyncio.to_thread(s.weather.board, device_id)

    # ------------------------------------------------------------ care tasks: fertilize, repot...

    def _care_values(body, partial=False):
        """{what, every_days, due} from the page, checked (only those given, when 'partial')."""
        values = {}
        if "what" in body or not partial:
            values["what"] = " ".join(str(body.get("what") or "").split())[:60]
            if not values["what"]:
                raise _bad_request("Say what to do (such as: Fertilize)")
        if "every_days" in body or not partial:
            try:
                values["every_days"] = int(body.get("every_days"))
            except (TypeError, ValueError):
                raise _bad_request("Every how many days: a number from 1 to 365") from None
            if not 1 <= values["every_days"] <= 365:
                raise _bad_request("Every how many days: a number from 1 to 365")
        if "due" in body or not partial:
            try:
                values["due"] = float(body.get("due") or time.time())
            except (TypeError, ValueError):
                raise _bad_request("When: a time") from None
            if abs(values["due"] - time.time()) > 400 * DAY_S:
                raise _bad_request("When: within a year")
        return values

    def _care_changed(device_id):
        device = s.db.device(device_id)
        if device is not None:
            s.events.publish("device", device=s.inventory.describe(device))

    @app.get("/api/devices/{device_id}/care")
    async def care_tasks(device_id: str):
        return s.db.care_tasks(device_id)

    @app.post("/api/devices/{device_id}/care")
    async def add_care_task(device_id: str, body: dict):
        if s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        task = s.db.add_care_task(device_id, **_care_values(body))
        s.db.add_activity(device_id, "care", f"Care task added: {task['what']}, every {task['every_days']} days")
        _care_changed(device_id)
        return task

    def _task(task_id):
        task = s.db.care_task(task_id)
        if task is None:
            raise HTTPException(404, "No such care task")
        return task

    @app.patch("/api/care/{task_id}")
    async def edit_care_task(task_id: int, body: dict):
        task = _task(task_id)
        values = _care_values(body, partial=True)
        task = s.db.update_care_task(task_id, **values) if values else task
        _care_changed(task["device_id"])
        return task

    @app.delete("/api/care/{task_id}")
    async def delete_care_task(task_id: int):
        task = _task(task_id)
        s.db.delete_care_task(task_id)
        s.db.add_activity(task["device_id"], "care", f"Care task removed: {task['what']}")
        _care_changed(task["device_id"])
        return {"deleted": task_id}

    @app.post("/api/care/{task_id}/done")
    async def care_done(task_id: int):
        """Done: next due its number of days from now."""
        task = _task(task_id)
        now = time.time()
        task = s.db.update_care_task(task_id, last_done=now, due=now + task["every_days"] * DAY_S)
        s.db.add_activity(task["device_id"], "care", f"Done: {task['what']}")
        _care_changed(task["device_id"])
        return task

    @app.get("/api/away")
    async def away(until: float = 0):
        """What would go wrong while away: until 'until', else the away date set (none: nothing)."""
        until = until or s.settings.away_until
        if until <= time.time():
            return {"until": 0, "plants": []}
        return {"until": until, "plants": await asyncio.to_thread(fleet.away_check, s.db, s.inventory, until)}

    @app.put("/api/away")
    async def set_away(body: dict):
        """Away until a time (0 or none: back). The plants are checked for it."""
        try:
            until = float(body.get("until") or 0)
        except (TypeError, ValueError):
            raise _bad_request("until: a time") from None
        if until and not time.time() < until < time.time() + 366 * DAY_S:
            raise _bad_request("Away until a day in the coming year")
        s.settings.update({"away_until": until})
        config.save_settings(s.data_dir, s.settings)
        s.events.publish("devices")  # the plants' pages show it
        return await away()

    @app.get("/api/summary")
    async def weekly_summary(days: int = 7, end: float = 0):
        return await asyncio.to_thread(summary.build, s.db, s.inventory, s.settings, max(1, min(days, 90)), end or None)

    @app.post("/api/demo")
    async def start_demo():
        """Starts the demo (a second copy of the app, with simulated boards) and returns its address."""
        if s.demo:
            raise _bad_request("This is the demo already")
        try:
            return {"url": await demo.launch_async()}
        except OSError as exc:
            raise _bad_request(f"The demo didn't start: {exc}")

    @app.get("/api/activity-feed")
    async def activity_feed(before: float = 0, limit: int = 30):
        return await asyncio.to_thread(feed.build, s.db, s.inventory, s.photos, before or None, max(1, min(limit, 200)))

    @app.get("/api/battery-drain")
    async def battery_drain():
        return await asyncio.to_thread(fleet.drain_by_image, s.db, s.inventory)

    @app.post("/api/doctor")
    async def doctor(body: dict = None):
        device_id = (body or {}).get("device_id") or None
        if device_id and s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        return await s.doctor.check(device_id)

    @app.post("/api/network/ping-all")
    async def ping_all():
        """A silent ping to every board at once (no beep), for its way on the map: [{device_id, ok, ms, error}]."""
        return await s.inventory.ping_all()

    @app.post("/api/devices/{device_id}/ping")
    async def ping(device_id: str):
        try:
            await s.inventory.ping(device_id)
        except InventoryError as exc:
            raise _bad_request(exc)
        s.db.add_activity(device_id, "ping", "Beeped, to be found")
        return {"ok": True}

    # ------------------------------------------------------------ the CoAP tab

    @app.get("/api/coap/resources")
    async def coap_resources():
        return {"resources": coap.RESOURCES, "methods": list(coap.METHODS)}

    @app.post("/api/devices/{device_id}/coap")
    async def coap_request(device_id: str, body: dict):
        """A CoAP request to a board: {method, path, payload (text) or payload_hex, query: [...],
        confirmable}. The answer, described for people (coap.describe), or why there's none."""
        device = s.db.device(device_id)
        if device is None:
            raise HTTPException(status_code=404, detail="Unknown device")
        if not device["address"]:
            raise _bad_request("This board has no network address")
        _not_updating([device_id])
        method = str(body.get("method", "GET")).upper()
        if method not in coap.METHODS:
            raise _bad_request(f"Unknown method {method}: GET, POST, PUT or DELETE")
        path = str(body.get("path", "")).strip().strip("/")
        if (not re.fullmatch(r"[A-Za-z0-9._~-]{1,63}(/[A-Za-z0-9._~-]{1,63}){0,7}", path)
                or any(segment in (".", "..") for segment in path.split("/"))):
            raise _bad_request("A path such as data, or a/b (letters, digits, . _ ~ -)")
        query = [str(q).strip() for q in body.get("query") or [] if str(q).strip()]
        if len(query) > 8 or any(len(q) > 128 or not q.isprintable() for q in query):
            raise _bad_request("A query is up to 8 items such as from=0")
        try:
            payload = bytes.fromhex(body["payload_hex"]) if body.get("payload_hex") else str(body.get("payload", "")).encode()
        except ValueError:
            raise _bad_request("The payload isn't hex, such as 31 or 01 ff")
        if len(payload) > 512:
            raise _bad_request("The payload is up to 512 bytes")
        confirmable = bool(body.get("confirmable", True))
        started = time.perf_counter()
        try:
            code, answer = await coap.request(device["address"], path, coap.METHODS[method], payload,
                                              port=s.settings.coap_port, query=tuple(query),
                                              ack_timeout=s.settings.coap_timeout_s, confirmable=confirmable,
                                              timeout=None if confirmable else s.settings.coap_timeout_s * 2)
            result = {"answered": True, **coap.describe(path, code, answer)}
        except TimeoutError:
            result = {"answered": False, "detail": "No answer" + ("" if confirmable else
                                                                 " (a non-confirmable request may get none)")}
        except (coap.CoapError, OSError) as exc:
            result = {"answered": False, "detail": str(exc)}
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        if method != "GET":  # a change: in its timeline
            shown = payload.decode("utf-8", errors="replace") if payload.isascii() else payload.hex(" ")
            outcome = f"{result['code']} {result['code_name']}".strip() if result["answered"] else result["detail"]
            s.db.add_activity(device_id, "coap", f"CoAP {method} {path}{f' {shown[:40]!r}' if payload else ''}: {outcome}")
        return result

    @app.get("/api/serial-ports")
    async def ports():
        try:
            return serial_ports.list_ports()
        except ImportError:
            return []

    # ------------------------------------------------------------ images

    def _signature(image_hash, key):
        return s.signing.check(image_hash, lambda: s.images.data(image_hash), key)

    @app.get("/api/images")
    async def images():
        key = await asyncio.to_thread(s.signing.public_key)
        return [{**image, **await asyncio.to_thread(_signature, image["hash"], key)} for image in s.db.images()]

    @app.post("/api/images")
    async def add_image(request: Request, filename: str = "app_update.bin", notes: str = ""):
        data = await request.body()
        try:
            return s.images.add(data, filename, notes)
        except mcuboot.ImageError as exc:
            raise _bad_request(exc)

    @app.get("/api/build-outputs")
    async def build_outputs():
        """Images built in this checkout (application/build*/zephyr/app_update.bin)."""
        result = []
        for variant, path in build_images(s.repository):
            try:
                info = mcuboot.parse_image(path.read_bytes())
            except (OSError, mcuboot.ImageError):
                continue
            data = path.read_bytes()
            result.append({"variant": variant, "path": str(path), "hash": info.hash, "version": info.mcumgr_version,
                           "size": info.size, "modified": path.stat().st_mtime,
                           "git_commit": build_commit(path.parent.parent),
                           "in_library": s.db.image(info.hash) is not None,
                           **s.signing.check(info.hash, lambda: data)})
        return result

    @app.post("/api/build-outputs/{variant}/import")
    async def import_build(variant: str):
        for name, path in build_images(s.repository):
            if name == variant:
                try:
                    return s.images.add(path.read_bytes(), path.name,
                                        f"{variant} build, {time.strftime('%Y-%m-%d %H:%M', time.localtime(path.stat().st_mtime))}",
                                        build_commit(path.parent.parent))
                except (OSError, mcuboot.ImageError) as exc:
                    raise _bad_request(exc)
        raise HTTPException(404, "No such build")

    @app.patch("/api/images/{image_hash}")
    async def edit_image(image_hash: str, body: dict):
        image = s.db.image(image_hash)
        if image is None:
            raise HTTPException(404, "Unknown image")
        return s.db.add_image(image_hash, image["version"], image["filename"], image["size"],
                              str(body.get("notes", image["notes"])))

    @app.post("/api/release")
    async def set_release(body: dict):
        """Marks the image the fleet should run, or none (image_hash null)."""
        image_hash = body.get("image_hash")
        if image_hash and s.db.image(image_hash) is None:
            raise HTTPException(404, "Unknown image")
        s.db.set_release(image_hash)
        s.events.publish("devices")
        return {"release": s.db.release_image()}

    @app.get("/api/images/{image_hash}/changes")
    async def image_changes(image_hash: str, device_id: str):
        image, device = s.db.image(image_hash), s.db.device(device_id)
        if image is None or device is None:
            raise HTTPException(404, "Unknown image or device")
        try:
            result = await asyncio.to_thread(changes, s.repository, device["fw_version"], image["git_commit"])
        except ValueError as exc:
            raise _bad_request(exc)
        return {"from": device["fw_version"], "to": image["git_commit"], **result}

    @app.delete("/api/images/{image_hash}")
    async def delete_image(image_hash: str):
        if not s.images.delete(image_hash):
            raise HTTPException(404, "Unknown image")
        return {"deleted": image_hash}

    # ------------------------------------------------------------ build profiles and builds

    @app.get("/api/kconfig")
    async def kconfig_schema():
        try:
            return {"schema": s.builds.schema(), "variants": list(VARIANTS)}
        except OSError as exc:
            raise _bad_request(exc)

    @app.get("/api/profiles")
    async def profiles():
        return s.db.profiles()

    @app.put("/api/profiles/{name}")
    async def save_profile(name: str, body: dict):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}", name):
            raise _bad_request("A profile name has 1 to 40 letters, digits, spaces, dots, dashes or underscores")
        variant = body.get("variant", "battery")
        if variant not in VARIANTS:
            raise _bad_request(f"Unknown variant {variant}")
        try:
            settings = kconfig.validate(s.builds.schema(), dict(body.get("settings", {})))
        except kconfig.KconfigError as exc:
            raise _bad_request(exc)
        return s.db.save_profile(name, variant, settings, str(body.get("notes", "")))

    @app.delete("/api/profiles/{name}")
    async def delete_profile(name: str):
        if not s.db.delete_profile(name):
            raise HTTPException(404, "Unknown profile")
        return {"deleted": name}

    @app.get("/api/build-checks")
    async def build_checks():
        return s.builds.checks()

    @app.get("/api/firmware-builds")
    async def firmware_builds():
        return s.db.builds()

    def _fleet_key():
        """The key to sign a build with, from the images the boards run: the development key when
        more of them run images signed with it than with yours (their bootloader most likely
        still has it, and would refuse your key)."""
        signers = {}
        for device in s.db.devices():
            running = device["image_hash"]
            if running and s.db.image(running) is not None:
                signer = _signature(running, None)["signer"]
                signers.setdefault(signer, []).append(naming.display_name(device))
        development, yours = signers.get("development", []), signers.get("yours", [])
        if development and len(development) > len(yours):
            return {"sign_with": "development", "development": development, "yours": yours,
                    "why": f"{len(development)} of the boards run an image signed with the development key: their "
                           "bootloader most likely only accepts that key"}
        return {"sign_with": "yours", "development": development, "yours": yours,
                "why": f"{len(yours)} of the boards run an image signed with your key" if yours else ""}

    @app.get("/api/firmware-builds/key")
    async def build_key():
        """The key to sign the next build with, from what the boards run."""
        return await asyncio.to_thread(_fleet_key)

    @app.get("/api/firmware-builds/{build_id}")
    async def firmware_build(build_id: int):
        if s.builds.running() and s.builds.current["id"] == build_id:
            return {**s.builds.current, "log": "\n".join(s.builds.log)}
        build = s.db.build(build_id, with_log=True)
        if build is None:
            raise HTTPException(404, "Unknown build")
        return build

    @app.post("/api/firmware-builds")
    async def start_build(body: dict):
        """409 when nothing changed since a build whose image is in the library ('force' builds anyway)."""
        try:
            return s.builds.start(str(body.get("profile", "")), bool(body.get("allow_development_key", False)),
                                  str(body.get("sign_with", "yours")), bool(body.get("force", False)))
        except AlreadyBuilt as exc:
            raise HTTPException(409, str(exc))
        except (BuildError, kconfig.KconfigError, OSError) as exc:
            raise _bad_request(exc)

    @app.post("/api/firmware-builds/cancel")
    async def cancel_build():
        try:
            s.builds.cancel()
        except BuildError as exc:
            raise _bad_request(exc)
        return {"cancelling": True}

    # ------------------------------------------------------------ updates

    def _development_boards(image_hash, targets):
        """The boards (names) that run an image signed with the development key, when this image
        is signed with your key: their bootloader most likely still has the development key, and
        would refuse it (MCUboot reverts the update on every one of them)."""
        if s.db.image(image_hash) is None or _signature(image_hash, None)["signer"] != "yours":
            return []
        names = []
        for target in targets:
            device = s.db.device(str(target.get("device_id", ""))) if isinstance(target, dict) else None
            running = device["image_hash"] if device else ""
            if running and s.db.image(running) is not None and _signature(running, None)["signer"] == "development":
                names.append(naming.display_name(device))
        return names

    @app.post("/api/updates")
    async def start_update(body: dict):
        image_hash = str(body.get("image_hash", ""))
        if s.db.image(image_hash) is not None and not body.get("allow_unverified"):
            check = await asyncio.to_thread(_signature, image_hash, None)
            if check["signer"] in signing.REFUSED:
                raise _bad_request(f"{check['detail']}. Start it anyway only for the simulator, or a board "
                                   "with a development bootloader.")
        if not body.get("allow_key_change"):
            boards = await asyncio.to_thread(_development_boards, image_hash, list(body.get("targets", [])))
            if boards:
                one = len(boards) == 1
                raise HTTPException(409, f"{', '.join(boards)} {'runs' if one else 'run'} an image signed with the "
                                         f"development key, so {'its' if one else 'their'} bootloader most likely only "
                                         "accepts that key: this image is signed with yours, and would be refused "
                                         "(MCUboot reverts the update). Build it with 'sign with: development key', "
                                         "or go on if the bootloader was flashed with your key.")
        try:
            job = s.updates.start(image_hash, list(body.get("targets", [])), bool(body.get("stop_on_failure", True)),
                                  bool(body.get("staged", False)), s.console, bool(body.get("ignore_battery", False)),
                                  permanent=bool(body.get("permanent", False)))
        except UpdateError as exc:
            raise _bad_request(exc)
        return job.as_dict()

    # ------------------------------------------------------------ for the HA CoAP integration

    def _last_update_of(device_id):
        """The newest update job's step for a board: {status, step, progress, message}, or None."""
        for job_item in sorted(s.updates.jobs.values(), key=lambda j: j.created, reverse=True):
            for target in job_item.targets:
                if target.device_id == device_id:
                    return {"job": job_item.id, "status": target.status, "step": target.step,
                            "progress": target.progress, "message": target.message}
        return None

    @app.get("/api/ha/firmware")
    async def ha_firmware():
        """The image the fleet should run ('release': the release image when one is marked, otherwise
        the newest battery build: what HA offers to install), and what each board runs (with its last
        update's state)."""
        release = await asyncio.to_thread(fleet.fleet_image, s.db)
        commits = {i["hash"]: i["git_commit"] for i in s.db.images()}
        return {
            "release": {"hash": release["hash"], "version": release["version"], "git_commit": release["git_commit"],
                        "notes": release["notes"]} if release else None,
            "running": s.updates.running_job() is not None,
            "devices": [{"device_id": d["device_id"], "name": naming.display_name(d), "image_hash": d["image_hash"],
                         "image_version": d["image_version"], "git_commit": commits.get(d["image_hash"], "") or d["fw_version"],
                         "update": _last_update_of(d["device_id"])} for d in s.db.devices()],
        }

    def _ha_plants():
        now = time.time()
        result = []
        round_trips = s.db.last_round_trips()
        # The open alerts (not dismissed): each board's with it, the rest (the network's, the border router's) apart
        shown = lambda a: {"key": a["key"], "kind": a["kind"], "message": a["message"], "raised": a["raised"]}
        open_alerts = s.alerts.state()["open"]
        for_device = {}
        for alert in open_alerts:
            for_device.setdefault(alert["device_id"], []).append(shown(alert))
        for device in s.inventory.devices():
            on_usb = device["power"] in fleet.ON_USB
            readings = s.db.readings(device["device_id"], since=now - fleet.FORECAST_WINDOW_DAYS * DAY_S)
            forecast = None if on_usb else fleet.battery_forecast(readings)
            tank = device["tank"]
            result.append({
                "device_id": device["device_id"], "name": naming.display_name(device), "on_usb": on_usb,
                "battery_days_left": round(forecast["days_left"], 1) if forecast else None,
                "tank": {key: tank[key] for key in ("size_ml", "left_ml", "percent", "low", "per_day_ml", "filled")}
                | {"days_left": round(tank["days_left"], 1) if tank["days_left"] is not None else None} if tank else None,
                "care": [{key: task[key] for key in ("id", "what", "every_days", "due", "last_done")}
                         for task in s.db.care_tasks(device["device_id"])],
                "photo": device["photo"],  # when its newest photo was added (/api/devices/<id>/photo), or None
                # Its last silent ping (Ping all, or the timed ones): {time, ms (None: no answer)}, or None
                "round_trip": round_trips.get(device["device_id"]),
                "alerts": for_device.get(device["device_id"], []),
                # The sensors it couldn't read at its last sample (1 air, 2 fuel gauge, 4 soil; None: firmware
                # that doesn't say), and its battery's voltage (mV, None when not read)
                "sensors_failed": device["sensors_failed"] if device["online"] else None,
                "battery_mv": device["battery_mv"],
            })
        return {"devices": result, "alerts": for_device.get("", [])}

    @app.get("/api/ha/plants")
    async def ha_plants():
        """Each plant's water tank (None: not tracked), its battery's days left (None: on USB, or
        no clear trend yet), its care tasks, when its photo was added (None: none), its last
        silent ping's round trip (None: never pinged), its open alerts, the sensors it couldn't read
        and its battery's voltage; and the open alerts about no board (the network, the border router)."""
        return await asyncio.to_thread(_ha_plants)

    @app.post("/api/ha/update")
    async def ha_update(body: dict):
        """Updates one board to the image the fleet should run (the release image, otherwise the
        newest battery build), as the Updates tab does, one board. Its signature isn't checked
        against this computer's key: it's the image chosen for the fleet (a board whose bootloader
        refuses it stays on the image it runs)."""
        device_id = str(body.get("device_id", ""))
        if s.db.device(device_id) is None:
            raise HTTPException(404, "Unknown device")
        release = await asyncio.to_thread(fleet.fleet_image, s.db)
        if release is None:
            raise _bad_request("No firmware to update to: build one, or choose a release image in the fleet manager's Images")
        return await start_update({"image_hash": release["hash"], "targets": [{"device_id": device_id}],
                                   "allow_unverified": True})

    @app.get("/api/updates")
    async def jobs():
        return [job.as_dict() for job in sorted(s.updates.jobs.values(), key=lambda j: j.created, reverse=True)]

    @app.get("/api/updates/{job_id}")
    async def job(job_id: str):
        if job_id not in s.updates.jobs:
            raise HTTPException(404, "Unknown job")
        return s.updates.jobs[job_id].as_dict()

    @app.post("/api/updates/{job_id}/continue")
    async def continue_update(job_id: str):
        try:
            return s.updates.resume(job_id).as_dict()
        except UpdateError as exc:
            raise _bad_request(exc)

    @app.post("/api/updates/{job_id}/cancel")
    async def cancel(job_id: str):
        try:
            return s.updates.cancel(job_id).as_dict()
        except UpdateError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/history")
    async def history(device_id: str = None):
        return s.db.updates(device_id)

    # ------------------------------------------------------------ the Thread network

    @app.get("/api/network")
    async def network():
        return s.network.state()

    @app.post("/api/network/refresh")
    async def refresh_network(request: Request):
        # From a dashboard link, not more than once a minute: the last reading, if it's that recent
        last = s.network.last()
        if getattr(request.state, "access", None) == "link" and last and \
                time.time() - (last.get("fetched") or 0) < LINK_NETWORK_GAP_S:
            return s.network.state()
        try:
            return await s.network.refresh()
        except NetworkError as exc:
            raise _bad_request(exc)

    @app.get("/api/network/history")
    async def network_history():
        return s.network.history()

    @app.get("/api/network/signal-history")
    async def network_signal_history(days: int = 7):
        """Each board's link to its parent over the last days (hourly): {device_id: [[time, dB]]}."""
        days = max(1, min(30, days))
        samples = await asyncio.to_thread(s.db.all_link_samples, time.time() - days * 86400)
        return network_signal_history_of(samples, days)

    @app.get("/api/network/round-trips")
    async def network_round_trips(days: int = 7):
        """Each board's silent pings (Ping all, and every 'ping_every_minutes' when that's on) over
        the last days: {device_id: {points: [[time, ms or null]], median_ms, answered_pct, last}}."""
        days = max(1, min(30, days))
        rows = await asyncio.to_thread(s.db.round_trips, time.time() - days * 86400)
        return round_trip_history(rows, days=days)

    @app.get("/api/network/board-links")
    async def network_board_links():
        """How well each board's link really works over the last day and week (linkhealth.py): the
        app's reads it answered, and the requests sent again; its radio's frames sent, resent and
        given up on: {device_id: {reads: {day, week}, radio: {day, week}}}."""
        return await asyncio.to_thread(linkhealth.board_links, s.db, time.time())

    @app.get("/api/network/markers")
    async def network_markers(device_id: str = ""):
        """The changes marked (a board moved, a new antenna, a router added), newest first, each with
        its board's link (every board's, for the whole network) before and after it (linkhealth.compare).
        With 'device_id': that board's and the whole network's."""
        def compared():
            now = time.time()
            return [linkhealth.compare(s.db, m, now) for m in s.db.markers(device_id or None)]
        return await asyncio.to_thread(compared)

    @app.post("/api/network/markers")
    async def add_network_marker(body: dict):
        """Marks a change: {text, device_id ('' or none: the whole network), time (default now)}."""
        text = str(body.get("text") or "").strip()
        device_id = str(body.get("device_id") or "")
        now = time.time()
        try:
            when = float(body["time"]) if body.get("time") is not None else now
        except (TypeError, ValueError):
            raise HTTPException(400, "The time isn't a time")
        if not text or len(text) > MARKER_TEXT_MAX:
            raise HTTPException(400, f"Say what changed (up to {MARKER_TEXT_MAX} characters)")
        if not now - MARKER_PAST_DAYS * 86400 <= when <= now + 60:
            raise HTTPException(400, f"A change from the last {MARKER_PAST_DAYS} days, not later than now")
        if device_id and s.db.device(device_id) is None:
            raise HTTPException(404, f"No board {device_id}")
        marker = s.db.add_marker(when, text, device_id, actor=current_actor.get())
        if device_id:
            s.db.add_activity(device_id, "network", f"Marked a change: {text}", when=when)  # in its timeline
        return linkhealth.compare(s.db, marker, now)

    @app.delete("/api/network/markers/{marker_id}")
    async def delete_network_marker(marker_id: int):
        if not s.db.delete_marker(marker_id):
            raise HTTPException(404, "No such marker")
        return {"deleted": marker_id}

    @app.get("/api/network/changes")
    async def network_changes(days: int = 14):
        """The network events of the last days, each parent change with why (after an update, a
        restart, its router gone, the network changing: 'why'; None: its link), for the chart of
        changes per day: [{id, time, device_id, message, why}]."""
        days = max(1, min(60, days))
        now = time.time()
        return await asyncio.to_thread(changes_with_reasons, s.db, now - days * 86400, now + 1)

    @app.get("/api/network/history/{snapshot_id}")
    async def network_snapshot(snapshot_id: int):
        topology = await asyncio.to_thread(s.network.snapshot, snapshot_id)
        if topology is None:
            raise HTTPException(404, "Unknown reading")
        return topology

    @app.post("/api/network/channel-scan")
    async def channel_scan():
        try:
            return await s.network.channel_scan()
        except NetworkError as exc:
            raise _bad_request(exc)

    @app.get("/api/network/floorplan")
    async def floorplan():
        info = s.network.floorplan_info()
        if info is None:
            raise HTTPException(404, "No floor plan")
        return FileResponse(s.network.floorplan_file, media_type=info["content_type"],
                            headers={"Cache-Control": "no-cache"})

    @app.post("/api/network/floorplan")
    async def set_floorplan(request: Request, name: str = ""):
        try:
            return s.network.set_floorplan(await request.body(), name)
        except NetworkError as exc:
            raise _bad_request(exc)

    @app.delete("/api/network/floorplan")
    async def remove_floorplan():
        s.network.remove_floorplan()
        return {"removed": True}

    @app.put("/api/network/positions/{node_key}")
    async def set_position(node_key: str, body: dict):
        try:
            x, y = body.get("x"), body.get("y")
            s.network.set_position(node_key, None if x is None else float(x), None if y is None else float(y))
        except (NetworkError, TypeError, ValueError) as exc:
            raise _bad_request(exc)
        return {"node_key": node_key, "x": x, "y": y}

    @app.post("/api/network/find-border-router")
    async def find_border_router():
        if not discovery.discovery_available():
            raise _bad_request("Finding the border router needs the zeroconf package")
        urls = await s.network.find_border_router(s.settings.discovery_timeout_s)
        if urls and not s.settings.border_router_url:
            s.settings.border_router_url = urls[0]
            config.save_settings(s.data_dir, s.settings)
        return {"found": urls, "border_router_url": s.settings.border_router_url}

    # ------------------------------------------------------------ serial console

    @app.get("/api/console")
    async def console_state():
        return s.console.state()

    @app.post("/api/console/open")
    async def console_open(body: dict):
        if body.get("device_id"):
            # Over the air: the board's 'log' resource
            device = s.db.device(str(body["device_id"]))
            if device is None:
                raise HTTPException(404, "No such device")
            options = {"port": s.settings.coap_port, "ack_timeout": s.settings.coap_timeout_s, "max_retransmit": 1}
            try:
                s.console.open_air(device, options)
            except ConsoleError as exc:
                raise _bad_request(exc)
            return s.console.state()
        job = s.updates.running_job()
        port = str(body.get("port", ""))
        if job and any(t.transport == "serial" and t.address == port for t in job.targets):
            raise _bad_request(f"An update is using {port}")
        try:
            s.console.open(asyncio.get_running_loop(), port, int(body.get("baudrate", 115200)))
        except (ConsoleError, ValueError, ImportError) as exc:
            raise _bad_request(exc)
        return s.console.state()

    @app.post("/api/console/close")
    async def console_close():
        s.console.close()
        return s.console.state()

    @app.post("/api/console/send")
    async def console_send(body: dict):
        try:
            s.console.send(str(body.get("text", "")))
        except ConsoleError as exc:
            raise _bad_request(exc)
        return {"sent": True}

    # ------------------------------------------------------------ setting up this PC to build

    @app.get("/api/setup")
    async def setup_state():
        return {**s.setup.state(), "checks": s.builds.checks()}

    @app.post("/api/setup/pskd")
    async def setup_pskd(body: dict = None):
        try:
            pskd = s.setup.set_pskd((body or {}).get("pskd") or None)
        except SetupError as exc:
            raise _bad_request(exc)
        return {"pskd": pskd, "checks": s.builds.checks()}

    @app.post("/api/setup/cancel")
    async def setup_cancel():
        try:
            s.setup.cancel()
        except SetupError as exc:
            raise _bad_request(exc)
        return {"cancelling": True}

    @app.post("/api/setup/{task}")
    async def setup_start(task: str):
        try:
            return s.setup.start(task)
        except SetupError as exc:
            raise _bad_request(exc)

    # ------------------------------------------------------------ flashing a board over SWD

    def _flashable():
        """The builds that can be flashed, with who signed them: the same key as their bootloader."""
        result = []
        for build in swd.hex_files(s.repository):
            signer = "unknown"
            if build["app"] is not None:
                try:
                    signer = s.signing.signer(build["app"].read_bytes())
                except (OSError, mcuboot.ImageError):
                    pass
            result.append({"variant": build["variant"], "path": str(build["path"]), "modified": build["modified"],
                           "signer": signer})
        return result

    @app.get("/api/swd")
    async def swd_state():
        return {"builds": await asyncio.to_thread(_flashable), "tools": swd.nrfutil_device_installed(),
                "jlink": swd.find_jlink() is not None}

    @app.get("/api/swd/probes")
    async def swd_probes():
        nrfutil = s.setup.nrfutil()
        if nrfutil is None or not swd.nrfutil_device_installed():
            raise _bad_request("Install the SWD flashing tools first (Set up this computer)")
        try:
            return await asyncio.to_thread(swd.probes, nrfutil)
        except swd.SwdError as exc:
            raise _bad_request(exc)

    @app.post("/api/swd/flash")
    async def swd_flash(body: dict):
        variant = str(body.get("variant", ""))
        build = next((b for b in await asyncio.to_thread(_flashable) if b["variant"] == variant), None)
        if build is None:
            raise _bad_request(f"No {variant} build to flash: build it first")
        if build["signer"] in signing.REFUSED and not body.get("allow_development_key"):
            raise _bad_request("This build's bootloader isn't made with your signing key: a board flashed with it "
                               "would accept updates signed with that key instead of yours")
        try:
            return s.setup.flash(Path(build["path"]), str(body.get("serial", "")), str(body.get("erase", "keep")),
                                 f"the {variant} build")
        except SetupError as exc:
            raise _bad_request(exc)

    # ------------------------------------------------------------ backups and export

    def _busy():
        if s.updates.running_job() is not None or s.builds.running():
            raise _bad_request("Wait for the update or build in progress to finish")

    @app.get("/api/backup")
    async def download_backup():
        data = await asyncio.to_thread(backup.create_backup, s.data_dir, s.db, s.settings)
        name = f"hacoap-manager-backup-{time.strftime('%Y%m%d-%H%M')}.zip"
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # Your private signing key, encrypted with a passphrase, in the backups (keybackup.py)

    def _key_error(exc):
        return _bad_request(str(exc))

    @app.get("/api/signing-key/backup")
    async def signing_key_backup():
        return await asyncio.to_thread(keybackup.status, s.repository, s.data_dir)

    @app.post("/api/signing-key/backup")
    async def save_signing_key_backup(body: dict):
        """Encrypts your key with the passphrase into the backups (the passphrase isn't kept)."""
        if body.get("passphrase") != body.get("again"):
            raise _bad_request("The two passphrases differ")
        try:
            result = await asyncio.to_thread(keybackup.save, s.repository, s.data_dir, str(body.get("passphrase") or ""))
        except keybackup.KeyBackupError as exc:
            raise _key_error(exc)
        await asyncio.to_thread(backup.auto_backup, s.data_dir, s.db, s.settings, min_age_hours=0)  # in a backup now
        return result

    @app.delete("/api/signing-key/backup")
    async def remove_signing_key_backup():
        keybackup.remove(s.data_dir)
        return await asyncio.to_thread(keybackup.status, s.repository, s.data_dir)

    @app.get("/api/signing-key/backup/file")
    async def signing_key_backup_file():
        path = s.data_dir / keybackup.FILE
        if not path.is_file():
            raise HTTPException(404, "No encrypted signing key yet")
        return Response(path.read_bytes(), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="hacoap-{keybackup.FILE}"'})

    @app.post("/api/signing-key/restore")
    async def restore_signing_key(body: dict):
        """Puts your key back from its encrypted copy (after restoring a backup on a new computer)."""
        try:
            return await asyncio.to_thread(keybackup.restore, s.repository, s.data_dir, str(body.get("passphrase") or ""))
        except keybackup.KeyBackupError as exc:
            raise _key_error(exc)

    @app.get("/api/backups")
    async def saved_backups():
        return backup.list_backups(s.data_dir)

    @app.get("/api/backups/copy")
    async def backup_copy_state():
        return {"folder": s.settings.backup_copy_dir, **(s.backup_copy or {})}

    @app.post("/api/backups/copy")
    async def copy_backup_now():
        """Copies the newest automatic backup to the chosen folder now (making one first if there's none)."""
        if not s.settings.backup_copy_dir.strip():
            raise _bad_request("Choose a folder first: Settings, Copy backups to")
        await asyncio.to_thread(_copy_backups, s, True)
        return {"folder": s.settings.backup_copy_dir, **(s.backup_copy or {})}

    @app.get("/api/backups/{name}")
    async def saved_backup(name: str):
        path = backup.backup_path(s.data_dir, name)
        if path is None:
            raise HTTPException(404, "Unknown backup")
        return FileResponse(path, media_type="application/zip", filename=path.name)

    @app.post("/api/restore")
    async def restore(request: Request):
        _busy()
        data = await request.body()
        try:
            result = await asyncio.to_thread(backup.restore_backup, data, s.data_dir, s.db, s.settings)
        except backup.BackupError as exc:
            raise _bad_request(exc)
        s.border_router.reload()
        s.events.publish("devices")
        s.events.publish("border-router")
        return result

    # ------------------------------------------------------------ the border router (Docker here)

    def _border_router_error(exc):
        return HTTPException(status_code=409 if str(exc).startswith("Busy") else 400, detail=str(exc))

    @app.get("/api/border-router")
    async def border_router_status():
        return await asyncio.to_thread(s.border_router.status)

    @app.get("/api/border-router/newest")
    async def border_router_newest(refresh: bool = False):
        """Whether Docker Hub has a newer build (asked at most every 6 hours, or now with refresh)."""
        return await asyncio.to_thread(s.border_router.newest, refresh)

    @app.get("/api/border-router/candidates")
    async def border_router_candidates():
        return await asyncio.to_thread(s.border_router.candidates)

    @app.get("/api/border-router/logs")
    async def border_router_logs(lines: int = 300, warnings: bool = False):
        try:
            return {"lines": await asyncio.to_thread(s.border_router.logs, lines, warnings)}
        except BorderRouterSetupError as exc:
            raise _border_router_error(exc)

    @app.get("/api/border-router/network")
    async def border_router_network():
        try:
            return await asyncio.to_thread(s.border_router.network_settings, False)
        except BorderRouterSetupError as exc:
            raise _border_router_error(exc)

    @app.post("/api/border-router/network/reveal")
    async def border_router_network_reveal():
        """With the network key: a POST (with the app's header), so no other page can read it."""
        try:
            return await asyncio.to_thread(s.border_router.network_settings, True)
        except BorderRouterSetupError as exc:
            raise _border_router_error(exc)

    @app.post("/api/border-router/network")
    async def border_router_network_import(body: dict):
        try:
            return s.border_router.import_dataset(str(body.get("dataset", "")))
        except BorderRouterSetupError as exc:
            raise _border_router_error(exc)

    @app.post("/api/border-router/setup")
    async def border_router_setup(body: dict):
        try:
            return s.border_router.setup(str(body.get("rcp_device", "")), str(body.get("infra_if", "")))
        except BorderRouterSetupError as exc:
            raise _border_router_error(exc)

    @app.post("/api/border-router/commission")
    async def border_router_commission(body: dict):
        """Lets boards with the PSKd join for a few minutes (the PSKd isn't kept)."""
        try:
            return s.border_router.commission(str(body.get("pskd", "")), int(body.get("minutes", 10)),
                                              str(body.get("eui64", "") or "*"))
        except (BorderRouterSetupError, ValueError) as exc:
            raise _border_router_error(exc)

    @app.get("/api/border-router/names")
    async def border_router_names():
        """The border router's name registry (SRP): each name with its board, and the boards without one."""
        try:
            registry = await asyncio.to_thread(s.border_router.name_registry)
        except BorderRouterSetupError as exc:
            raise _border_router_error(exc)
        devices = await asyncio.to_thread(s.inventory.devices)
        return describe_registry(registry, devices)

    @app.post("/api/border-router/names/restart")
    async def border_router_restart_names():
        """Restarts the border router's name registry (SRP server): for a board whose name it refuses."""
        try:
            result = await asyncio.to_thread(s.border_router.restart_name_registry)
        except BorderRouterSetupError as exc:
            raise _border_router_error(exc)
        s.alerts.forget_border_router("srp-dup:")  # its name alerts go at once
        return result

    @app.post("/api/border-router/commission/stop")
    async def border_router_commission_stop():
        try:
            return s.border_router.stop_commissioning()
        except BorderRouterSetupError as exc:
            raise _border_router_error(exc)

    @app.post("/api/border-router/channel")
    async def border_router_channel(body: dict):
        try:
            return s.border_router.change_channel(int(body.get("channel", 0)), int(body.get("delay_s", 300)))
        except (BorderRouterSetupError, ValueError) as exc:
            raise _border_router_error(exc)

    @app.post("/api/border-router/{action}")
    async def border_router_action(action: str):
        jobs = {"restart": s.border_router.restart, "update": s.border_router.update, "rollback": s.border_router.rollback}
        if action not in jobs:
            raise HTTPException(404, "Unknown action")
        try:
            return jobs[action]()
        except BorderRouterSetupError as exc:
            raise _border_router_error(exc)

    @app.get("/api/devices.csv")
    async def devices_csv():
        name = f"hacoap-devices-{time.strftime('%Y%m%d')}.csv"
        return Response(backup.devices_csv(s.db), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/devices/import")
    async def import_devices(request: Request):
        try:
            result = backup.import_devices_csv((await request.body()).decode("utf-8", errors="replace"), s.db)
        except backup.BackupError as exc:
            raise _bad_request(exc)
        s.events.publish("devices")
        return result

    @app.get("/api/readings.csv")
    async def readings_csv(device_id: str = "", days: int = 365):
        since = time.time() - max(1, min(days, 3650)) * 86400
        rows = await asyncio.to_thread(s.db.all_readings, since, device_id or None)
        prefix = f"{device_id}-" if device_id else ""
        name = f"hacoap-readings-{prefix}{time.strftime('%Y%m%d')}.csv"
        return Response(backup.readings_csv(rows), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/report")
    async def problem_report():
        jobs = [job.as_dict() for job in s.updates.jobs.values()]
        data = await asyncio.to_thread(report.create_report, s, jobs)
        name = f"hacoap-manager-report-{time.strftime('%Y%m%d-%H%M')}.zip"
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ------------------------------------------------------------ alerts and app updates

    @app.get("/api/alerts")
    async def alerts():
        return s.alerts.state()

    @app.post("/api/alerts/dismiss")
    async def dismiss_alerts(body: dict):
        """Several at once ("Dismiss all": the ones shown, not one raised meanwhile)."""
        ids = body.get("ids")
        if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            raise HTTPException(400, "ids: a list of alert IDs")
        s.alerts.dismiss_many(ids)
        return s.alerts.state()

    @app.post("/api/alerts/{alert_id}/dismiss")
    async def dismiss_alert(alert_id: int):
        if not s.alerts.dismiss(alert_id):
            raise HTTPException(404, "No such open alert")
        return s.alerts.state()

    @app.post("/api/alerts/{alert_id}/snooze")
    async def snooze_alert(alert_id: int, body: dict = None):
        """Dismissed for 'hours' (24 by default): raised again then, if it still applies."""
        hours = (body or {}).get("hours", 24)
        if not isinstance(hours, (int, float)) or isinstance(hours, bool) or not 0 < hours <= 24 * 30:
            raise HTTPException(400, "hours: more than 0, at most 30 days")
        if not s.alerts.snooze(alert_id, hours * 3600):
            raise HTTPException(404, "It doesn't need attention any more")
        return {**s.alerts.state(), "text": None}

    @app.post("/api/alerts/{alert_id}/water")
    async def water_from_alert(alert_id: int):
        """Water now, under a phone's notification that a plant needs water: its usual run, while
        the alert is still open (not once it was watered some other way)."""
        alert = next((a for a in s.db.open_alerts() if a["id"] == alert_id), None)
        if alert is None or alert["kind"] != "dry" or not alert["device_id"]:
            raise HTTPException(409, "It doesn't need water any more")
        try:
            result = await s.inventory.pump(alert["device_id"], on=True)
        except InventoryError as exc:
            raise _bad_request(exc)
        s.db.add_activity(alert["device_id"], "pump", f"Pump started from a notification ({result['duration']} s)")
        name = naming.display_name(s.db.device(alert["device_id"])) or alert["device_id"]
        return {**result, "text": f"Watering {name} for {result['duration']} s"}

    @app.get("/api/app-update")
    async def app_update(force: bool = False):
        if not force and not s.settings.check_app_updates:
            return {"current": __version__, "checking": False}
        return await asyncio.to_thread(s.app_update.check, force)

    # ------------------------------------------------------------ Home Assistant history

    def _home_assistant():
        try:
            return homeassistant.HomeAssistant(s.settings.home_assistant_url, s.ha_token.get())
        except homeassistant.HomeAssistantError as exc:
            raise _bad_request(exc)

    @app.get("/api/home-assistant")
    async def home_assistant_state():
        return {"url": s.settings.home_assistant_url, "token_set": bool(s.ha_token.get())}

    @app.put("/api/home-assistant")
    async def home_assistant_set(body: dict):
        """{url, token}: a token of null keeps the saved one, "" removes it."""
        url = str(body.get("url", s.settings.home_assistant_url)).strip()
        if url and not url.startswith(("http://", "https://")):
            raise _bad_request("The address starts with http:// or https://")
        s.settings.update({"home_assistant_url": url})
        config.save_settings(s.data_dir, s.settings)
        if body.get("token") is not None:
            s.ha_token.set(str(body["token"]))
        return await home_assistant_state()

    @app.post("/api/home-assistant/check")
    async def home_assistant_check():
        ha = _home_assistant()
        try:
            about = await asyncio.to_thread(ha.check)
            boards = await asyncio.to_thread(ha.boards)
        except homeassistant.HomeAssistantError as exc:
            raise _bad_request(exc)
        known = {d["device_id"]: d for d in s.db.devices()}
        for board in boards:
            device = known.get(board["device_id"])
            board["name"] = naming.display_name(device) if device else ""
        return {**about, "boards": boards}

    @app.post("/api/home-assistant/import")
    async def home_assistant_import(body: dict = None):
        ha = _home_assistant()
        days = int((body or {}).get("days", 10))
        try:
            results = await asyncio.to_thread(homeassistant.import_history, s.db, ha, s.db.devices(), days)
        except homeassistant.HomeAssistantError as exc:
            raise _bad_request(exc)
        return {"results": results, "imported": sum(r["imported"] for r in results)}

    # ------------------------------------------------------------ the AI assistant (assistant.py)

    def _assistant_allowed(request):
        """This computer and signed-in devices: never a dashboard link (it would spend the key's credit)."""
        if request.state.access not in ("local", "remote"):
            raise HTTPException(403, "The assistant is for this computer and signed-in devices")

    @app.get("/api/assistant")
    async def assistant_state(request: Request):
        _assistant_allowed(request)
        return s.assistant.state()

    @app.put("/api/assistant")
    async def assistant_set(request: Request, body: dict):
        """{service, model, base_url, key, web_search}: a key of null keeps the saved one, "" removes it."""
        _assistant_allowed(request)
        service_id = str(body.get("service", s.settings.ai_service) or "")
        if service_id and service_id not in aiproviders.SERVICE:
            raise _bad_request("Unknown AI service")
        base_url = str(body.get("base_url", s.settings.ai_base_url) or "").strip()
        if base_url and not base_url.startswith(("http://", "https://")):
            raise _bad_request("The address starts with http:// or https://")
        changed = service_id != s.settings.ai_service
        model = str(body.get("model", "" if changed else s.settings.ai_model) or "").strip()[:120]
        web_search = bool(body.get("web_search", s.settings.ai_web_search))
        s.settings.update({"ai_service": service_id, "ai_model": model, "ai_base_url": base_url,
                           "ai_web_search": web_search})
        config.save_settings(s.data_dir, s.settings)
        if service_id and body.get("key") is not None:
            s.assistant.keys.set(service_id, str(body["key"]))
        return s.assistant.state()

    @app.post("/api/assistant/models")
    async def assistant_models(request: Request, body: dict = None):
        """The models a service offers (with a key typed, not saved yet, or the saved one): also a check
        that the key and the address work."""
        _assistant_allowed(request)
        body = body or {}
        try:
            return {"models": await s.assistant.models(body.get("service") or None, body.get("base_url") or None,
                                                      body.get("key") or None)}
        except aiproviders.AIError as exc:
            raise _bad_request(exc)

    @app.post("/api/assistant/chat")
    async def assistant_chat(request: Request, body: dict):
        """{chat_id, message, utc_offset_min}: the answer as server-sent events (assistant.ask), as it's
        written. The page closing stops it (no more tokens spent)."""
        _assistant_allowed(request)
        queue = asyncio.Queue()
        who = current_actor.get()  # (the answer runs on after this request's own context)

        async def emit(event):
            await queue.put(event)

        async def run():
            try:
                await s.assistant.ask(body.get("chat_id"), body.get("message"), emit, body.get("utc_offset_min"), who)
            except aiproviders.AIError as exc:
                await queue.put({"type": "error", "text": str(exc)})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 (said on the page; in the log in full)
                log.exception("assistant")
                await queue.put({"type": "error", "text": f"Something went wrong: {exc}"})
            finally:
                await queue.put(None)

        async def events():
            task = asyncio.create_task(run())
            try:
                while (event := await queue.get()) is not None:
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            finally:
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/assistant/actions/{proposal_id}")
    async def assistant_decide(request: Request, proposal_id: str, body: dict):
        """{do}: the user's Do it (true) or Cancel on a change the assistant proposed."""
        _assistant_allowed(request)
        try:
            return await s.assistant.decide(proposal_id, bool(body.get("do")), current_actor.get())
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None

    @app.delete("/api/assistant/chat/{chat_id}")
    async def assistant_forget(request: Request, chat_id: str):
        _assistant_allowed(request)
        s.assistant.forget(chat_id)
        return {"ok": True}

    # ------------------------------------------------------------ the data folder's size

    @app.get("/api/storage")
    async def storage():
        return await asyncio.to_thread(housekeeping.usage, s.data_dir, s.db)

    @app.post("/api/storage/prune")
    async def storage_prune():
        removed = await asyncio.to_thread(housekeeping.prune, s.db, s.settings)
        backup.prune_backups(s.data_dir, max(s.settings.keep_backups, 1))
        return {"removed": removed, **await asyncio.to_thread(housekeeping.usage, s.data_dir, s.db)}

    @app.post("/api/storage/compact")
    async def storage_compact():
        _busy()
        await asyncio.to_thread(s.db.compact)
        return await asyncio.to_thread(housekeeping.usage, s.data_dir, s.db)

    # ------------------------------------------------------------ running in the background

    @app.get("/api/autostart")
    async def autostart_state():
        return {"supported": autostart.supported() and bool(s.launch), "enabled": autostart.enabled(),
                "log": str(Path(s.data_dir) / "hacoap-manager.log")}

    @app.put("/api/autostart")
    async def autostart_set(body: dict):
        if not s.launch:
            raise _bad_request("Start the app normally (not from a test) to use this")
        try:
            if body.get("enabled"):
                autostart.enable(autostart.command(s.launch["workdir"], s.launch.get("data_dir"), s.launch.get("port")))
            else:
                autostart.disable()
        except OSError as exc:
            raise _bad_request(f"Couldn't change it: {exc}")
        return await autostart_state()

    @app.post("/api/quit")
    async def quit_app():
        if s.updates.running_job() is not None or s.builds.running() or s.setup.running():
            raise _bad_request("Wait for the update, build or setup step in progress to finish")
        if on_quit is None:
            raise _bad_request("This app can't be stopped from the page")
        asyncio.get_running_loop().call_later(0.5, on_quit)  # after answering
        return {"stopping": True}

    # ------------------------------------------------------------ other devices

    @app.get("/login")
    async def login_page(request: Request):
        if request.state.access != "sign-in":
            return Response(status_code=303, headers={"Location": "/"})
        page = (STATIC / "login.html").read_text(encoding="utf-8").replace('="/static/', f'="/v/{static_version()}/')
        return Response(page, media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.post("/api/login")
    async def login(request: Request, body: dict):
        if request.state.access != "sign-in":
            # Signed in already (its cookie came with this request, but not with the page's: one
            # from before it was Lax, on an app opened from the home screen): kept, as Lax now
            response = JSONResponse({"signed_in": True})
            if request.state.access == "remote":
                _session_cookie(response, request.cookies.get(remote.COOKIE))
            return response
        try:
            token = await asyncio.to_thread(s.remote.sign_in, request.client.host, str(body.get("password", "")),
                                            request.headers.get("user-agent", ""))
        except remote.RemoteError as exc:
            raise HTTPException(status_code=401, detail=str(exc))
        response = JSONResponse({"signed_in": True})
        _session_cookie(response, token)
        return response

    @app.post("/api/logout")
    async def logout(request: Request):
        s.remote.sign_out(token=request.cookies.get(remote.COOKIE))
        response = JSONResponse({"signed_out": True})
        response.delete_cookie(remote.COOKIE)
        return response

    @app.get("/api/remote-access")
    async def remote_access(request: Request):
        state = await asyncio.to_thread(s.remote.describe, port)
        secure = {"secure_addresses": [], "certificate": None}
        if listener is not None and listener.secure:
            secure["secure_addresses"] = [f"https://{a}:{listener.https_port}/"  # in the plain addresses' order
                                          for a in s.remote.addresses() if a in listener.secure]
        if s.certificates is not None and state["enabled"]:
            with contextlib.suppress(Exception):
                secure["certificate"] = await asyncio.to_thread(s.certificates.describe)
        # "here": "remote" for another device (only links and sign-outs, with the password)
        return {**state, **secure, "here": request.state.access}

    @app.get("/ca.crt")
    async def certificate_authority():
        """The app's certificate authority, for a phone to trust its HTTPS address (tls.py)."""
        if s.certificates is None or not s.remote.enabled:
            raise HTTPException(404, "Other devices aren't on")
        der = await asyncio.to_thread(s.certificates.authority_der)
        return Response(der, media_type="application/x-x509-ca-cert",
                        headers={"Content-Disposition": 'attachment; filename="ha-coap-fleet-manager.crt"'})

    # ------------------------------------------------------------ phone notifications

    def _push_service():
        if s.push is None:
            raise HTTPException(404, "No phone notifications in this app")
        return s.push

    def _full_app(request):
        if request.state.access not in ("local", "remote"):
            raise HTTPException(403, "Phone notifications are for this computer and signed-in devices")

    @app.get("/api/push")
    async def push_state(request: Request):
        _full_app(request)
        return _push_service().describe()

    @app.post("/api/push/subscriptions")
    async def push_subscribe(body: dict, request: Request):
        """This device's subscription (PushManager.subscribe()), and the kinds of alerts it gets."""
        _full_app(request)
        groups = body.get("groups")
        try:
            sub_id = await asyncio.to_thread(_push_service().subscribe, body.get("subscription"), groups,
                                             remote.browser_name(request.headers.get("user-agent", "")))
        except push.PushError as exc:
            raise _bad_request(exc)
        return {**_push_service().describe(), "id": sub_id}

    @app.put("/api/push/subscriptions/{sub_id}")
    async def push_choose(sub_id: str, body: dict, request: Request):
        _full_app(request)
        try:
            await asyncio.to_thread(_push_service().choose, sub_id, body.get("groups"))
        except KeyError:
            raise HTTPException(404, "No such device getting notifications") from None
        except push.PushError as exc:
            raise _bad_request(exc)
        return _push_service().describe()

    @app.delete("/api/push/subscriptions/{sub_id}")
    async def push_remove(sub_id: str, request: Request):
        _full_app(request)
        try:
            await asyncio.to_thread(_push_service().remove, sub_id)
        except KeyError:
            raise HTTPException(404, "No such device getting notifications") from None
        return _push_service().describe()

    @app.post("/api/push/subscriptions/{sub_id}/test")
    async def push_test(sub_id: str, request: Request):
        _full_app(request)
        service = _push_service()
        if sub_id not in {sub["id"] for sub in service.describe()["subscriptions"]}:
            raise HTTPException(404, "No such device getting notifications")
        ok = await service.send(sub_id, {"title": "ha-coap", "body": "Notifications work: alerts will show up here.",
                                         "url": "/#settings", "tag": "hacoap-test"})
        state = service.describe()
        if not ok:
            error = next((sub["last_error"] for sub in state["subscriptions"] if sub["id"] == sub_id), "")
            raise HTTPException(502, f"The push service didn't take it{f': {error}' if error else ' (the device was removed)'}")
        return state

    async def _confirm(request):
        """From another device (signed in), a change here needs the password typed again."""
        if request.state.access == "local":
            return
        password = request.headers.get(CONFIRM_HEADER, "")
        if not password:  # not a wrong password: nothing typed yet
            raise HTTPException(403, "Type the password again to confirm, from this device")
        try:
            await asyncio.to_thread(s.remote.check_password, request.client.host, password)
        except remote.RemoteError as exc:
            raise HTTPException(403, f"{exc} (type the password again to confirm)") from None

    @app.put("/api/remote-access")
    async def put_remote_access(body: dict, request: Request):
        password = body.get("password") or None
        try:
            await asyncio.to_thread(s.remote.configure, body.get("enabled"), body.get("networks"), password)
        except remote.RemoteError as exc:
            raise _bad_request(exc)
        if listener is not None:
            await listener.apply(s.remote.addresses())
        return await remote_access(request)

    @app.delete("/api/remote-access/sessions")
    async def sign_everyone_out(request: Request):
        await _confirm(request)
        s.remote.sign_out(everyone=True)
        return await remote_access(request)

    @app.delete("/api/remote-access/sessions/{session_id}")
    async def sign_one_out(session_id: str, request: Request):
        await _confirm(request)
        s.remote.sign_out(session_id=session_id)
        return await remote_access(request)

    @app.post("/api/remote-access/links")
    async def make_link(body: dict, request: Request):
        """A dashboard link: its addresses carry the key, shown this once."""
        await _confirm(request)
        try:
            key = await asyncio.to_thread(s.remote.create_link, body.get("name", ""), bool(body.get("view_only")),
                                          str(body.get("kind") or "dashboard"))
        except remote.RemoteError as exc:
            raise _bad_request(exc)
        if body.get("kind") == "ai":  # where an AI client reaches the app (mcpserver.py): here, and on the networks
            addresses = [f"http://{a}:{port}{mcpserver.PATH}" for a in ["127.0.0.1", *s.remote.addresses()]] if port else []
        else:
            addresses = [f"http://{a}:{port}/?key={key}#plants" for a in s.remote.addresses()] if port else []
        return {**(await remote_access(request)), "link": {"key": key, "addresses": addresses}}

    @app.delete("/api/remote-access/links/{link_id}")
    async def revoke_link(link_id: str, request: Request):
        await _confirm(request)
        try:
            await asyncio.to_thread(s.remote.revoke_link, link_id)
        except remote.RemoteError as exc:
            raise HTTPException(404, str(exc))
        return await remote_access(request)

    # ------------------------------------------------------------ live events

    @app.websocket("/api/events")
    async def events(websocket: WebSocket):
        origin = websocket.headers.get("origin", "")
        host = websocket.headers.get("host", "")
        key = websocket.query_params.get("key")
        access = _access(s, websocket.client, host, websocket.cookies, key)
        if access == "link" and (s.remote.link(key, websocket.client.host) or {}).get("kind") == "ai":
            access = None  # an AI client's key only opens /mcp
        if access not in ("local", "remote", "link") or (origin and origin.split("//", 1)[-1] != host):
            await websocket.close(code=1008)
            return
        token = websocket.cookies.get(remote.COOKIE)
        await websocket.accept()
        if access == "link":
            # Which page code a dashboard link runs (a page left open in Home Assistant, say)
            page, now = websocket.query_params.get("v") or "older than Dec 4", static_version()
            link = s.remote.link(key, websocket.client.host) or {}
            log.info("live events: link %r from %s, page %s%s", link.get("name", "?"), websocket.client.host, page,
                     "" if page == now else f" (the app's is {now}: it reloads)")
        with s.events.subscribe() as queue:
            try:
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=EVENTS_SESSION_CHECK_S)
                    except asyncio.TimeoutError:
                        event = None
                    # Another device signed out, a link revoked (or other devices turned off): no more events
                    if (access == "remote" and s.remote.session(token) is None) or \
                            (access == "link" and s.remote.link(key, websocket.client.host) is None):
                        await websocket.close(code=1008)
                        break
                    if event is not None and (access != "link" or event.get("type") in LINK_EVENTS):
                        await websocket.send_json(event)
            except (WebSocketDisconnect, RuntimeError):
                pass

    # ------------------------------------------------------------ the page

    app.router.routes.append(Route(mcpserver.PATH, endpoint=mcp_endpoint, methods=["GET", "POST", "DELETE"]))

    @app.get("/")
    async def index():
        # The page asks for its files at /v/<version>/..., a new address whenever any of them
        # changes: a browser that saved a file from an older version (before no-cache, it could
        # keep one for days) never runs it with a newer page.
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        page = page.replace('="/static/', f'="/v/{static_version()}/')
        return Response(page, media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.get("/sw.js")
    async def service_worker():
        """The service worker (static/sw.js), from the top so it serves the whole app: phone
        notifications, and a page that says so when the app can't be reached."""
        return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    app.mount("/v/{version}", StaticFiles(directory=STATIC), name="versioned")
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def static_version():
    """Changes whenever a file of the page does (its name, size or time)."""
    digest = hashlib.sha256()
    for path in sorted(STATIC.rglob("*")):
        if path.is_file():
            info = path.stat()
            digest.update(f"{path.relative_to(STATIC).as_posix()} {info.st_size} {info.st_mtime_ns}\n".encode())
    return digest.hexdigest()[:12]


async def _auto_refresh(services):
    """Refreshes every device's status, and reads the network (with a border router set), soon
    after the start and then now and then while the app runs."""
    await asyncio.sleep(5)
    while True:
        minutes = services.settings.auto_refresh_minutes
        if minutes > 0 and services.updates.running_job() is None:
            try:
                await services.inventory.refresh_all()
                services.alerts.scan()
            except Exception:  # noqa: BLE001 - try again next time
                log.exception("automatic refresh")
            if services.network.configured():
                try:
                    await services.network.refresh()
                    services.alerts.scan()  # a router that went away
                except NetworkError as exc:
                    log.info("automatic network reading: %s", exc)
                except Exception:  # noqa: BLE001
                    log.exception("automatic network reading")
        await asyncio.sleep(max(minutes, 1) * 60)


async def _auto_ping(services):
    """A silent ping to every board every 'ping_every_minutes' (0: off), for each one's round-trip
    history: a board getting slower shows before it drops off. Not during an update."""
    await asyncio.sleep(30)
    while True:
        minutes = services.settings.ping_every_minutes
        if minutes > 0 and services.updates.running_job() is None:
            try:
                await services.inventory.ping_all()
            except Exception:  # noqa: BLE001 - try again next time
                log.exception("timed ping")
        await asyncio.sleep(max(minutes, 1) * 60)


async def _auto_alerts(services):
    """Checks for alerts every minute (a device going quiet raises one without any event)."""
    while True:
        await asyncio.sleep(60)
        try:
            services.alerts.scan()
        except Exception:  # noqa: BLE001
            log.exception("alerts")


async def _watch_border_router(services, period_s=60):
    """Checks the border router every minute, for its alerts (alerts.check_border_router)."""
    while True:
        await asyncio.sleep(period_s)
        settings = services.settings
        try:
            problems = await asyncio.to_thread(services.border_router.health, settings.border_router_container.strip(),
                                               settings.border_router_url.strip())
            services.alerts.check_border_router(problems)
        except Exception:  # noqa: BLE001 - try again next time
            log.exception("border router check")


def _copy_backups(services, make=False):
    """Copies the newest automatic backup to the chosen folder, unless it's there already ('make':
    a backup first if there's none). Notes how it went, and an alert when it failed."""
    folder = services.settings.backup_copy_dir.strip()
    if not folder:
        services.backup_copy = None
        services.alerts.set_problem("backup-copy", None)
        return
    try:
        newest = backup.newest_auto_backup(services.data_dir)
        if newest is None and make:
            newest = backup.auto_backup(services.data_dir, services.db, services.settings,
                                        max(services.settings.keep_backups, 1), min_age_hours=0)
        if newest is None:
            return
        copied = backup.copy_backup(newest, folder, max(services.settings.keep_backups, 1))
        services.backup_copy = {"time": time.time(), "ok": True, "name": copied.name,
                                "message": f"{copied.name} is in {folder}"}
        services.alerts.set_problem("backup-copy", None)
    except backup.BackupError as exc:
        services.backup_copy = {"time": time.time(), "ok": False, "name": "", "message": str(exc)}
        services.alerts.set_problem("backup-copy", ("backup", f"The daily backup couldn't be copied to {folder}: {exc}"))


async def _auto_backup(services):
    """A backup a day in the data folder's backups/, while the app runs, and the old data deleted
    as the settings say."""
    while True:
        try:
            await asyncio.to_thread(backup.auto_backup, services.data_dir, services.db, services.settings,
                                    max(services.settings.keep_backups, 1))
        except Exception:  # noqa: BLE001 - try again later
            log.exception("automatic backup")
        try:
            await asyncio.to_thread(_copy_backups, services)
        except Exception:  # noqa: BLE001
            log.exception("copying the backup")
        try:
            await asyncio.to_thread(housekeeping.prune, services.db, services.settings)
        except Exception:  # noqa: BLE001
            log.exception("pruning old data")
        await asyncio.sleep(6 * 3600)
