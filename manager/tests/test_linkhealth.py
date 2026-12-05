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


def test_a_board_without_reads_or_counters(services):
    radio_row(services.db, time.time() - 60, 1, 10, 0)
    assert linkhealth.board_links(services.db, time.time()) == {"1a2b3c4d": {"radio": {"day": None, "week": None}}}
