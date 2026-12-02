"""Grafana under /grafana/: passed to Grafana on this computer, signed in as the app's user, for this
computer and signed-in devices only (grafana.py)."""

import httpx
import pytest

from hacoap_manager import remote
from hacoap_manager.app import create_app, create_services

CHANGE = {"X-HACoap": "1"}
HOME = {"network": "192.168.50.0/24", "address": "192.168.50.178", "interface": "eth0", "kind": "lan"}
PASSWORD = "correct horse battery"


@pytest.fixture
def services(tmp_path):
    services = create_services(tmp_path / "data", discover=None)
    services.remote = remote.RemoteAccess(tmp_path / "data", networks=lambda: [HOME])
    yield services
    services.console.close()
    services.db.close()


class FakeGrafana:
    """Grafana on 127.0.0.1:3000, served from /grafana/: records what it was asked."""

    def __init__(self, up=True):
        self.up = up
        self.requests = []

    def __call__(self, request):
        if not self.up:
            raise httpx.ConnectError("connection refused")
        self.requests.append(request)
        if request.url.path == "/grafana/api/health":
            return httpx.Response(200, json={"database": "ok"})
        if request.url.path == "/grafana/login":
            return httpx.Response(302, headers={"location": "http://localhost:3000/grafana/"})
        return httpx.Response(200, text=f"grafana {request.method} {request.url.path}",
                              headers={"content-type": "text/html; charset=UTF-8",
                                       "set-cookie": "grafana_session=abc; Path=/grafana; HttpOnly"})


def app_with(services, fake):
    app = create_app(services, background_tasks=False, port=8710)
    app.state.grafana._client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return app


def local_client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8710")


def device_client(app, address="192.168.50.30"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(address, 50000)),
                             base_url="http://192.168.50.178:8710")


async def test_grafana_is_passed_through_signed_in_as_the_apps_user(services):
    fake = FakeGrafana()
    app = app_with(services, fake)
    async with local_client(app) as local:
        response = await local.get("/grafana/d/hacoap-fleet/ha-coap-fleet?var-board=basil&orgId=1",
                                   headers={"X-WEBAUTH-USER": "someone-else", "Cookie": f"{remote.COOKIE}=secret; grafana_session=abc"})
        assert response.status_code == 200 and response.text == "grafana GET /grafana/d/hacoap-fleet/ha-coap-fleet"
        assert response.headers["content-type"].startswith("text/html") and "grafana_session=abc" in response.headers["set-cookie"]
        sent = fake.requests[-1]
        assert str(sent.url) == "http://127.0.0.1:3000/grafana/d/hacoap-fleet/ha-coap-fleet?var-board=basil&orgId=1"
        assert sent.headers["x-webauth-user"] == "admin"            # the app says who's asking, not the browser
        assert "secret" not in sent.headers.get("cookie", "") and "grafana_session=abc" in sent.headers["cookie"]
        assert "origin" not in sent.headers and sent.headers["host"] == "127.0.0.1:3000"
        # Its redirects to its own address become paths under the app's
        moved = await local.get("/grafana/login")
        assert moved.status_code == 302 and moved.headers["location"] == "/grafana/"
        # /grafana goes to /grafana/
        assert (await local.get("/grafana")).headers["location"] == "/grafana/"
        # The page knows it's there (its Charts links)
        assert (await local.get("/api/status")).json()["grafana"] is True


async def test_a_change_must_come_from_the_apps_own_page(services):
    fake = FakeGrafana()
    app = app_with(services, fake)
    async with local_client(app) as local:
        query = {"queries": [{"expr": "hacoap_boards"}]}
        # Another site's page in the same browser: no Origin of the app's
        assert (await local.post("/grafana/api/ds/query", json=query)).status_code == 403
        assert (await local.post("/grafana/api/ds/query", json=query,
                                 headers={"Origin": "http://evil.example"})).status_code == 403
        assert len([r for r in fake.requests if r.method == "POST"]) == 0
        # Grafana's own page, served by the app: passed on, without the app's header
        done = await local.post("/grafana/api/ds/query", json=query, headers={"Origin": "http://127.0.0.1:8710"})
        assert done.status_code == 200 and fake.requests[-1].method == "POST"
        assert fake.requests[-1].content == b'{"queries":[{"expr":"hacoap_boards"}]}'


async def test_only_this_computer_and_signed_in_devices(services):
    fake = FakeGrafana()
    app = app_with(services, fake)
    async with local_client(app) as local:
        assert (await local.put("/api/remote-access", json={"enabled": True, "networks": ["192.168.50.0/24"],
                                                            "password": PASSWORD}, headers=CHANGE)).status_code == 200
        key = (await local.post("/api/remote-access/links", json={"name": "Kitchen"}, headers=CHANGE)).json()["link"]["key"]
    async with device_client(app) as tablet:
        # Not signed in: the sign-in page, not Grafana
        response = await tablet.get("/grafana/")
        assert response.status_code == 303 and response.headers["location"] == "/login"
        # A dashboard link (the plants only): no Grafana
        assert (await tablet.get("/grafana/", headers={remote.KEY_HEADER: key})).status_code == 403
        assert (await tablet.get("/api/status", headers={remote.KEY_HEADER: key})).json()["grafana"] is False
        # Signed in: Grafana, as the app's user
        assert (await tablet.post("/api/login", json={"password": PASSWORD}, headers=CHANGE)).status_code == 200
        response = await tablet.get("/grafana/d/hacoap-fleet/ha-coap-fleet")
        assert response.status_code == 200 and fake.requests[-1].headers["x-webauth-user"] == "admin"
    assert not any(r.url.path == "/grafana/" and remote.KEY_HEADER.lower() in r.headers for r in fake.requests)


async def test_grafana_not_there(services):
    app = app_with(services, FakeGrafana(up=False))
    async with local_client(app) as local:
        response = await local.get("/grafana/")
        assert response.status_code == 502 and "install" in response.text
        assert (await local.get("/api/status")).json()["grafana"] is False
        assert (await local.put("/api/settings", json={"grafana_url": ""}, headers=CHANGE)).status_code == 200
        assert (await local.get("/grafana/")).status_code == 404
