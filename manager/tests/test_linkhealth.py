"""How well each board's link really works (linkhealth.py): the app's reads it answered, with the
requests sent again, and its radio's resends over a day and a week, across its restarts."""

import time

import httpx
import pytest

from hacoap_manager import linkhealth
from hacoap_manager.app import create_app, create_services

from conftest import fast_settings

CHANGE = {"X-HACoap": "1"}


@pytest.fixture
def services(tmp_path):
    services = create_services(tmp_path / "data", discover=None)
    yield services
    services.console.close()
    services.db.close()


@pytest.fixture
async def client(services):
    app = create_app(services, background_tasks=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8710") as client:
        yield client
    services.inventory.close()


async def test_each_read_counts_its_answer_and_resends(client, services, start_sim):
    server = await start_sim(dynamic=False)
    fast_settings(services.settings, server)
    assert (await client.post("/api/devices", json={"address": "127.0.0.1"}, headers=CHANGE)).status_code == 200
    server.device.drop_coap_first = 1                            # one request doesn't get through: sent again
    assert not (await client.post("/api/devices/1a2b3c4d/refresh", headers=CHANGE)).json()["last_error"]
    first = services.db.read_totals(0)["1a2b3c4d"]
    assert (first["reads"], first["answered"]) == (2, 2) and first["requests"] >= 6 and first["resends"] == 1

    server.device.drop_coap_first = 1000                         # then nothing gets through
    device = (await client.post("/api/devices/1a2b3c4d/refresh", headers=CHANGE)).json()
    assert device["last_error"]
    totals = services.db.read_totals(0)["1a2b3c4d"]
    assert (totals["reads"], totals["answered"]) == (3, 2) and totals["resends"] > first["resends"]

    links = (await client.get("/api/network/board-links")).json()["1a2b3c4d"]
    assert links["reads"]["day"] == links["reads"]["week"] == totals
    services.db.purge_device("1a2b3c4d")
    assert services.db.read_totals(0) == {}


def radio_row(db, when, boots, tx, retry, tx_fail=0):
    db.add_radio_sample("1a2b3c4d", boots, {"tx": tx, "retry": retry, "tx_fail": tx_fail, "cca": 0, "attach": 0}, when=when)


def test_radio_resends_over_a_day_and_a_week(services):
    db, now, hour = services.db, time.time(), 3600
    radio_row(db, now - 30 * hour, 1, 1000, 50)
    radio_row(db, now - 20 * hour, 1, 2000, 100)
    radio_row(db, now - 10 * hour, 2, 500, 400)            # restarted: its counters start again
    radio_row(db, now - 5 * hour, 2, 300, 10)              # ...and again (same boot count: lower counters)
    radio_row(db, now - 1 * hour, 2, 1300, 210, tx_fail=3)
    sums = linkhealth.radio(db, now)["1a2b3c4d"]
    # The day: from the reading before it (30 h ago): 1000 + 500 + 300 + 1000 frames
    assert sums["day"] == {"tx": 2800, "retry": 50 + 400 + 10 + 200, "tx_fail": 3, "cca": 0, "attach": 0, "hours": 29.0}
    assert sums["week"]["tx"] == 2800                     # from its first reading: none before the week


def two_boards(services):
    services.db.upsert_device("1a2b3c4d", name="ha-coap-1a2b3c4d", plant="basil")
    services.db.upsert_device("5e6f7a8b", name="ha-coap-5e6f7a8b", plant="orchid")


def a_link_that_got_better(db, when, hour=3600):
    """basil's link for two days before 'when' and two days after: weak, then good. orchid's: the same."""
    tx = {"1a2b3c4d": 0, "5e6f7a8b": 0}
    retry = dict(tx)
    for k in range(-48, 48):
        t = when + k * hour + 60
        after = k >= 0
        for device_id in tx:
            better = after and device_id == "1a2b3c4d"
            db.add_link_sample(device_id, "0x5000", link_margin=24 if better else 12, when=t)
            db.add_read_result(device_id, answered=better or k % 5 != 0 or device_id == "5e6f7a8b", requests=4,
                               resends=0 if better else 1, when=t)
            tx[device_id] += 1200
            retry[device_id] += 60 if better or device_id == "5e6f7a8b" else 600
            db.add_radio_sample(device_id, 3, {"tx": tx[device_id], "retry": retry[device_id], "tx_fail": 0, "cca": 0,
                                               "attach": 0}, when=t)
    db.add_network_event("1a2b3c4d", "basil: parent changed 0x5000 → 0x6800", when=when - 5 * hour)
    db.add_network_event("1a2b3c4d", "basil: parent changed 0x6800 → 0x5000", when=when - 3 * hour)


def test_before_and_after_a_change(services):
    two_boards(services)
    db, now = services.db, time.time()
    moved = now - 48 * 3600
    a_link_that_got_better(db, moved)
    marker = db.add_marker(moved, "moved it to the shelf", "1a2b3c4d", actor="this computer")
    compared = linkhealth.compare(db, marker, now)
    assert (compared["status"], compared["side_h"], compared["text"]) == ("compared", 48.0, "moved it to the shelf")
    metrics = {m["key"]: m for m in compared["boards"][0]["metrics"]}
    assert (metrics["margin_db"]["before"], metrics["margin_db"]["after"], metrics["margin_db"]["verdict"]) == (12, 24, "better")
    assert metrics["reads_answered_pct"]["verdict"] == "better" and metrics["reads_answered_pct"]["after"] == 100.0
    assert metrics["requests_resent_pct"]["verdict"] == "better"
    assert (metrics["radio_resent_pct"]["before"], metrics["radio_resent_pct"]["after"]) == (50.0, 5.0)
    assert metrics["parent_changes_per_day"]["verdict"] == "better"    # 1 a day before, none after
    assert "ping_ms" not in metrics                                    # no pings either side: not shown
    assert compared["better"] == 5 and compared["worse"] == 0

    # The whole network: every board, the orchid the same
    network = linkhealth.compare(db, db.add_marker(moved, "new router in the hall"), now)
    assert [b["name"] for b in network["boards"]] == ["basil", "orchid"]
    orchid = {m["key"]: m["verdict"] for m in network["boards"][1]["metrics"]}
    assert set(orchid.values()) == {"same"}

    # Just marked: too early to say
    fresh = linkhealth.compare(db, db.add_marker(now - 3600, "new antenna", "5e6f7a8b"), now)
    assert fresh["status"] == "too_early" and fresh["ready_at"] == now - 3600 + linkhealth.MIN_AFTER_S


async def test_marking_a_change(client, services):
    two_boards(services)
    now = time.time()
    for body, status in [({"text": ""}, 400), ({"text": "x" * 201}, 400), ({"text": "moved", "time": now + 3600}, 400),
                         ({"text": "moved", "time": now - 100 * 86400}, 400), ({"text": "moved", "time": "soon"}, 400),
                         ({"text": "moved", "device_id": "nope"}, 404)]:
        assert (await client.post("/api/network/markers", json=body, headers=CHANGE)).status_code == status, body
    made = (await client.post("/api/network/markers", json={"text": "moved it to the shelf", "device_id": "1a2b3c4d",
                                                            "time": now - 600}, headers=CHANGE)).json()
    assert made["status"] == "too_early" and made["device_id"] == "1a2b3c4d"
    assert services.db.recent_activity("1a2b3c4d", "network", 1)[0]["message"] == "Marked a change: moved it to the shelf"
    await client.post("/api/network/markers", json={"text": "new router"}, headers=CHANGE)
    assert [m["text"] for m in (await client.get("/api/network/markers")).json()] == ["new router", "moved it to the shelf"]
    orchid = (await client.get("/api/network/markers?device_id=5e6f7a8b")).json()
    assert [m["text"] for m in orchid] == ["new router"]               # its own and the whole network's
    # Ask and Claude see it with the board
    from hacoap_manager import assistant
    details, error = assistant.run_tool(services, assistant.Clock(0), "board_details", {"board": "basil"})
    assert not error and "moved it to the shelf" in details and "new router" in details
    assert (await client.delete(f"/api/network/markers/{made['id']}", headers=CHANGE)).status_code == 200
    assert (await client.delete(f"/api/network/markers/{made['id']}", headers=CHANGE)).status_code == 404
    services.db.add_marker(now, "gone with it", "1a2b3c4d")
    services.db.purge_device("1a2b3c4d")
    assert [m["text"] for m in services.db.markers()] == ["new router"]


def test_a_board_without_reads_or_counters(services):
    radio_row(services.db, time.time() - 60, 1, 10, 0)
    assert linkhealth.board_links(services.db, time.time()) == {"1a2b3c4d": {"radio": {"day": None, "week": None}}}
