"""What the boards report about themselves and keep: restarts and crashes ('diag'), their link
to their parent, and their settings (the firmware's 'hacoap' mcumgr group). Also: removing
the simulated boards."""

import asyncio
import json
import time

import httpx
import pytest

from hacoap_manager import coap, discovery, feed, fleet, simdevice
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


async def add_board(client, services, server):
    fast_settings(services.settings, server)
    response = await client.post("/api/devices", json={"address": "127.0.0.1"}, headers=CHANGE)
    assert response.status_code == 200, response.text
    return response.json()


async def refresh(client):
    return (await client.post("/api/devices/1a2b3c4d/refresh", headers=CHANGE)).json()


# ---------------------------------------------------------------- 'diag'

def test_parse_diag():
    diag = coap.parse_diag(b"boots=12,up=3600,reset=crash,fault=3@0001a2b4,role=child,rloc=5c01,parent=5c00,"
                           b"rssi=-62,last_rssi=-60,lq=3,soil_mv=1696")
    assert (diag.boots, diag.uptime_s, diag.reset, diag.fault) == (12, 3600, "crash", "3@0001a2b4")
    assert (diag.rloc16, diag.parent, diag.rssi, diag.link_quality, diag.soil_mv) == ("0x5c01", "0x5c00", -62, 3, 1696)
    detached = coap.parse_diag(b"boots=1,up=5,reset=power,role=detached,soil_mv=-1")
    assert (detached.rloc16, detached.rssi, detached.soil_mv, detached.fault) == ("", None, None, "")
    with pytest.raises(coap.CoapError):
        coap.parse_diag(b"garbage")
    # Newer firmware: the watchdog's record, and the radio's counters since boot
    newer = coap.parse_diag(b"boots=3,up=60,reset=watchdog,wdt=sample/idle,role=child,soil_mv=900,"
                            b"tx=5210,retry=96,tx_fail=4,cca=3,attach=1")
    assert newer.watchdog == "sample/idle" and newer.fault == ""
    assert newer.radio == {"tx": 5210, "retry": 96, "tx_fail": 4, "cca": 3, "attach": 1}
    assert (detached.watchdog, detached.radio) == ("", None)                      # firmware before them
    assert coap.parse_diag(b"boots=3,up=6,reset=watchdog,wdt=a,b,role=child").watchdog == ""   # not a record


def test_what_the_watchdog_caught_in_words():
    from hacoap_manager.inventory import reset_text
    assert reset_text("watchdog", "sample/idle") == ("the watchdog: it stopped responding (stuck taking a sample: it "
                                                     "waited for something that never came)")
    assert reset_text("watchdog", "push/openthread").endswith("(stuck telling Home Assistant and the app about a "
                                                             "change, while openthread kept the processor)")
    assert reset_text("watchdog", "-/openthread").endswith("(openthread kept the processor, so nothing else ran)")
    assert reset_text("watchdog", "power/sysworkq").endswith("(stuck checking its power)")
    assert reset_text("watchdog", "-/idle") == reset_text("watchdog") == "the watchdog: it stopped responding"


async def test_a_refresh_reads_diag_and_records_restarts(client, services, start_sim):
    server = await start_sim(dynamic=False)
    device = await add_board(client, services, server)
    assert (device["boots"], device["reset_cause"], device["rloc16"], device["parent_rssi"]) == (1, "power", "0x5001", -62)
    assert device["soil_mv"] > 0 and device["uptime_s"] >= 0
    assert services.db.recent_activity("1a2b3c4d", "restart", 10) == []  # the first answer is no restart

    # An update's reset: recorded, no alert
    server.device.reset()
    time.sleep(0.35)
    device = await refresh(client)
    assert (device["boots"], device["reset_cause"]) == (2, "soft")
    restarts = services.db.recent_activity("1a2b3c4d", "restart", 10)
    assert len(restarts) == 1 and "software reset" in restarts[0]["message"]
    assert not [a for a in services.db.open_alerts() if a["kind"] == "restart"]

    # A crash, then a watchdog reset, between two refreshes: one entry, an alert, with what it caught
    server.device.crash()
    server.device.reset("watchdog", "sample/idle")
    time.sleep(0.35)
    device = await refresh(client)
    assert (device["reset_cause"], device["fault"]) == ("watchdog", "sample/idle")
    newest = services.db.recent_activity("1a2b3c4d", "restart", 10)[0]["message"]
    assert "watchdog" in newest and "2 restarts since the last check" in newest and "stuck taking a sample" in newest
    alerts = [a for a in services.db.open_alerts() if a["kind"] == "restart"]
    assert len(alerts) == 1 and "stuck taking a sample" in alerts[0]["message"]
    assert json.loads(device["radio"])["tx"] >= 50       # its radio's counters, kept
    kept = services.db.radio_samples(0)                  # ...at each read, for its rates over a day and a week
    assert len(kept) == 3 and [k["boots"] for k in kept] == [1, 2, device["boots"]]
    links = (await client.get("/api/network/board-links")).json()["1a2b3c4d"]
    assert links["radio"]["day"]["tx"] > 0               # summed across its restarts
    assert links["reads"]["day"]["answered"] == links["reads"]["day"]["reads"] == 3   # each read, counted
    services.alerts.scan()  # an event: it stays until dismissed
    assert [a for a in services.db.open_alerts() if a["kind"] == "restart"]

    # On the device's page, the dashboard and the activity feed
    details = (await client.get("/api/devices/1a2b3c4d/details")).json()
    assert len(details["restarts"]) == 2
    board = fleet.restarts(services.db, {"1a2b3c4d": "basil"})[0]
    assert (board["name"], board["count"], board["bad"]) == ("basil", 2, 1)
    kinds = [e["kind"] for e in feed.build(services.db, services.inventory, services.photos)]
    assert "restart" in kinds


# ---------------------------------------------------------------- USB power and charging

def test_parse_diag_power():
    assert coap.parse_diag(b"boots=1,up=5,reset=power,role=child,soil_mv=900,power=charging").power == "charging"
    assert coap.parse_diag(b"boots=1,up=5,reset=power,role=child,soil_mv=900").power == ""  # firmware before it
    # All its pump's runs since boot (ms), whatever started them
    assert coap.parse_diag(b"boots=1,up=5,reset=power,role=child,button_s=6,pump_ms=14020").pump_ms == 14020
    assert coap.parse_diag(b"boots=1,up=5,reset=power,role=child,button_s=6").pump_ms is None  # firmware before it


async def test_plugging_in_and_unplugging(client, services, start_sim):
    server = await start_sim(dynamic=False)
    device = await add_board(client, services, server)
    assert device["power"] == "battery"
    assert services.db.recent_activity("1a2b3c4d", "power", 10) == []  # the first answer is no change

    server.device.plug()
    device = await refresh(client)
    assert device["power"] == "charging"
    assert services.db.recent_activity("1a2b3c4d", "power", 10)[0]["message"] == "Plugged in: charging"
    assert services.db.readings("1a2b3c4d")[-1]["power"] == "charging"  # left out of the drain

    server.device.plug(False)
    device = await refresh(client)
    assert device["power"] == "battery"
    assert services.db.recent_activity("1a2b3c4d", "power", 10)[0]["message"] == "Unplugged: on its battery"
    timeline = (await client.get("/api/devices/1a2b3c4d/timeline")).json()
    assert len([e for e in timeline if e["kind"] == "power"]) == 2


def test_a_charger_charges_until_full():
    device = simdevice.SimulatedDevice(dynamic=True, battery_start=90, charge_per_hour=3600 * 50)  # fast
    device.plug()
    assert device.power == "charging"
    time.sleep(0.25)
    assert device.readings()[1] == 100 and device.power == "charged"
    device.plug(False)
    assert device.power == "battery" and device.readings()[1] == 100  # drains from there


def test_drain_and_forecast_leave_usb_power_out():
    now, hour = time.time(), 3600
    # 24 h on the battery at 1 %/h, 6 h on a charger, then 24 h on the battery again
    readings = [{"time": now - (54 - h) * hour, "battery": 80 - h, "power": "battery"} for h in range(24)]
    readings += [{"time": now - (30 - h) * hour, "battery": 56 + 7 * h, "power": "charging"} for h in range(6)]
    readings += [{"time": now - (24 - h) * hour, "battery": 98 - h, "power": "battery"} for h in range(24)]
    assert fleet.drain_rate(readings)["per_day"] == pytest.approx(24, abs=0.5)  # both runs, not the charge
    forecast = fleet.battery_forecast(readings)
    assert forecast["per_day"] == pytest.approx(-24, abs=0.5)                  # since it was unplugged
    assert fleet.battery_forecast(readings + [{"time": now, "battery": 87, "power": "charging"}]) is None


def test_no_forecast_from_a_few_hours():
    # Off the charger at 99 % (ha-coap-1), then 7 hours on its battery: one 1 % step in them says
    # 4.6 %/day, 20 days. Not enough to tell: no forecast until a day of readings.
    now, hour = time.time(), 3600
    off = now - 10 * hour
    readings = [{"time": off - q * 900, "battery": 99, "power": "charging"} for q in range(4, 0, -1)]
    readings += [{"time": off + q * 900, "battery": 98 - (q // 4 if q < 13 else 3) - (1 if q > 32 else 0), "power": "battery"}
                 for q in range(40)]
    assert fleet.battery_forecast(readings) is None
    assert fleet.drain_rate(readings) is not None   # the health view still shows what it has


def test_no_forecast_from_a_single_step():
    # A day and a bit after a charge (ha-coap-2 and 5, 2026-12-02): 93 % for a day, then 92 %. The
    # one step reads as 1.1 %/day, 3 months: no forecast (the lens shows its %) until it's dropped 2 %.
    now, hour = time.time(), 3600
    start = now - 31 * hour
    readings = [{"time": start + q * 900, "battery": 93 if q < 4 * 24 else 92, "power": "battery"} for q in range(4 * 31)]
    assert fleet.drain_rate(readings)["drop"] == 1
    assert fleet.battery_forecast(readings) is None
    later = readings + [{"time": now + q * 900, "battery": 91, "power": "battery"} for q in range(1, 40)]
    assert fleet.battery_forecast(later) is not None


def test_the_drop_after_a_charge_is_not_the_drain():
    # Off the charger at 94 %: 94 to 89 % in two hours as the battery settles (a reading every 15
    # minutes), then 0.5 % a day for 6 days. Months left, not a month.
    now, hour = time.time(), 3600
    off = now - 6 * 24 * hour
    readings = [{"time": off - 900, "battery": 93, "power": "charging"}]
    readings += [{"time": off + q * 900, "battery": 94 - q * 5 / 8, "power": "battery"} for q in range(9)]
    readings += [{"time": off + 2 * hour + q * 900, "battery": 89 - 0.5 * q * 900 / (24 * hour), "power": "battery"}
                 for q in range(4 * 24 * 6 - 8)]
    forecast = fleet.battery_forecast(readings)
    assert forecast["per_day"] == pytest.approx(-0.5, abs=0.05)
    assert forecast["days_left"] > 150
    assert fleet.drain_rate(readings)["per_day"] == pytest.approx(0.5, abs=0.05)


def test_a_short_time_on_usb_does_not_start_the_trend_over():
    # 6 days at 0.5 %/day, 2 hours on USB (flashed over a cable), then 9 hours flipping between
    # 86 and 85 %: those hours alone gave -3.35 %/day (a month left). Months, from the whole of it.
    now, hour = time.time(), 3600
    start = now - 6 * 24 * hour - 11 * hour
    readings = [{"time": start + q * 900, "battery": round(89 - 0.5 * q * 900 / (24 * hour)), "power": "battery"}
                for q in range(4 * 24 * 6)]
    usb_at = start + 6 * 24 * hour
    readings += [{"time": usb_at + q * 900, "battery": 86, "power": "usb"} for q in range(8)]
    readings += [{"time": usb_at + 2 * hour + q * 900, "battery": 86 if q < 18 else 85, "power": "battery"} for q in range(36)]
    forecast = fleet.battery_forecast(readings)
    assert forecast["per_day"] == pytest.approx(-0.5, abs=0.25)   # the 9 hours count a little, by their length
    assert forecast["days_left"] > 100


async def test_a_firmware_change_reads_its_image(client, services, start_sim):
    """Its image (and so its key) is read by itself when its firmware changed (flashed over SWD,
    updated elsewhere), not only on Read all firmware; not during an update to it."""
    server = await start_sim(dynamic=False)
    await add_board(client, services, server)

    async def image_read():
        for _ in range(100):
            if services.db.device("1a2b3c4d")["image_hash"] != "b" * 64:
                return True
            await asyncio.sleep(0.05)
        return False

    while services.inventory._slot_tasks:  # its first read (no image known yet) done first
        await asyncio.sleep(0.05)
    running = services.db.device("1a2b3c4d")["image_hash"]
    assert running
    services.db.upsert_device("1a2b3c4d", fw_version="0ld0000", image_hash="b" * 64)  # as before a flash
    services.inventory.updating = lambda device_id: True   # an update talking to it: not now
    await refresh(client)
    assert not await image_read()
    services.inventory.updating = lambda device_id: False
    services.db.upsert_device("1a2b3c4d", fw_version="0ld0000")  # (the refresh above noted its commit)
    await refresh(client)
    assert await image_read() and services.db.device("1a2b3c4d")["image_hash"] == running
    services.db.upsert_device("1a2b3c4d", image_hash="b" * 64)  # the same firmware, no restart: left alone
    await refresh(client)
    assert not await image_read()


async def test_a_board_flashed_over_swd_elsewhere(client, services):
    """flash-swd.ps1 tells the app what it wrote: the image, its commit; the key badge from it, and
    the flash in the timeline, before the app can read the board."""
    services.db.upsert_device("1a2b3c4d", address="fd11::1", fw_version="5f7d754", image_hash="b" * 64)
    services.db.add_image("a" * 64, "1.0.0", "app_update.bin", 1000, "your key, from the PC", "")
    services.inventory.boot_key = lambda image_hash: {"a" * 64: "yours", "b" * 64: "development"}.get(image_hash)
    services.alerts.update_failed("job1", "1a2b3c4d", "basil", "no answer")    # why it was flashed, say
    answer = await client.post("/api/devices/1a2b3c4d/flashed", json={"image_hash": "A" * 64, "git_commit": "33653f1", "by": "PC"},
                               headers={"X-HACoap": "1"})
    assert answer.status_code == 200
    device = answer.json()
    assert (device["image_hash"], device["image_version"], device["fw_version"], device["boot_key"]) == ("a" * 64, "1.0.0", "33653f1", "yours")
    [entry] = services.db.recent_activity("1a2b3c4d", "update", 5)
    assert entry["message"] == "Flashed over SWD from PC: v1.0.0 · aaaaaaaa (33653f1), its bootloader with your key"
    assert services.db.open_alerts() == []                                 # its failed update is behind it
    bad = await client.post("/api/devices/1a2b3c4d/flashed", json={"image_hash": "xyz"}, headers={"X-HACoap": "1"})
    assert bad.status_code == 400
    assert (await client.post("/api/devices/ffffffff/flashed", json={"image_hash": "a" * 64}, headers={"X-HACoap": "1"})).status_code == 404


def test_parse_diag_battery_voltage_and_failed_sensors():
    diag = coap.parse_diag(b"boots=1,up=5,reset=power,role=child,soil_mv=-1,power=battery,vbat=3712,failed=6")
    assert (diag.battery_mv, diag.failed) == (3712, coap.SENSOR_FUEL_GAUGE | coap.SENSOR_SOIL)
    assert coap.parse_diag(b"boots=1,up=5,reset=power,role=child,vbat=-1,failed=0").battery_mv is None  # not read
    assert coap.parse_diag(b"boots=1,up=5,reset=power,role=child,vbat=4,failed=0").battery_mv is None  # not a cell (5f7d754)
    older = coap.parse_diag(b"boots=1,up=5,reset=power,role=child,soil_mv=900")
    assert (older.battery_mv, older.failed) == (None, None)
    assert (older.parent_changes, older.parent_why, older.forgot) == (None, "", "")
    newer = coap.parse_diag(b"boots=12,up=5,reset=pin,role=child,vbat=4090,failed=0,parents=2,parent_why=better,forgot=button@11")
    assert (newer.parent_changes, newer.parent_why, newer.forgot) == (2, "better", "button@11")
    assert coap.parse_diag(b"boots=1,up=5,reset=pin,role=child,forgot=nonsense").forgot == ""


def test_why_it_forgot_and_changed_parents(services):
    """Its timeline says why it forgot its network (once), and each parent change with why."""
    def diag(boots, parents, why="", forgot=""):
        text = f"boots={boots},up=100,reset=pin,role=child,parents={parents}" + (f",parent_why={why}" if why else "") + \
            (f",forgot={forgot}" if forgot else "")
        return coap.parse_diag(text.encode())

    services.db.upsert_device("1a2b3c4d", address="fd11::1", boots=12, uptime_s=50)
    device = services.db.device("1a2b3c4d")
    services.db.upsert_device("1a2b3c4d", **services.inventory._diagnostics(device, diag(12, 0, forgot="button@11")))
    services.db.upsert_device("1a2b3c4d", **services.inventory._diagnostics(services.db.device("1a2b3c4d"), diag(12, 0, forgot="button@11")))
    services.db.upsert_device("1a2b3c4d", **services.inventory._diagnostics(services.db.device("1a2b3c4d"), diag(12, 1, "better", "button@11")))
    services.db.upsert_device("1a2b3c4d", uptime_s=50)
    services.db.upsert_device("1a2b3c4d", **services.inventory._diagnostics(services.db.device("1a2b3c4d"), diag(12, 3, "lost", "button@11")))
    messages = [a["message"] for a in services.db.recent_activity("1a2b3c4d", "network", 10)]
    assert "It had forgotten its Thread network (boot 11): S1 held for 10 s as it started" in messages
    assert messages.count("It had forgotten its Thread network (boot 11): S1 held for 10 s as it started") == 1  # once
    assert "Changed its parent: it found a better one (it heard its parent weakly)" in messages
    assert "Changed its parent (2 times): it had lost the one before" in messages


async def test_a_sensor_the_board_couldnt_read(client, services, start_sim):
    """Its fuel gauge doesn't answer: its battery is unknown (not 0 %), an alert says so, and no low battery
    alert. It answers again: the alert clears."""
    server = await start_sim(dynamic=False)
    device = await add_board(client, services, server)
    assert device["battery_mv"] == 3300 + 87 * 9 and device["sensors_failed"] == 0
    server.device.failed = coap.SENSOR_FUEL_GAUGE
    server.device.sample()
    device = await refresh(client)
    assert (device["battery"], device["battery_mv"], device["sensors_failed"]) == (None, None, coap.SENSOR_FUEL_GAUGE)
    assert services.db.readings("1a2b3c4d")[-1]["battery"] is None
    raised = {a["key"]: a["message"] for a in services.alerts.scan()} | {a["key"]: a["message"] for a in services.db.open_alerts()}
    assert raised["sensor-failed:1a2b3c4d"].endswith("couldn't read its fuel gauge: its battery level is unknown. "
                                                     "A loose wire, or a sensor not fitted?")
    assert not [k for k in raised if k.startswith("battery:")]
    server.device.failed = 0
    server.device.sample()
    await refresh(client)
    services.alerts.scan()
    assert not [a for a in services.db.open_alerts() if a["key"] == "sensor-failed:1a2b3c4d"]


def test_a_low_battery_on_usb_is_no_alert(services):
    services.db.upsert_device("1a2b3c4d", address="127.0.0.1", battery=10, power="charging")
    assert not [key for key in services.alerts.conditions() if key.startswith("battery:")]
    services.db.upsert_device("1a2b3c4d", power="battery")
    assert [key for key in services.alerts.conditions() if key.startswith("battery:")]


async def test_a_crash_says_where(client, services, start_sim):
    server = await start_sim(dynamic=False)
    await add_board(client, services, server)
    server.device.crash(4, 0x2B4C0)
    time.sleep(0.35)
    device = await refresh(client)
    assert (device["reset_cause"], device["fault"]) == ("crash", "4@0002b4c0")
    alert = services.alerts.state()["open"][-1]
    assert alert["message"] == "ha-coap-1a2b3c4d restarted: a crash (fatal error 4 at 0x0002b4c0)"


async def test_older_firmware_is_not_asked_for_diag_again(client, services, start_sim):
    server = await start_sim(dynamic=False, diag=False)
    device = await add_board(client, services, server)
    assert device["boots"] is None and device["no_diag_fw"] == device["fw_version"]
    assert device["last_error"] == "" and device["online"]
    started = time.monotonic()
    await refresh(client)
    assert time.monotonic() - started < 0.5  # no wait for an answer that never comes

    # After an update to a firmware with 'diag', it's asked again
    server.device.diag = True
    services.db.upsert_device("1a2b3c4d", fw_version="older")
    device = await refresh(client)
    assert device["boots"] == 1 and device["no_diag_fw"] == ""


async def test_a_lost_diag_answer_is_not_older_firmware(client, services, start_sim):
    # A board whose firmware answers 'diag' misses one answer (a weak link): it's asked again the
    # next time, not taken for older firmware (its map position would freeze)
    server = await start_sim(dynamic=False)
    device = await add_board(client, services, server)
    assert device["no_diag_fw"] == "" and device["diag_time"]
    server.device.diag = False                       # the answer is lost
    device = await refresh(client)
    assert device["no_diag_fw"] == "" and device["online"]
    server.device.diag = True
    server.device.rloc16 = 0x5003                    # it moved meanwhile
    device = await refresh(client)
    assert device["rloc16"] == "0x5003"


async def test_a_board_taken_for_older_firmware_is_asked_again(client, services, start_sim):
    # Taken for firmware without 'diag' (a lost answer, before this was fixed), while another board
    # on its firmware answers it: asked again
    server = await start_sim(dynamic=False)
    device = await add_board(client, services, server)
    services.db.upsert_device("ffff0000", address="fd00::9", fw_version=device["fw_version"], diag_time=time.time())
    services.db.upsert_device("1a2b3c4d", no_diag_fw=device["fw_version"])
    server.device.rloc16 = 0x5004
    device = await refresh(client)
    assert device["no_diag_fw"] == "" and device["rloc16"] == "0x5004"


# ---------------------------------------------------------------- settings on the board

async def test_read_and_change_the_boards_settings(client, services, start_sim):
    server = await start_sim(dynamic=False)
    await add_board(client, services, server)
    path = "/api/devices/1a2b3c4d/board-settings"
    settings = (await client.post(f"{path}/read", json={}, headers=CHANGE)).json()
    assert settings["settings"]["sample_s"] == {"value": 900, "default": 900, "min": 10, "max": 86400}
    assert settings["soil_mv"] > 0

    changed = (await client.put(path, json={"values": {"sample_s": 600, "pump_s": 3}}, headers=CHANGE)).json()
    assert changed["settings"]["sample_s"]["value"] == 600 and server.device.pump_duration == 3
    activity = services.db.recent_activity("1a2b3c4d", "settings", 5)
    assert activity[0]["message"] == "Settings changed: sampling period (s) 900 → 600, pump run time (s) 1 → 3"

    # Refused: out of range, dry under wet, an unknown name. Nothing changes.
    for values in ({"sample_s": 5}, {"soil_dry_mv": 900}, {"nope": 1}):
        response = await client.put(path, json={"values": values}, headers=CHANGE)
        assert response.status_code == 400, values
    assert server.device.settings["sample_s"] == 600 and server.device.settings["soil_dry_mv"] == 2200
    assert (await client.put(path, json={"values": {}}, headers=CHANGE)).status_code == 400


async def test_calibrating_the_soil_sensor(client, services, start_sim):
    server = await start_sim(dynamic=False)  # soil 42 % with the default calibration
    await add_board(client, services, server)
    path = "/api/devices/1a2b3c4d/board-settings"
    measured = (await client.post(f"{path}/sample", json={}, headers=CHANGE)).json()
    assert measured["samples"] == 2 and measured["soil_mv"] == server.device.soil_mv()
    assert services.db.device("1a2b3c4d")["soil_mv"] == measured["soil_mv"]

    # Calibrated so that this soil reads as dry: the readings follow
    await client.put(path, json={"values": {"soil_dry_mv": measured["soil_mv"], "soil_wet_mv": 900}}, headers=CHANGE)
    assert (await refresh(client))["soil_moisture"] == 0


async def test_older_firmware_has_no_settings(client, services, start_sim):
    server = await start_sim(dynamic=False, diag=False)
    await add_board(client, services, server)
    response = await client.post("/api/devices/1a2b3c4d/board-settings/read", json={}, headers=CHANGE)
    assert response.status_code == 400 and "firmware can't do this" in response.json()["detail"]


async def test_the_same_settings_on_several_boards(client, services, start_sim):
    server = await start_sim(dynamic=False)
    await add_board(client, services, server)
    services.db.upsert_device("5e6f7a8b", name="fern")  # no address
    response = await client.post("/api/board-settings", json={"device_ids": ["1a2b3c4d", "5e6f7a8b"],
                                                               "values": {"poll_ms": 5000}}, headers=CHANGE)
    results = response.json()["results"]
    assert results["1a2b3c4d"] == "" and "no network address" in results["5e6f7a8b"]
    assert server.device.settings["poll_ms"] == 5000
    assert (await client.post("/api/board-settings", json={"device_ids": []}, headers=CHANGE)).status_code == 400


# ---------------------------------------------------------------- the map: boards named by their own report

def legacy_topology():
    """An older border router's view: a child without addresses, no signal for its link."""
    return {"nodes": [{"id": "r1", "rloc16_hex": "0x5c00", "ipv6": [], "kind": "router"},
                      {"id": "c1", "rloc16_hex": "0x5c01", "ipv6": [], "kind": "child", "parent": "r1"}],
            "links": [{"a": "c1", "b": "r1", "kind": "child", "link_quality_in": None, "link_quality_out": None,
                       "link_margin": None, "average_rssi": None, "last_rssi": None}]}


def test_a_board_is_named_by_its_short_address(services):
    services.db.upsert_device("1a2b3c4d", name="basil", address="fd2a:83c:28ba:1::9", rloc16="0x5c01",
                              parent_rloc16="0x5c00", parent_rssi=-70, link_quality=2, diag_time=time.time())
    topology = legacy_topology()
    services.network._name_boards(topology)
    child = topology["nodes"][1]
    assert (child["device_id"], child["name"], child["named_by"]) == ("1a2b3c4d", "basil", "rloc16")
    # Its router gave no addresses: the one the app reaches it at, marked as such
    assert child["ipv6"] == ["fd2a:83c:28ba:1::9"] and child["ipv6_from_app"] is True
    link = topology["links"][0]
    assert (link["average_rssi"], link["link_quality_in"], link["from_board"]) == (-70, 2, True)


def test_an_old_report_names_nothing(services):
    services.db.upsert_device("1a2b3c4d", name="basil", rloc16="0x5c01", diag_time=time.time() - 3 * 86400)
    topology = legacy_topology()
    services.network._name_boards(topology)
    assert "device_id" not in topology["nodes"][1]


def test_a_border_router_measure_wins(services):
    services.db.upsert_device("1a2b3c4d", name="basil", address="fd11::1", rloc16="0x5c01", parent_rloc16="0x5c00",
                              parent_rssi=-70, link_quality=2, diag_time=time.time())
    topology = legacy_topology()
    topology["nodes"][1]["ipv6"] = ["fd11::1"]
    topology["links"][0]["link_margin"] = 30
    services.network._name_boards(topology)
    assert topology["nodes"][1]["device_id"] == "1a2b3c4d" and "named_by" not in topology["nodes"][1]
    assert topology["nodes"][1]["ipv6"] == ["fd11::1"] and "ipv6_from_app" not in topology["nodes"][1]  # its own
    assert topology["links"][0]["average_rssi"] is None and "from_board" not in topology["links"][0]


# ---------------------------------------------------------------- the simulated boards

async def test_removing_the_simulated_boards(client, services):
    services.db.upsert_device("aaaa0001", name="sim", address="127.0.0.2")
    services.db.upsert_device("aaaa0002", name="sim v6", address="::1")
    services.db.upsert_device("bbbb0001", name="real", address="fd11:22::1")
    services.db.add_reading("aaaa0001", 80, 40, 50, 20)
    services.db.add_activity("aaaa0001", "restart", "Restarted: power on")
    removed = (await client.post("/api/devices/remove-simulated", headers=CHANGE)).json()["removed"]
    assert sorted(removed) == ["aaaa0001", "aaaa0002"]
    assert [d["device_id"] for d in services.db.devices()] == ["bbbb0001"]
    assert services.db.readings("aaaa0001", 0) == [] and services.db.recent_activity("aaaa0001", "restart", 5) == []


async def test_the_pump_run_time_is_remembered(client, services, start_sim):
    server = await start_sim(dynamic=False)
    device = await add_board(client, services, server)
    assert device["pump_s"] == 1  # its 'diag' tells it
    state = (await client.post("/api/devices/1a2b3c4d/pump", json={"seconds": 5}, headers=CHANGE)).json()
    assert state["duration"] == 5 and server.device.pump_duration == 5
    assert (await client.get("/api/devices/1a2b3c4d/details")).json()["device"]["pump_s"] == 5

    # Changed as a setting: the record follows
    await client.put("/api/devices/1a2b3c4d/board-settings", json={"values": {"pump_s": 7}}, headers=CHANGE)
    assert services.db.device("1a2b3c4d")["pump_s"] == 7


async def test_forgetting_the_network(client, services, start_sim):
    server = await start_sim(dynamic=False)
    await add_board(client, services, server)
    device = (await client.post("/api/devices/1a2b3c4d/forget-network", json={}, headers=CHANGE)).json()
    assert device["last_error"].startswith("Forgot its network")
    assert services.db.recent_activity("1a2b3c4d", "network", 5)[0]["message"].startswith("Told to forget")
    await asyncio.sleep(0.3)  # the board answers, then resets
    assert server.device.resets == 1 and server.device.boots == 2


# ---------------------------------------------------------------- SRP: the boards' names

async def test_the_name_registration_is_reported(client, services, start_sim):
    server = await start_sim(dynamic=False)
    device = await add_board(client, services, server)
    assert device["srp_state"] == "registered"
    assert server.device.srp_server.advertised("ha-coap-1a2b3c4d")


async def test_forgetting_keeps_the_name(client, services, start_sim):
    """The board removes its registration, keeps its SRP key, and takes its name back."""
    srp = simdevice.SimulatedSrpServer()
    server = await start_sim(dynamic=False, srp_server=srp)
    key = server.device.srp_key
    server.device.forget_network(rejoin_s=0.2)
    assert not srp.advertised("ha-coap-1a2b3c4d")          # gone from the LAN at once
    await asyncio.sleep(0.3)
    assert server.device.srp_key == key and server.device.srp_state == "registered"
    assert srp.advertised("ha-coap-1a2b3c4d")


async def test_a_new_key_cant_take_the_name(start_sim):
    """What happened when forgetting the network also erased the SRP key: the border router
    keeps the name for the old key, and refuses the board's new registration for 14 days."""
    srp = simdevice.SimulatedSrpServer()
    server = await start_sim(dynamic=False, srp_server=srp, forget_wipes_srp_key=True)
    server.device.forget_network(rejoin_s=0.2)
    await asyncio.sleep(0.3)
    assert server.device.srp_state == "failed" and not srp.advertised("ha-coap-1a2b3c4d")
    assert "srp=failed" in server.device.diag_payload().decode()


def test_txt_records_are_read():
    txt = discovery.txt_records({b"id": b"1a2b3c4d", b"fw": b"f83f898", b"hw": b"v2.0", b"sim": b"1", b"flag": None})
    assert txt == {"id": "1a2b3c4d", "fw": "f83f898", "hw": "v2.0", "sim": "1", "flag": ""}


async def test_found_boards_say_what_they_run(services):
    async def discover(timeout):
        return [discovery.Found("ha-coap-1a2b3c4d", "1a2b3c4d", "fd11::1", {"fw": "f83f898", "hw": "v2.0"}),
                discovery.Found("ha-coap-5e6f7a8b", "5e6f7a8b", "fd11::2", {})]  # older firmware: no TXT

    services.inventory._discover = discover
    await services.inventory.discover()
    assert (services.db.device("1a2b3c4d")["fw_version"], services.db.device("1a2b3c4d")["hw_version"]) == ("f83f898", "v2.0")
    assert services.db.device("5e6f7a8b")["fw_version"] == ""


# ---------------------------------------------------------------- the page's data: timeline, graph, fleet health

async def test_a_boards_timeline(client, services):
    services.db.upsert_device("1a2b3c4d", name="basil")
    now = time.time()
    services.db.add_update("job", "1a2b3c4d", "udp", "ab" * 32, "1.1.0", now - 300, now - 200, "updated", "Updated and confirmed")
    services.db.add_activity("1a2b3c4d", "restart", "Restarted: a software reset", when=now - 190)
    services.db.add_activity("1a2b3c4d", "pump", "Pump started from the app (3 s)", when=now - 100)
    services.db.add_network_event("1a2b3c4d", "basil: parent changed from 0x5000 to 0x6800")
    entries = (await client.get("/api/devices/1a2b3c4d/timeline")).json()
    assert [e["kind"] for e in entries][:3] == ["parent", "pump", "restart"]          # newest first
    update = next(e for e in entries if e["kind"] == "update")
    assert update["detail"]["result"] == "updated" and update["detail"]["message"] == "Updated and confirmed"
    assert next(e for e in entries if e["kind"] == "parent")["text"] == "parent changed from 0x5000 to 0x6800"
    assert (await client.get("/api/devices/nope/timeline")).status_code == 404


async def test_every_board_on_one_chart(client, services):
    now = time.time()
    for device_id, name in (("aaaa0001", "basil"), ("aaaa0002", "fern")):
        services.db.upsert_device(device_id, name=name)
        for i in range(600):  # more than a chart's points: averaged
            services.db.add_reading(device_id, 80, 40 + i % 5, 50, 20, when=now - (600 - i) * 600)
    series = (await client.get("/api/graph?metric=soil_moisture&days=7")).json()
    assert [s["name"] for s in series] == ["basil", "fern"]
    assert 0 < len(series[0]["points"]) <= fleet.GRAPH_POINTS
    assert all(40 <= v <= 44 for _, v in series[0]["points"])
    only = (await client.get("/api/graph?metric=battery&days=1&device_ids=aaaa0002")).json()
    assert [s["name"] for s in only] == ["fern"] and only[0]["points"][0][1] == 80
    assert (await client.get("/api/graph?metric=nope")).status_code == 400


async def test_fleet_health(client, services):
    services.db.upsert_device("aaaa0001", name="basil")
    services.db.add_activity("aaaa0001", "restart", "Restarted: the watchdog: it stopped responding")
    services.db.add_activity("aaaa0001", "restart", "Restarted: a software reset")
    rows = {r["device_id"]: r for r in (await client.get("/api/fleet-health")).json()}
    assert (rows["aaaa0001"]["restarts"], rows["aaaa0001"]["bad_restarts"]) == (2, 1)
    assert rows["aaaa0001"]["image_status"] == "no-release"


async def test_the_page_can_be_installed(client):
    assert 'rel="manifest"' in (await client.get("/")).text
    manifest = (await client.get("/static/manifest.json")).json()
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/"
    for icon in manifest["icons"]:
        assert (await client.get(icon["src"])).headers["content-type"] == "image/png"


def test_the_key_a_boards_bootloader_takes(services):
    """From the image it runs: MCUboot only starts an image signed with its key. Not known for an
    image the library doesn't have (flashed from another computer), until it's added."""
    from hacoap_manager.app import boot_key_of

    class Check:
        def __init__(self):
            self.calls = 0

        def check(self, image_hash, read):
            self.calls += 1
            return {"signer": {"a" * 64: "yours", "b" * 64: "development", "c" * 64: "other"}[image_hash]}

    class Library:
        def data(self, image_hash):
            return b"image"

    class Db:
        def __init__(self):
            self.images = {"a" * 64, "b" * 64, "c" * 64}

        def image(self, image_hash):
            return {"hash": image_hash} if image_hash in self.images else None

    db, check = Db(), Check()
    boot_key = boot_key_of(db, Library(), check)
    assert boot_key("a" * 64) == "yours" and boot_key("b" * 64) == "development"
    assert boot_key("c" * 64) is None  # another key: not one of the two
    assert boot_key("d" * 64) is None  # not in the library
    db.images.add("d" * 64)
    check_calls = check.calls
    assert boot_key("a" * 64) == "yours" and check.calls == check_calls  # remembered
    # In the API's devices
    services.db.upsert_device("1a2b3c4d", address="fd11::1", image_hash="a" * 64)
    services.inventory.boot_key = boot_key
    assert services.inventory.devices()[0]["boot_key"] == "yours"
