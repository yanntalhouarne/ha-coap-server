"""GET /metrics: the fleet's numbers for Prometheus."""

import json
import re
import time

import httpx
import pytest

from hacoap_manager import remote
from hacoap_manager.app import create_app, create_services
from hacoap_manager.metrics import METRICS, render

CHANGE = {"X-HACoap": "1"}
LINE = re.compile(r'^([a-z_]+)(\{(.*)\})? (-?[0-9.e+]+)$')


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


def parse(text):
    """{(metric, frozenset(labels)): value}, checking every line is Prometheus's text format."""
    samples, declared = {}, set()
    for line in text.splitlines():
        if line.startswith("# HELP ") or line.startswith("# TYPE "):
            declared.add(line.split()[2])
            continue
        match = LINE.match(line)
        assert match, f"not a sample line: {line!r}"
        metric, _, labels, value = match.groups()
        assert metric in declared, f"{metric} without HELP/TYPE"
        pairs = frozenset(re.findall(r'([a-z_]+)="((?:[^"\\]|\\.)*)"', labels or ""))
        samples[(metric, pairs)] = float(value)
    return samples


def board(samples, metric, device):
    return next((v for (m, labels), v in samples.items() if m == metric and ("device", device) in labels), None)


async def test_metrics_for_prometheus(client, services):
    now = time.time()
    db = services.db
    db.upsert_device("1a2b3c4d", name="ha-coap-1a2b3c4d", plant='basil "the big one"', location="kitchen",
                     address="fd11::1", last_seen=now, soil_moisture=42, soil_mv=1696, battery=85, battery_mv=3912,
                     air_humidity=51.5, temperature=21.25, power="battery", parent_rssi=-62, link_quality=3,
                     link_quality_out=2, parent_changes=4, boots=12, uptime_s=3600, image_version="1.0.310",
                     fw_version="22cf1ef", radio=json.dumps({"tx": 5210, "retry": 96, "tx_fail": 4, "cca": 0, "attach": 1}))
    db.upsert_device("5e6f7a8b", name="ha-coap-5e6f7a8b", address="fd11::2", last_seen=now - 86400)  # offline, little known
    db.add_link_sample("1a2b3c4d", "0x4000", link_margin=33, average_rssi=-67, link_quality=3, when=now - 60)
    # A border router read through its command line: the RSSI only, the margin over the noise floor then
    db.add_link_sample("5e6f7a8b", "0x4000", link_margin=None, average_rssi=-71, link_quality=3, when=now - 60)
    db.add_round_trip("1a2b3c4d", 1450, when=now - 120)
    db.add_alert("dry:1a2b3c4d", "dry", "1a2b3c4d", "basil needs water")

    response = await client.get("/metrics")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/plain; version=0.0.4")
    samples = parse(response.text)

    assert board(samples, "hacoap_board_online", "1a2b3c4d") == 1 and board(samples, "hacoap_board_online", "5e6f7a8b") == 0
    assert board(samples, "hacoap_board_soil_moisture_percent", "1a2b3c4d") == 42
    assert board(samples, "hacoap_board_battery_volts", "1a2b3c4d") == 3.912
    assert board(samples, "hacoap_board_temperature_celsius", "1a2b3c4d") == 21.25
    assert board(samples, "hacoap_board_on_usb", "1a2b3c4d") == 0
    assert board(samples, "hacoap_board_link_margin_db", "1a2b3c4d") == 33
    assert board(samples, "hacoap_board_link_margin_db", "5e6f7a8b") == 29
    assert board(samples, "hacoap_board_round_trip_seconds", "1a2b3c4d") == 1.45
    assert board(samples, "hacoap_board_radio_retries_total", "1a2b3c4d") == 96
    assert board(samples, "hacoap_board_radio_failed_total", "1a2b3c4d") == 4
    assert board(samples, "hacoap_board_parent_changes_total", "1a2b3c4d") == 4
    # What a board didn't give is left out, not sent as 0
    assert board(samples, "hacoap_board_battery_percent", "5e6f7a8b") is None
    assert board(samples, "hacoap_board_radio_tx_frames_total", "5e6f7a8b") is None
    # Labels: the name the app uses, quotes escaped; the info series has the firmware
    info = next(labels for (m, labels) in samples if m == "hacoap_board_info" and ("device", "1a2b3c4d") in labels)
    assert ("name", 'basil \\"the big one\\"') in info and ("firmware", "1.0.310") in info and ("location", "kitchen") in info
    assert samples[("hacoap_boards", frozenset({("state", "online")}))] == 1
    assert samples[("hacoap_alerts_open", frozenset({("kind", "dry")}))] == 1
    assert any(m == "hacoap_manager_info" for m, _ in samples)


async def test_metrics_need_signing_in_from_another_device(services):
    # Read on this computer (Prometheus beside it); from another device only once signed in
    networks = [{"network": "192.168.50.0/24", "address": "192.168.50.178", "interface": "eth0", "kind": "lan"}]
    services.remote = remote.RemoteAccess(services.data_dir, networks=lambda: networks)
    app = create_app(services, background_tasks=False, port=8710)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8710") as local:
        response = await local.put("/api/remote-access", json={"enabled": True, "networks": ["192.168.50.0/24"],
                                                                "password": "correct horse battery"}, headers=CHANGE)
        assert response.status_code == 200, response.text
        assert (await local.get("/metrics")).status_code == 200
    other = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("192.168.50.30", 50000)),
                              base_url="http://192.168.50.178:8710")
    async with other:
        response = await other.get("/metrics")
    assert response.status_code == 303 and response.headers["location"] == "/login"


def test_every_metric_is_declared_once():
    text = render([(name, {}, 1) for name in METRICS])
    assert len(re.findall(r"^# TYPE ", text, re.M)) == len(METRICS)
    assert all(name.startswith("hacoap_") for name in METRICS)
    assert all(kind == "counter" for name, (kind, _) in METRICS.items() if name.endswith("_total"))
