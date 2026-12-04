"""The MCP server (mcpserver.py, /mcp): Claude Desktop and Claude Code reach the fleet with an AI client
key, through the same look-ups as the Ask page and a few safe actions."""

import json
import time

import httpx
import pytest

from hacoap_manager import mcpserver
from hacoap_manager.app import create_app, create_services
from hacoap_manager.inventory import InventoryError

INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def services(tmp_path):
    services = create_services(tmp_path / "data", discover=None)
    now = time.time()
    services.db.upsert_device("1a2b3c4d", name="ha-coap-1a2b3c4d", plant="basil", location="kitchen",
                              address="fd11::1", battery=80, soil_moisture=25, last_seen=now, reset_cause="watchdog", boots=4)
    services.db.upsert_device("5e6f7a8b", name="ha-coap-5e6f7a8b", plant="orchid", address="fd11::2", battery=60,
                              soil_moisture=55, last_seen=now - 7200)
    services.db.add_activity("1a2b3c4d", "restart", "Restarted: the watchdog: it stopped responding", when=now - 3600)
    services.alerts.scan()
    yield services
    services.console.close()
    services.db.close()


@pytest.fixture
async def app(services):
    app = create_app(services, background_tasks=False)
    yield app
    await next(r.endpoint for r in app.router.routes if getattr(r, "path", "") == mcpserver.PATH).close()


def http(app, key=None):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8710", headers=headers)


def mcp_client(app, key, mode):
    httpx2 = pytest.importorskip("httpx2")
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    transport = httpx2.ASGITransport(app=app)
    client = httpx2.AsyncClient(transport=transport, headers={"Authorization": f"Bearer {key}"}, timeout=30)
    return Client(streamable_http_client("http://127.0.0.1:8710/mcp", http_client=client), mode=mode)


@pytest.mark.parametrize("mode", ["auto", "legacy"])   # the stateless protocol (2026-07-28), and the handshake before it
async def test_an_mcp_client_sees_the_fleet(services, app, mode):
    pytest.importorskip("mcp")
    key = services.remote.create_link("Claude Code", kind="ai")
    async with mcp_client(app, key, mode) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert {"fleet_overview", "board_readings", "alerts", "water_plant", "snooze_alert"} <= set(tools)
        assert tools["alerts"].annotations.read_only_hint and not tools["water_plant"].annotations.read_only_hint
        assert not any(t.annotations.destructive_hint for t in tools.values())
        result = await client.call_tool("fleet_overview", {})
        overview = json.loads(result.content[0].text)
        basil = next(b for b in overview["boards"] if b["name"] == "basil")
        assert basil["page"] == "http://127.0.0.1:8710/#device/1a2b3c4d"   # an address the client can open
        missing = await client.call_tool("board_details", {"board": "cactus"})
        assert missing.is_error and "basil" in missing.content[0].text


async def test_the_actions_are_noted_with_the_client(services, app, monkeypatch):
    pytest.importorskip("mcp")
    key = services.remote.create_link("Claude Desktop", kind="ai")
    runs = []

    async def pump(device_id, on=None, seconds=None):
        runs.append((device_id, on, seconds))
        services.inventory._pump_started[device_id] = time.time()
        return {"running": True, "duration": 5}

    monkeypatch.setattr(services.inventory, "pump", pump)
    async with mcp_client(app, key, "auto") as client:
        result = await client.call_tool("water_plant", {"board": "basil"})
        assert not result.is_error and json.loads(result.content[0].text)["seconds"] == 5
        again = await client.call_tool("water_plant", {"board": "basil"})
        assert again.is_error and "min ago" in again.content[0].text
        open_alerts = json.loads((await client.call_tool("alerts", {})).content[0].text)["open"]
        assert open_alerts, "the fixture's basil is dry"
        alert = open_alerts[0]
        snoozed = await client.call_tool("snooze_alert", {"alert_id": alert["id"], "hours": 2})
        assert not snoozed.is_error
        gone = await client.call_tool("dismiss_alert", {"alert_id": alert["id"]})
        assert gone.is_error   # snoozed: not open any more
    assert runs == [("1a2b3c4d", True, None)]   # its usual run: the board's run time isn't changed
    pump_note = next(a for a in services.db.activity("1a2b3c4d") if a["kind"] == "pump")
    assert pump_note["actor"] == "the AI client “Claude Desktop”" and "AI client" in pump_note["message"]
    assert alert["id"] not in {a["id"] for a in services.db.open_alerts()}


async def test_a_board_that_doesnt_answer_says_so(services, monkeypatch):
    async def ping(device_id):
        raise InventoryError("No answer: timed out")

    monkeypatch.setattr(services.inventory, "ping", ping)
    text, is_error = await mcpserver.call(services, "beep_board", {"board": "orchid"})
    assert is_error and "orchid" in text and "timed out" in text
    text, is_error = await mcpserver.call(services, "beep_board", {})
    assert is_error and "Missing board" in text


async def test_only_an_ai_client_key_opens_it(services, app):
    dashboard = services.remote.create_link("kitchen tablet")
    ai = services.remote.create_link("Claude Code", kind="ai")
    for key in (None, "nope", dashboard):
        async with http(app, key) as client:
            response = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
            assert response.status_code == 403 and "AI client key" in response.json()["detail"], key
    pytest.importorskip("mcp")
    async with http(app, ai) as client:
        response = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)   # no X-HACoap header needed
        assert response.status_code == 200, response.text
        assert response.json()["result"]["serverInfo"]["name"] == "ha-coap-fleet"
    services.remote.revoke_link(next(k for k, v in services.remote._state["links"].items() if v["kind"] == "ai")[:8])
    async with http(app, ai) as client:
        assert (await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)).status_code == 403


def test_pages_become_addresses():
    text = json.dumps({"page": "#device/1a2b3c4d", "note": "see #plants", "where": "#alerts"})
    assert json.loads(mcpserver.with_addresses(text, "http://192.168.50.178:8710")) == \
        {"page": "http://192.168.50.178:8710/#device/1a2b3c4d", "note": "see #plants", "where": "http://192.168.50.178:8710/#alerts"}
    assert mcpserver.with_addresses(text, "") == text
