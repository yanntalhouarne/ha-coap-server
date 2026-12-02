"""The fleet's numbers for Prometheus (GET /metrics, its text format): each board's readings,
battery, link and radio, the open alerts. Prometheus reads it every minute and keeps the
history; Grafana charts it.

Each board's series carry two labels: 'device' (its ID, which never changes) and 'name' (what
the app calls it: its plant's name, else the board's). A value the board hasn't given (older
firmware, a sensor it couldn't read, offline) is left out rather than sent as 0. The radio and
parent-change counters count since the board started: they go back to 0 when it restarts,
which Prometheus's rate() and increase() handle.
"""

import json
import time

from . import fleet
from .naming import display_name

# How recent a link sample or a ping must be to be the board's current one
RECENT_S = 2 * 3600

# name: (type, help)
METRICS = {
    "hacoap_manager_info": ("gauge", "The fleet manager, its version as a label"),
    "hacoap_boards": ("gauge", "Boards in the fleet manager, by state"),
    "hacoap_alerts_open": ("gauge", "Open alerts, by kind"),
    "hacoap_board_info": ("gauge", "A board, with its plant, room and firmware as labels"),
    "hacoap_board_online": ("gauge", "1 when the board answered lately, else 0"),
    "hacoap_board_last_seen_timestamp_seconds": ("gauge", "When the board last answered (Unix time)"),
    "hacoap_board_uptime_seconds": ("gauge", "How long the board has been running, at its last report"),
    "hacoap_board_boots_total": ("counter", "The board's starts since its flash was erased"),
    "hacoap_board_soil_moisture_percent": ("gauge", "Soil moisture"),
    "hacoap_board_soil_millivolts": ("gauge", "The soil sensor's output"),
    "hacoap_board_water_target_percent": ("gauge", "The soil moisture under which the plant needs water"),
    "hacoap_board_needs_water": ("gauge", "1 when the plant needs water"),
    "hacoap_board_air_humidity_percent": ("gauge", "Air humidity"),
    "hacoap_board_temperature_celsius": ("gauge", "Air temperature"),
    "hacoap_board_battery_percent": ("gauge", "Battery level"),
    "hacoap_board_battery_volts": ("gauge", "Battery voltage, from the fuel gauge"),
    "hacoap_board_battery_days_left": ("gauge", "How long the battery lasts at its recent rate (a day of readings needed)"),
    "hacoap_board_on_usb": ("gauge", "1 when the board runs from USB power"),
    "hacoap_board_tank_percent": ("gauge", "How full the plant's water tank is (when its size is set)"),
    "hacoap_board_parent_rssi_dbm": ("gauge", "How well the board hears its parent: average RSSI"),
    "hacoap_board_link_quality": ("gauge", "Link quality to its parent, 0 to 3, as the board hears it"),
    "hacoap_board_link_quality_out": ("gauge", "Link quality to its parent, 0 to 3, as its parent heard it when it attached"),
    "hacoap_board_link_margin_db": ("gauge", "Its parent's link margin to the board, from the latest network reading"),
    "hacoap_board_parent_changes_total": ("counter", "Times the board changed parents since it started"),
    "hacoap_board_round_trip_seconds": ("gauge", "The board's last silent ping's round trip"),
    "hacoap_board_radio_tx_frames_total": ("counter", "Frames sent that asked for an acknowledgement, since it started"),
    "hacoap_board_radio_retries_total": ("counter", "Frames sent again, since it started"),
    "hacoap_board_radio_failed_total": ("counter", "Frames given up on after every retry, since it started"),
    "hacoap_board_radio_busy_channel_total": ("counter", "Frames not sent: the channel was busy, since it started"),
    "hacoap_board_radio_attach_attempts_total": ("counter", "Attach attempts while detached, since it started"),
}

RADIO = {"tx": "hacoap_board_radio_tx_frames_total", "retry": "hacoap_board_radio_retries_total",
         "tx_fail": "hacoap_board_radio_failed_total", "cca": "hacoap_board_radio_busy_channel_total",
         "attach": "hacoap_board_radio_attach_attempts_total"}


def _label(value):
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(labels):
    return "{" + ",".join(f'{key}="{_label(value)}"' for key, value in labels.items()) + "}" if labels else ""


def _number(value):
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    return repr(float(value))


def collect(db, inventory, alerts, version, now=None):
    """Every sample now: [(metric, labels, value)]."""
    now = now or time.time()
    samples = [("hacoap_manager_info", {"version": version}, 1)]
    devices = inventory.devices()
    plants = {p["device_id"]: p for p in fleet.wall(db, inventory, now)}
    pings = {}
    for ping in db.round_trips(now - RECENT_S):
        pings[ping["device_id"]] = ping   # oldest first: the last one stays
    online = sum(1 for d in devices if d["online"])
    samples += [("hacoap_boards", {"state": "online"}, online), ("hacoap_boards", {"state": "offline"}, len(devices) - online)]
    kinds = {}
    for alert in alerts:
        kinds[alert["kind"]] = kinds.get(alert["kind"], 0) + 1
    samples += [("hacoap_alerts_open", {"kind": kind}, count) for kind, count in sorted(kinds.items())]

    for device in devices:
        device_id = device["device_id"]
        labels = {"device": device_id, "name": display_name(device) or device_id}
        add = lambda metric, value: value is not None and samples.append((metric, labels, value))  # noqa: E731
        samples.append(("hacoap_board_info", {**labels, "board": device.get("name") or "", "plant": device.get("plant") or "",
                                              "location": device.get("location") or "",
                                              "firmware": device.get("image_version") or "",
                                              "commit": device.get("fw_version") or "",
                                              "hardware": device.get("hw_version") or ""}, 1))
        add("hacoap_board_online", bool(device["online"]))
        add("hacoap_board_last_seen_timestamp_seconds", device.get("last_seen"))
        add("hacoap_board_uptime_seconds", device.get("uptime_s"))
        add("hacoap_board_boots_total", device.get("boots"))
        add("hacoap_board_soil_moisture_percent", device.get("soil_moisture"))
        add("hacoap_board_soil_millivolts", device.get("soil_mv"))
        add("hacoap_board_water_target_percent", device.get("water_target"))
        add("hacoap_board_needs_water", bool(device.get("needs_water")))
        add("hacoap_board_air_humidity_percent", device.get("air_humidity"))
        add("hacoap_board_temperature_celsius", device.get("temperature"))
        add("hacoap_board_battery_percent", device.get("battery"))
        add("hacoap_board_battery_volts", device["battery_mv"] / 1000 if device.get("battery_mv") else None)
        forecast = (plants.get(device_id) or {}).get("battery_forecast")
        add("hacoap_board_battery_days_left", forecast["days_left"] if forecast else None)
        add("hacoap_board_on_usb", device.get("power") in fleet.ON_USB if device.get("power") else None)
        tank = device.get("tank") or {}
        add("hacoap_board_tank_percent", tank.get("percent"))
        add("hacoap_board_parent_rssi_dbm", device.get("parent_rssi"))
        add("hacoap_board_link_quality", device.get("link_quality"))
        add("hacoap_board_link_quality_out", device.get("link_quality_out"))
        # Its router's margin to it; a border router read through its command line gives the RSSI
        # only: the margin over the noise floor then, as the network map shows it
        margins = [s["link_margin"] if s["link_margin"] is not None else s["average_rssi"] - fleet.NOISE_FLOOR_DBM
                   for s in db.link_samples(device_id, now - RECENT_S)
                   if s["link_margin"] is not None or s["average_rssi"] is not None]
        add("hacoap_board_link_margin_db", max(0, margins[-1]) if margins else None)
        add("hacoap_board_parent_changes_total", device.get("parent_changes"))
        ping = pings.get(device_id)
        add("hacoap_board_round_trip_seconds", ping["ms"] / 1000 if ping and ping["ms"] is not None else None)
        try:
            radio = json.loads(device["radio"]) if device.get("radio") else {}
        except ValueError:
            radio = {}
        for key, metric in RADIO.items():
            add(metric, radio.get(key))
    return samples


def render(samples):
    """Prometheus's text format: each metric's HELP and TYPE, then its samples."""
    by_metric = {}
    for metric, labels, value in samples:
        by_metric.setdefault(metric, []).append((labels, value))
    lines = []
    for metric, (kind, help_text) in METRICS.items():
        if metric not in by_metric:
            continue
        lines += [f"# HELP {metric} {help_text}", f"# TYPE {metric} {kind}"]
        lines += [f"{metric}{_labels(labels)} {_number(value)}" for labels, value in by_metric[metric]]
    return "\n".join(lines) + "\n"
