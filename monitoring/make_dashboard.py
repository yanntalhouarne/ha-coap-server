"""Writes monitoring/grafana/dashboards/hacoap-fleet.json (python monitoring/make_dashboard.py): the fleet at a glance, the plants, the
batteries, and the network and radio health."""
import json
from pathlib import Path

OUT = Path(__file__).parent / "grafana" / "dashboards" / "hacoap-fleet.json"
DS = {"type": "prometheus", "uid": "hacoap-prometheus"}
SEL = 'name=~"$board"'
panels = []
next_id = [1]
y = [0]


def add(panel, w, h, x):
    panel.update({"id": next_id[0], "datasource": DS, "gridPos": {"x": x, "y": y[0], "w": w, "h": h}})
    next_id[0] += 1
    panels.append(panel)


def row(title):
    panels.append({"id": next_id[0], "type": "row", "title": title, "collapsed": False,
                   "gridPos": {"x": 0, "y": y[0], "w": 24, "h": 1}, "panels": []})
    next_id[0] += 1
    y[0] += 1


def target(expr, legend="{{name}}", instant=False, fmt="time_series"):
    t = {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": "A", "format": fmt}
    if instant:
        t.update({"instant": True, "range": False})
    return t


def stat(title, expr, unit="none", thresholds=None, description=""):
    return {"type": "stat", "title": title, "description": description, "targets": [target(expr, "", instant=True)],
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": "value", "graphMode": "none", "textMode": "value", "justifyMode": "center"},
            "fieldConfig": {"defaults": {"unit": unit, "decimals": 0,
                                         "thresholds": {"mode": "absolute", "steps": thresholds or [{"color": "green", "value": None}]}},
                            "overrides": []}}


def series(title, expr, unit="none", minimum=None, maximum=None, description="", bars=False, decimals=None, legend="{{name}}"):
    custom = {"drawStyle": "bars" if bars else "line", "lineWidth": 2, "fillOpacity": 60 if bars else 8,
              "showPoints": "never", "spanNulls": 3600000, "lineInterpolation": "smooth" if not bars else "linear",
              "barAlignment": 0, "stacking": {"mode": "none"}}
    defaults = {"unit": unit, "custom": custom, "color": {"mode": "palette-classic"}}
    if minimum is not None:
        defaults["min"] = minimum
    if maximum is not None:
        defaults["max"] = maximum
    if decimals is not None:
        defaults["decimals"] = decimals
    return {"type": "timeseries", "title": title, "description": description, "targets": [target(expr, legend)],
            "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": ["lastNotNull", "min", "max"]},
                        "tooltip": {"mode": "multi", "sort": "desc"}},
            "fieldConfig": {"defaults": defaults, "overrides": []}}


# --- At a glance
row("At a glance")
add(stat("Boards online", 'sum(hacoap_boards{state="online"})', description="Boards that answered lately"), 4, 4, 0)
add(stat("Boards not answering", 'sum(hacoap_boards{state="offline"})',
         thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}]), 4, 4, 4)
add(stat("Plants that need water", "sum(hacoap_board_needs_water)",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]), 4, 4, 8)
add(stat("Open alerts", "sum(hacoap_alerts_open) or vector(0)",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]), 4, 4, 12)
add(stat("Lowest battery", "min(hacoap_board_battery_percent)", "percent",
         [{"color": "red", "value": None}, {"color": "orange", "value": 20}, {"color": "green", "value": 40}]), 4, 4, 16)
add(stat("Router changes, last 24 h", "sum(increase(hacoap_board_parent_changes_total[24h]))",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 10}, {"color": "red", "value": 25}],
         description="Boards changing parent: a few a day is normal; many means boards on the edge between routers"), 4, 4, 20)
y[0] += 4

# --- The plants
row("The plants")
add(series("Soil moisture", f"hacoap_board_soil_moisture_percent{{{SEL}}}", "percent", 0, 100,
           "Each plant's soil moisture (its watering target is on its page in the fleet manager)"), 12, 8, 0)
add(series("Temperature", f"hacoap_board_temperature_celsius{{{SEL}}}", "celsius", decimals=1), 6, 8, 12)
add(series("Air humidity", f"hacoap_board_air_humidity_percent{{{SEL}}}", "percent", 0, 100), 6, 8, 18)
y[0] += 8

# --- The batteries
row("The batteries")
add(series("Battery", f"hacoap_board_battery_percent{{{SEL}}}", "percent", 0, 100), 12, 8, 0)
add(series("Battery voltage", f"hacoap_board_battery_volts{{{SEL}}}", "volt", decimals=2), 6, 8, 12)
bars = {"type": "bargauge", "title": "Days of battery left", "description": "At each battery's recent rate (needs a day on battery)",
        "targets": [target(f"hacoap_board_battery_days_left{{{SEL}}}", instant=True)],
        "options": {"orientation": "horizontal", "displayMode": "basic", "showUnfilled": True,
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
        "fieldConfig": {"defaults": {"unit": "d", "min": 0, "decimals": 0,
                                     "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None},
                                                                                  {"color": "orange", "value": 30},
                                                                                  {"color": "green", "value": 90}]}},
                        "overrides": []}}
add(bars, 6, 8, 18)
y[0] += 8

# --- The network
row("The network")
add(series("Signal from its parent", f"hacoap_board_parent_rssi_dbm{{{SEL}}}", "dBm",
           description="How well each board hears its router (average RSSI): above -70 is comfortable, below -85 is weak"), 12, 8, 0)
add(series("Link margin at the router", f"hacoap_board_link_margin_db{{{SEL}}}", "dB",
           description="How well its router hears each board, from the network readings: over 20 dB is good"), 12, 8, 12)
y[0] += 8
add(series("Router changes per day", f"increase(hacoap_board_parent_changes_total{{{SEL}}}[24h])", bars=True, decimals=0,
           description="Parent changes in the 24 hours before each point (counted since each board started)"), 12, 8, 0)
add(series("Round trip", f"hacoap_board_round_trip_seconds{{{SEL}}}", "s", 0,
           description="Each board's last silent ping (Ping all, or Ping every in the fleet manager's settings)"), 12, 8, 12)
y[0] += 8

# --- The radios
row("The radios (firmware of Dec 1 and newer)")
add(series("Frames sent again", f"100 * increase(hacoap_board_radio_retries_total{{{SEL}}}[1h]) / "
                                f"increase(hacoap_board_radio_tx_frames_total{{{SEL}}}[1h])", "percent", 0,
           description="Share of frames that needed a retransmission, per hour: a weak link climbs here first"), 8, 8, 0)
add(series("Frames lost per hour", f"increase(hacoap_board_radio_failed_total{{{SEL}}}[1h])", bars=True, decimals=0,
           description="Frames given up on after every retry"), 8, 8, 8)
add(series("Busy channel per hour", f"increase(hacoap_board_radio_busy_channel_total{{{SEL}}}[1h])", bars=True, decimals=0,
           description="Frames not sent because the channel was busy: Wi-Fi or other interference nearby"), 8, 8, 16)
y[0] += 8

# --- The boards
row("The boards")
add(series("Restarts per day", f"increase(hacoap_board_boots_total{{{SEL}}}[24h])", bars=True, decimals=0,
           description="Starts in the 24 hours before each point: updates, resets, the watchdog, power"), 12, 8, 0)
table = {"type": "table", "title": "Firmware",
         "targets": [target(f"hacoap_board_info{{{SEL}}}", "", instant=True, fmt="table")],
         "options": {"showHeader": True, "sortBy": [{"displayName": "name", "desc": False}]},
         "fieldConfig": {"defaults": {}, "overrides": []},
         "transformations": [{"id": "organize", "options": {
             "excludeByName": {"Time": True, "Value": True, "__name__": True, "instance": True, "job": True},
             "indexByName": {"name": 0, "plant": 1, "board": 2, "location": 3, "firmware": 4, "commit": 5, "hardware": 6, "device": 7}}}]}
add(table, 12, 8, 12)
y[0] += 8

dashboard = {
    "uid": "hacoap-fleet", "title": "ha-coap fleet", "tags": ["ha-coap"], "timezone": "browser",
    "editable": False, "graphTooltip": 1, "refresh": "1m", "schemaVersion": 39, "version": 1,
    "time": {"from": "now-7d", "to": "now"},
    "templating": {"list": [{
        "name": "board", "label": "Board", "type": "query", "datasource": DS,
        "query": {"query": "label_values(hacoap_board_info, name)", "refId": "board"},
        "definition": "label_values(hacoap_board_info, name)", "refresh": 2, "sort": 1,
        "multi": True, "includeAll": True, "allValue": ".*",
        "current": {"selected": True, "text": ["All"], "value": ["$__all"]}}]},
    "annotations": {"list": []},
    "panels": panels,
}
# The app shows these panels by their IDs (static/js/grafana.js CHARTS): they must not move
EMBEDDED = {9: "Soil moisture", 10: "Temperature", 11: "Air humidity", 13: "Battery", 14: "Battery voltage",
            17: "Signal from its parent", 18: "Link margin at the router", 19: "Router changes per day", 20: "Round trip",
            22: "Frames sent again", 23: "Frames lost per hour", 24: "Busy channel per hour", 26: "Restarts per day"}
titles = {p["id"]: p["title"] for p in panels}
assert all(titles.get(pid) == title for pid, title in EMBEDDED.items()), \
    f"a panel the app shows moved: {[(pid, titles.get(pid)) for pid in EMBEDDED]} (add new panels at the end)"
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(dashboard, indent=2) + "\n", encoding="utf-8")
print(len(panels), "panels")
