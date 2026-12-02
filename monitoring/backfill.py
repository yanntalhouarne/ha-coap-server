"""The fleet manager's history as Prometheus data, from before Prometheus ran (backfill.sh imports it).

Reads the fleet manager's database (read only) and writes OpenMetrics text, which
`promtool tsdb create-blocks-from openmetrics` turns into Prometheus blocks. Same names and labels
as the fleet manager's /metrics (device: the board's ID, name: its plant's name, else the board's),
so the history and what Prometheus reads since join up in every chart.

Prometheus reads /metrics every minute, and a value there is the board's latest; the fleet manager
kept one about every 15 minutes. Each value is written again every STEP_S until the next one, as
Prometheus would have seen it, but no longer than its HOLD: a longer gap (the board offline) stays
a gap. Only from before UNTIL (Prometheus's own first sample): the two never overlap.

What the database has a history of: soil, air humidity, temperature, battery, USB power, its
router's link margin to each board, the pings, the restarts (hacoap_board_boots_total) and the
router changes the network readings saw (hacoap_board_parent_changes_total: counted by the fleet
manager here, by the board since it started in Prometheus's own data). Not the board's own signal
or its radio counters: the fleet manager keeps only their latest values.

    python3 backfill.py --db ~/.local/share/hacoap-manager/manager.db --until <unix time> --out history.om
"""

import argparse
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

STEP_S = 240            # within Prometheus's 5 minute look-back: a held value reads as continuous
NOISE_FLOOR_DBM = -100  # a border router read through its command line gives the RSSI only (fleet.py)
ON_USB = ("usb", "charging", "charged")
COUNTER_STEP_S = 300    # the counters, every 5 minutes from the first record
# The labels Prometheus adds to what it reads (prometheus.yml: its job, and the target as instance):
# the history must have them too, or each board's history would be a series beside its own
SCRAPE_LABELS = {"job": "hacoap", "instance": "127.0.0.1:8710"}

GAUGES = {  # metric: (help, hold in seconds)
    "hacoap_board_soil_moisture_percent": ("Soil moisture", 1800),
    "hacoap_board_air_humidity_percent": ("Air humidity", 1800),
    "hacoap_board_temperature_celsius": ("Air temperature", 1800),
    "hacoap_board_battery_percent": ("Battery level", 1800),
    "hacoap_board_on_usb": ("1 when the board runs from USB power", 1800),
    "hacoap_board_link_margin_db": ("Its parent's link margin to the board, from the latest network reading", 5400),
    "hacoap_board_round_trip_seconds": ("The board's last silent ping's round trip", 7200),
}
COUNTERS = {
    "hacoap_board_boots": "The board's starts since its flash was erased",
    "hacoap_board_parent_changes": "Times the board changed parents (here: as the network readings saw them)",
}


def label(value):
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def held(points, hold, until):
    """[(time, value)] in time order, each written again every STEP_S until the next, for at most
    'hold' seconds, before 'until'."""
    out = []
    for i, (at, value) in enumerate(points):
        end = min(at + hold, points[i + 1][0] if i + 1 < len(points) else at + hold, until)
        t = at
        while t < end:
            out.append((t, value))
            t += STEP_S
    return out


def prometheus_start(url):
    """Prometheus's own first sample (Unix time), or None."""
    query = "min_over_time(timestamp(hacoap_manager_info)[90d:1m])"
    with urllib.request.urlopen(f"{url}/api/v1/query?query={urllib.parse.quote(query)}", timeout=60) as response:
        result = json.load(response)["data"]["result"]
    return float(result[0]["value"][1]) if result else None


def history(db, until):
    """{metric: {device_id: [(time, value)]}}, {device_id: name}."""
    names = {}
    for device_id, plant, name in db.execute("SELECT device_id, plant, name FROM devices"):
        names[device_id] = (plant or "").strip() or name or device_id
    series = {metric: {} for metric in list(GAUGES) + [f"{c}_total" for c in COUNTERS]}

    def add(metric, device_id, at, value):
        if value is not None and at < until and device_id in names:
            series[metric].setdefault(device_id, []).append((at, value))

    for device_id, at, battery, soil, air, temperature, power in db.execute(
            "SELECT device_id, time, battery, soil_moisture, air_humidity, temperature, power FROM readings ORDER BY time"):
        add("hacoap_board_battery_percent", device_id, at, battery)
        add("hacoap_board_soil_moisture_percent", device_id, at, soil)
        add("hacoap_board_air_humidity_percent", device_id, at, air)
        add("hacoap_board_temperature_celsius", device_id, at, temperature)
        add("hacoap_board_on_usb", device_id, at, (1 if power in ON_USB else 0) if power else None)
    for device_id, at, margin, rssi in db.execute(
            "SELECT device_id, time, link_margin, average_rssi FROM link_samples ORDER BY time"):
        value = margin if margin is not None else (rssi - NOISE_FLOOR_DBM if rssi is not None else None)
        add("hacoap_board_link_margin_db", device_id, at, max(0, value) if value is not None else None)
    for device_id, at, ms in db.execute("SELECT device_id, time, ms FROM round_trips ORDER BY time"):
        add("hacoap_board_round_trip_seconds", device_id, at, ms / 1000 if ms is not None else None)

    # The restarts: the board's boot count now, less those after each moment
    boots_now = {d: b for d, b in db.execute("SELECT device_id, boots FROM devices") if b is not None}
    restarts = {}
    for device_id, at, message in db.execute("SELECT device_id, time, message FROM activity WHERE kind = 'restart' ORDER BY time"):
        many = re.search(r"\((\d+) restarts since", message or "")
        restarts.setdefault(device_id, []).append((at, int(many.group(1)) if many else 1))
    changes = {}
    for device_id, at in db.execute("SELECT device_id, time FROM network_events WHERE message LIKE '%parent changed%' ORDER BY time"):
        changes.setdefault(device_id, []).append(at)
    first = db.execute("SELECT MIN(time) FROM readings").fetchone()[0] or until
    for device_id in names:
        steps = range(int(first), int(until), COUNTER_STEP_S)
        if device_id in boots_now:
            events = restarts.get(device_id, [])
            for at in steps:
                later = sum(count for when, count in events if when > at)
                add("hacoap_board_boots_total", device_id, at, max(0, boots_now[device_id] - later))
        seen = changes.get(device_id, [])
        if seen:
            for at in steps:
                add("hacoap_board_parent_changes_total", device_id, at, sum(1 for when in seen if when <= at))
    return series, names


def openmetrics(series, names, until, out):
    lines = 0
    for metric, by_device in series.items():
        if not by_device:
            continue
        counter = metric.endswith("_total")
        family = metric[:-len("_total")] if counter else metric
        help_text = COUNTERS[family] if counter else GAUGES[metric][0]
        out.write(f"# HELP {family} {help_text}\n# TYPE {family} {'counter' if counter else 'gauge'}\n")
        for device_id, points in sorted(by_device.items()):
            points = sorted(points)
            if not counter:
                points = held(points, GAUGES[metric][1], until)
            pairs = {"device": device_id, "name": names[device_id], **SCRAPE_LABELS}
            labels = "{" + ",".join(f'{key}="{label(value)}"' for key, value in pairs.items()) + "}"
            last = None
            for at, value in points:
                stamp = int(at)
                if stamp == last:
                    continue   # one value per second per series
                last = stamp
                out.write(f"{metric}{labels} {float(value):g} {stamp}\n")
                lines += 1
    out.write("# EOF\n")
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", required=True)
    parser.add_argument("--until", type=float, help="Unix time: only from before it (default: Prometheus's first sample)")
    parser.add_argument("--prometheus", default="http://127.0.0.1:9090")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    until = args.until or prometheus_start(args.prometheus) or time.time()
    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    series, names = history(db, until)
    with open(args.out, "w", encoding="utf-8") as out:
        lines = openmetrics(series, names, until, out)
    print(f"backfill: {lines} samples of {len(names)} boards, until {time.strftime('%Y-%m-%d %H:%M', time.localtime(until))}",
          file=sys.stderr)


if __name__ == "__main__":
    main()
