"""Fleet health: battery forecasts, which devices run the release image, which plants need
water, and the dashboard."""

import re
import time

from .naming import display_name, names

DAY = 86400
FORECAST_WINDOW_DAYS = 14   # battery readings used for the forecast
FORECAST_MIN_DAYS = 1       # on its battery for at least this long (all its stretches together) before a forecast
FORECAST_MIN_DROP = 2       # ...and down at least this many % in them: a single 1 % step, a day after a charge, reads as 1 %/day (3 months)
LOW_BATTERY = 20            # %
WEAK_MARGIN_DB = 10         # a link margin under this is weak (link quality 1 or less)
NOISE_FLOOR_DBM = -100      # the nRF52840's: a board's RSSI of its parent less this is its link margin
ONE_SIDED_HOURS = 3         # the parent's readings of a board (the network readings) of this long...
ONE_SIDED_GAP_DB = 10       # ...hear it this much better than it hears its parent...
ONE_SIDED_WEAK_DB = 25      # ...and it hears its parent at this margin or less: a one-sided link
ON_USB = ("usb", "charging", "charged")  # 'power' from newer firmware's 'diag', when not on the battery


def on_usb(record):
    """Whether a device, or a reading, is (was) on USB power: not draining its battery."""
    return (record.get("power") or "") in ON_USB

CHARGE_SETTLE_S = 3 * 3600  # after a charge, the battery's reading falls a few % as it settles: not its drain


def _settled(readings):
    """The readings, less those in the first hours after USB power (a charge): the reading falls
    then (94 % to 89 % in two hours, say) much faster than the battery drains."""
    kept, unplugged = [], None
    for r in readings:
        if on_usb(r):
            unplugged = r["time"]
        elif unplugged is not None and r["time"] - unplugged < CHARGE_SETTLE_S:
            continue
        kept.append(r)
    return kept


def one_sided_link(device, samples, now):
    """Whether the board hears its parent much less well than its parent hears it: messages to it
    get lost (its parent's are the ones that need resending), so updates stall and reads time out
    while its own messages go through. {parent, hears_db, heard_db, rssi}: its margin hearing its
    parent (its 'diag'), its parent's hearing it (the median of the network readings 'samples' with
    the same parent); or, without those, {parent, hears_lq, heard_lq, rssi} from link qualities
    (its parent's from when it attached, 'lq_out'). None when it isn't, or not known."""
    parent, rssi, diag_time = device.get("parent_rloc16") or "", device.get("parent_rssi"), device.get("diag_time")
    if not parent or rssi is None or rssi >= 0 or diag_time is None or now - diag_time > 2 * 3600:
        return None
    hears = max(0, rssi - NOISE_FLOOR_DBM)
    margins = sorted(s["link_margin"] for s in samples if s.get("parent") == parent and s.get("link_margin") is not None)
    if len(margins) >= 2:
        heard = margins[len(margins) // 2]
        if hears <= ONE_SIDED_WEAK_DB and heard - hears >= ONE_SIDED_GAP_DB:
            return {"parent": parent, "hears_db": hears, "heard_db": heard, "rssi": rssi}
        return None
    quality, quality_out = device.get("link_quality"), device.get("link_quality_out")
    if quality is not None and quality <= 1 and quality_out is not None and quality_out >= 3:
        return {"parent": parent, "hears_lq": quality, "heard_lq": quality_out, "rssi": rssi}
    return None


def tx_power_text(setting):
    """The border router's transmit power setting, for people: '+8 dBm', or 'as it is (0 dBm by default)'."""
    try:
        value = int(str(setting).strip())
    except ValueError:
        return "as it is (0 dBm by default)"
    return f"{value:+d} dBm"


def battery_forecast(readings, empty_at=0):
    """Days until the battery reaches 'empty_at' %, at the rate it drains (drain_rate: each stretch
    on its battery, the long ones counting most, not the first hours after a charge), from its
    last reading. None without a clear downward trend (too few readings, a flat or rising battery),
    or while it's on USB power. A short time on USB (flashed over a cable, say) doesn't start the
    trend over: a few hours of readings that flip between two % can show any slope."""
    points = [r for r in readings if r.get("battery") is not None]
    if not points or on_usb(points[-1]):
        return None
    rate = drain_rate(points)
    if rate is None or rate["per_day"] < 0.02:  # flat, rising, or too slow to call
        return None
    if rate["days"] < FORECAST_MIN_DAYS:
        return None  # a few hours: one 1 % step in them can say anything (a month left, or a year)
    if rate["drop"] < FORECAST_MIN_DROP:
        return None  # one 1 % step (the reading is whole %): the rate is the step's timing, not the drain
    per_day = -rate["per_day"]
    latest = points[-1]["battery"]
    return {"days_left": max(0.0, (latest - empty_at) / -per_day), "per_day": per_day}


def _slope(points):
    """Least-squares slope of (time, value) points, per second, or None."""
    n = len(points)
    mean_t = sum(t for t, _ in points) / n
    mean_v = sum(v for _, v in points) / n
    spread = sum((t - mean_t) ** 2 for t, _ in points)
    return sum((t - mean_t) * (v - mean_v) for t, v in points) / spread if spread else None


def drain_rate(readings):
    """Battery % lost per day over these readings: {per_day, days, readings, drop (the % lost in
    the runs counted, all together)}, or None without
    enough of them. A jump between two readings splits them into runs: a rise of more than 2 %
    (charging), or a fall faster than 5 %/day plus 2 % (the reading drops when the charger is
    unplugged). Readings on USB power (newer firmware says) end a run, and don't count. Each run
    of 3 readings or more over 6 hours or more counts, weighted by its length. The first hours
    after a charge don't count (CHARGE_SETTLE_S)."""
    runs, run = [], []
    for r in _settled(readings):
        if r.get("battery") is None:
            continue
        if on_usb(r):
            runs.append(run)
            run = []
            continue
        point = (r["time"], r["battery"])
        if run and (point[1] > run[-1][1] + 2 or point[1] < run[-1][1] - 2 - 5 * (point[0] - run[-1][0]) / DAY):
            runs.append(run)
            run = []
        run.append(point)
    runs.append(run)
    weighted, span_total, used, drop = 0.0, 0.0, 0, 0.0
    for run in runs:
        span = run[-1][0] - run[0][0] if run else 0
        slope = _slope(run) if len(run) >= 3 and span >= 6 * 3600 else None
        if slope is not None:
            weighted += -slope * DAY * span
            span_total += span
            used += len(run)
            drop += max(r[1] for r in run) - min(r[1] for r in run)
    if not span_total:
        return None
    return {"per_day": weighted / span_total, "days": span_total / DAY, "readings": used, "drop": drop}


UPDATE_SETTLE_S = 2 * 3600  # readings this soon after an update are left out (the update itself draws power)


def image_periods(device, updates):
    """[(image_hash, version, start, end)]: which image the device ran when, from its successful
    updates (end None: still running). Before the first one, the image isn't known (hash None).
    Without any update, all of it is the image it runs now."""
    done = sorted((u for u in updates if u["result"] == "updated" and u["finished"]), key=lambda u: u["finished"])
    if not done:
        return [(device.get("image_hash") or None, device.get("image_version"), 0, None)]
    periods = [(None, None, 0, done[0]["finished"])]
    for i, update in enumerate(done):
        end = done[i + 1]["finished"] if i + 1 < len(done) else None
        periods.append((update["image_hash"], update["image_version"], update["finished"], end))
    return periods


def battery_drain(db, device, now=None, days=180):
    """The battery drain under each image the device ran: [{image_hash, version, start, end, rate}]."""
    now = now or time.time()
    readings = db.readings(device["device_id"], since=now - days * DAY)
    result = []
    for image_hash, version, start, end in image_periods(device, db.updates(device["device_id"], limit=500)):
        settle = start + UPDATE_SETTLE_S if start else 0
        part = [r for r in readings if r["time"] >= settle and (end is None or r["time"] < end)]
        if part:
            result.append({"image_hash": image_hash, "version": version, "start": part[0]["time"],
                           "end": end, "rate": drain_rate(part)})
    return result


def drain_by_image(db, inventory, now=None):
    """The fleet's battery drain per image: [{image_hash, version, release, devices: [{device_id,
    name, per_day}], median, days_full}], the image with the most devices first."""
    images = {i["hash"]: i for i in db.images()}
    release = db.release_image()
    groups = {}
    for device in inventory.devices():
        for period in battery_drain(db, device, now):
            if period["rate"] is None or not period["image_hash"]:
                continue
            group = groups.setdefault(period["image_hash"], {
                "image_hash": period["image_hash"],
                "version": period["version"] or images.get(period["image_hash"], {}).get("version") or "",
                "release": bool(release and release["hash"] == period["image_hash"]), "devices": []})
            group["devices"].append({"device_id": device["device_id"], **names(device),
                                     "per_day": period["rate"]["per_day"], "days": period["rate"]["days"]})
    for group in groups.values():
        rates = sorted(d["per_day"] for d in group["devices"])
        middle = len(rates) // 2
        group["median"] = rates[middle] if len(rates) % 2 else (rates[middle - 1] + rates[middle]) / 2
        group["days_full"] = 100 / group["median"] if group["median"] > 0.01 else None
    return sorted(groups.values(), key=lambda g: -len(g["devices"]))


def water_target(device, settings):
    """The soil moisture % under which the device's plant needs water, or None (not watched):
    its own target, else the default."""
    target = device.get("water_below")
    if target is None:
        target = settings.water_below_default
    return target or None


def needs_water(device, settings):
    target = water_target(device, settings)
    return target is not None and device.get("soil_moisture") is not None and device["soil_moisture"] < target


WATERING_RISE = 5        # % of soil moisture up between two readings: the plant was watered
SOON_DAYS = 3            # plants that will need water within this many days are listed as "soon"


def _soil_points(readings):
    return [(r["time"], r["soil_moisture"]) for r in readings if r.get("soil_moisture") is not None]


def water_forecast(readings, target, now=None):
    """When the soil will be under 'target' % at the rate it has dried since its last watering:
    {days (0: already), per_day, soil}, with days None when it isn't drying. None without a
    target, or without 3 readings over 6 hours since the last watering."""
    if not target:
        return None
    now = now or time.time()
    points = _soil_points(readings)
    start = 0
    for i in range(1, len(points)):
        if points[i][1] > points[i - 1][1] + WATERING_RISE:
            start = i            # watered: only the drying since counts
    run = points[start:]
    if len(run) < 3 or run[-1][0] - run[0][0] < 6 * 3600:
        return None
    per_day = -_slope(run) * DAY
    soil = run[-1][1]
    if soil < target:
        return {"days": 0, "per_day": per_day, "soil": soil}
    if per_day < 0.5:            # flat, or rising: no forecast
        return {"days": None, "per_day": per_day, "soil": soil}
    days = (soil - target) / per_day - (now - run[-1][0]) / DAY
    return {"days": max(0.0, days), "per_day": per_day, "soil": soil}


SECONDS = re.compile(r"\((\d+) s\)")


def pump_effect(readings, activity, window_s=3 * 3600):
    """How much the soil rose after the pump runs started from the app: {runs, rise (average %),
    seconds (their usual run time)}, or None without a measurable one."""
    points = _soil_points(readings)
    rises, durations = [], []
    for run in (a for a in activity if a["kind"] == "pump"):
        before = [v for t, v in points if t <= run["time"]]
        after = [v for t, v in points if run["time"] < t <= run["time"] + window_s]
        if before and after:
            rises.append(max(after) - before[-1])
            found = SECONDS.search(run.get("message", ""))
            if found:
                durations.append(int(found.group(1)))
    if not rises:
        return None
    return {"runs": len(rises), "rise": sum(rises) / len(rises),
            "seconds": max(set(durations), key=durations.count) if durations else None}


TANK_LOW = 20            # % of its tank left: time to refill it
NO_RISE = 2              # % of soil: a watering that raised it less didn't reach the plant
NO_RISE_RUNS = 2         # the last this many waterings, each
WET = 80                 # % of soil: from here a watering can't show much
EFFECT_WAIT_S = 3600     # a watering's effect is judged from this long after it
EFFECT_WINDOW_S = 3 * 3600


def pump_runs(activity):
    """[(time, seconds)] of the pump runs in activity rows (kind 'pump', "(N s)" in the message)."""
    runs = []
    for row in activity:
        found = SECONDS.search(row.get("message", "")) if row.get("kind") == "pump" else None
        if found:
            runs.append((row["time"], int(found.group(1))))
    return runs


USAGE_DAYS = 14          # the pump runs that tell how fast a tank empties: the last this many days


def water_per_day(device, recent_runs, flow, now=None):
    """How much water its pump moved a day lately (ml), from its runs of the last USAGE_DAYS (or
    since it was added, when later), or None: fewer than 2 runs, or under a day of them."""
    now = now or time.time()
    start = max(now - USAGE_DAYS * DAY, device.get("added") or 0)
    seconds = [s for t, s in recent_runs if t >= start]
    days = (now - start) / DAY
    if len(seconds) < 2 or days < 1:
        return None
    return sum(seconds) * flow / days


def tank_state(device, runs, settings, recent_runs=None, now=None):
    """Its water tank, from its pump runs since it was refilled: {size_ml, flow_ml_s, filled, runs,
    used_ml, left_ml, percent, low, per_day_ml, days_left}, or None when its size isn't set.
    'runs': [(time, seconds)] since the refill; 'recent_runs': those of the last USAGE_DAYS, for
    how fast it empties (per_day_ml, days_left: None when not known)."""
    size = device.get("tank_ml")
    if not size:
        return None
    flow = device.get("pump_ml_s") or settings.pump_flow_ml_s
    used = sum(seconds for _, seconds in runs) * flow
    left = max(0.0, size - used)
    percent = round(100 * left / size)
    per_day = water_per_day(device, recent_runs or [], flow, now)
    return {"size_ml": size, "flow_ml_s": flow, "filled": device.get("tank_filled"), "runs": len(runs),
            "used_ml": round(used), "left_ml": round(left), "percent": percent, "low": percent <= TANK_LOW,
            "per_day_ml": round(per_day) if per_day else None, "days_left": left / per_day if per_day else None}


def watering_missed(readings, runs, now=None):
    """Whether the last NO_RISE_RUNS waterings each raised the soil by less than NO_RISE % (from
    under WET %), judged EFFECT_WAIT_S after each: an empty tank, or the tube out of the pot.
    False while it can't be told (fewer runs, too recent, no readings around them)."""
    now = now or time.time()
    last = runs[-NO_RISE_RUNS:]
    if len(last) < NO_RISE_RUNS or now - last[-1][0] < EFFECT_WAIT_S:
        return False
    points = _soil_points(readings)
    for run_time, _ in last:
        before = [v for t, v in points if t <= run_time]
        after = [v for t, v in points if run_time < t <= run_time + EFFECT_WINDOW_S]
        if not before or not after or before[-1] >= WET or max(after) - before[-1] >= NO_RISE:
            return False
    return True


REPORT_DAYS = 30        # the watering report looks at this many days
RECENT_DAYS = 7         # its drying "now": the drying spells ending within this many days (before: the rest)
FASTER = 1.5            # drying this many times faster than before (and FASTER_BY %/day more) is worth saying
FASTER_BY = 2
WEAK_RUNS = 3           # pump runs measured, at least, before calling them weak


def _source(message):
    if message.startswith("Watered automatically"):
        return "automatic"
    if message.startswith("Pump run with its button"):
        return "button"
    return "app"


def watering_report(readings, pump_rows, now=None, days=REPORT_DAYS):
    """Does watering work? Over the last 'days': {days, waterings: {app, automatic, button, hand},
    rise: {median (% of soil a pump run raises it), runs (measured), seconds (their usual run
    time)} or None, drying: {now, before} (% a day, None when not known), flags: [{kind, text}]}.
    A run's rise: from the reading before it to the highest within EFFECT_WINDOW_S (or until the
    next watering), from under WET %. Drying: each spell between waterings of 3 readings over 6
    hours or more. Flags: 'weak' (its runs barely raise the soil), 'faster' (it dries much faster
    than it did)."""
    now = now or time.time()
    start = now - days * DAY
    points = [p for p in _soil_points(readings) if p[0] >= start]
    runs = [(row["time"], int(SECONDS.search(row["message"]).group(1)), _source(row["message"]))
            for row in pump_rows if row["time"] >= start and row.get("kind", "pump") == "pump" and SECONDS.search(row["message"])]
    run_times = sorted(t for t, _, _ in runs)
    # By hand: the soil jumping up with no pump run in the hours before
    hand = [t for (_, a), (t, b) in zip(points, points[1:])
            if b > a + WATERING_RISE and not any(0 <= t - r <= EFFECT_WINDOW_S for r in run_times)]
    counts = {"app": 0, "automatic": 0, "button": 0, "hand": len(hand)}
    for _, _, source in runs:
        counts[source] += 1
    # What each run did
    waterings = sorted(run_times + hand)
    rises, seconds = [], []
    for t, run_seconds, _ in runs:
        following = [w for w in waterings if w > t]
        end = min(t + EFFECT_WINDOW_S, following[0]) if following else t + EFFECT_WINDOW_S
        before = [v for pt, v in points if pt <= t]
        after = [v for pt, v in points if t < pt <= end]
        if before and after and before[-1] < WET:
            rises.append(max(after) - before[-1])
            seconds.append(run_seconds)
    rise = None
    if rises:
        ordered = sorted(rises)
        rise = {"median": ordered[len(ordered) // 2], "runs": len(rises), "seconds": max(set(seconds), key=seconds.count)}
    # How fast it dries, in each spell between waterings
    spells, edges = [], [start] + waterings + [now + 1]
    for a, b in zip(edges, edges[1:]):
        spell = [(t, v) for t, v in points if a < t < b]
        if spell:  # from its wettest: the water reaches the sensor over a while
            spell = spell[max(range(len(spell)), key=lambda i: (spell[i][1], -i)):]
        if len(spell) >= 3 and spell[-1][0] - spell[0][0] >= 6 * 3600:
            slope = _slope(spell)
            if slope is not None:
                spells.append((spell[-1][0], -slope * DAY))
    median = lambda values: sorted(values)[len(values) // 2] if values else None  # noqa: E731
    recent = median([rate for end, rate in spells if end >= now - RECENT_DAYS * DAY])
    before = median([rate for end, rate in spells if end < now - RECENT_DAYS * DAY])
    # Under half a % a day it isn't drying (a sensor out of the soil, a flat reading): nothing to say
    recent, before = [None if rate is None or rate < 0.5 else rate for rate in (recent, before)]
    flags = []
    if rise and rise["runs"] >= WEAK_RUNS and rise["median"] < NO_RISE:
        flags.append({"kind": "weak", "text": "Its pump runs, but barely raises the soil: is the tube blocked or out of "
                                              "the pot, the tank empty, or the sensor out of the soil?"})
    if recent is not None and before is not None and before > 0 and recent >= FASTER * before and recent - before >= FASTER_BY:
        flags.append({"kind": "faster", "text": f"It dries faster than it did ({recent:.1f} % a day, was {before:.1f}): "
                                                "warmer weather, a plant that grew, or roots that fill the pot?"})
    return {"days": days, "waterings": counts, "rise": rise, "drying": {"now": recent, "before": before}, "flags": flags}


def image_status(device, release):
    """'current', 'outdated' or 'unknown' (slots never read), compared with the release image."""
    if release is None:
        return "no-release"
    if not device.get("image_hash"):
        return "unknown"
    return "current" if device["image_hash"] == release["hash"] else "outdated"


def device_health(db, device, release, now=None, target=None, weather=None):
    """The image status, the battery forecast and the watering forecast ('target': the device's
    watering target; its water_target when it's described), with the coming days' weather when
    'weather' (weather.WeatherService) finds the plant's drying goes with it."""
    now = now or time.time()
    readings = db.readings(device["device_id"], since=now - FORECAST_WINDOW_DAYS * DAY)
    target = target if target is not None else device.get("water_target")
    return {"image_status": image_status(device, release), "battery_forecast": battery_forecast(readings),
            "water_forecast": with_weather(weather, device["device_id"], readings, water_forecast(readings, target, now), now)}


def with_weather(weather, device_id, readings, forecast, now):
    return weather.adjust(device_id, readings, forecast, now) if weather is not None else forecast


def weak_links(topology):
    """The boards' and routers' weakest links in the last network reading."""
    if not topology:
        return []
    nodes = {n["id"]: n for n in topology["nodes"]}
    result = []
    for link in topology["links"]:
        margin, quality = link.get("link_margin"), link.get("link_quality_in")
        weak = (margin is not None and margin < WEAK_MARGIN_DB) or \
            (margin is None and quality is not None and quality <= 1)
        if weak:
            a, b = nodes.get(link["a"], {}), nodes.get(link["b"], {})
            label = lambda n: n.get("name") or (n.get("rloc16_hex") or "?")  # noqa: E731
            result.append({"from": label(a), "to": label(b), "kind": link["kind"], "link_margin": margin,
                           "link_quality": quality, "average_rssi": link.get("average_rssi"),
                           "device_id": a.get("device_id") or b.get("device_id")})
    result.sort(key=lambda w: (w["link_margin"] if w["link_margin"] is not None else (w["link_quality"] or 0) * 10))
    return result


def trends(db, inventory, days=7, now=None):
    """Per day over the last 'days' (oldest first), for the dashboard's tiles: how many boards
    reported, needed water (soil under their target), had a low battery, and had a weak link."""
    now = now or time.time()
    start = now - days * DAY
    targets = {d["device_id"]: d["water_target"] for d in inventory.devices()}
    day = lambda t: min(days - 1, int((t - start) // DAY))  # noqa: E731
    reported = [set() for _ in range(days)]
    dry = [set() for _ in range(days)]
    low = [set() for _ in range(days)]
    weak = [set() for _ in range(days)]
    for r in db.all_readings(start):
        i = day(r["time"])
        reported[i].add(r["device_id"])
        target = targets.get(r["device_id"])
        if target and r["soil_moisture"] is not None and r["soil_moisture"] < target:
            dry[i].add(r["device_id"])
        if r["battery"] is not None and r["battery"] <= LOW_BATTERY and not on_usb(r):
            low[i].add(r["device_id"])
    for s in db.all_link_samples(start):
        margin, quality = s["link_margin"], s["link_quality"]
        if (margin is not None and margin < WEAK_MARGIN_DB) or (margin is None and quality is not None and quality <= 1):
            weak[day(s["time"])].add(s["device_id"])
    count = lambda sets: [len(x) for x in sets]  # noqa: E731
    return {"online": count(reported), "needs_water": count(dry), "low_battery": count(low), "weak_links": count(weak)}


def wall(db, inventory, now=None, weather=None):
    """The wall display: every plant with its photo, soil, target, forecasts and battery, and its
    care tasks; the ones that need water first, then the soonest to."""
    now = now or time.time()
    plants = []
    care = {}
    for task in db.care_tasks():
        care.setdefault(task["device_id"], []).append(task)
    for device in inventory.devices():
        readings = db.readings(device["device_id"], since=now - FORECAST_WINDOW_DAYS * DAY)
        plants.append({"device_id": device["device_id"], **names(device),
                       "plant": device["plant"], "location": device["location"], "photo": device["photo"],
                       "soil_moisture": device["soil_moisture"], "water_target": device["water_target"],
                       "needs_water": device["needs_water"], "battery": device["battery"], "power": device["power"], "online": device["online"],
                       "last_seen": device["last_seen"], "tank": device.get("tank"),
                       "watering_missed": device.get("watering_missed", False),
                       "waters_itself": waters_itself(device), "care": care.get(device["device_id"], []),
                       "water_forecast": with_weather(weather, device["device_id"], readings,
                                                      water_forecast(readings, device["water_target"], now), now),
                       "battery_forecast": battery_forecast(readings)})
    soon = lambda p: (p["water_forecast"] or {}).get("days")  # noqa: E731
    plants.sort(key=lambda p: (not p["needs_water"], soon(p) is None, soon(p) or 0, p["name"].lower()))
    return plants


def waters_itself(device):
    return bool((device.get("watering_rule") or {}).get("on")) and bool(device.get("water_target"))


def away_check(db, inventory, until, now=None):
    """What would go wrong before 'until' (a time), for a trip: every plant with its problems,
    [{device_id, name, board, plant, location, problems: [{kind, text, when}]}]. 'when': when it
    happens (None: now, or not known). The kinds: offline, water (no one to water it), tank (it
    waters itself: its tank runs out), battery."""
    now = now or time.time()
    result = []
    for device in inventory.devices():
        readings = db.readings(device["device_id"], since=now - FORECAST_WINDOW_DAYS * DAY)
        problems = []

        def add(kind, text, when=None):
            problems.append({"kind": kind, "text": text, "when": when})

        if not device["online"]:
            add("offline", "it isn't answering now, so the app can't look after it")
        tank = device.get("tank")
        if waters_itself(device):
            if tank is None:
                add("tank", "it waters itself, but its tank isn't tracked: check it holds enough")
            elif tank["days_left"] is not None and now + tank["days_left"] * DAY < until:
                add("tank", f"its tank runs out ({tank['left_ml']} ml left, it uses about {tank['per_day_ml']} ml a day)",
                    now + tank["days_left"] * DAY)
            elif tank["days_left"] is None and tank["low"]:
                add("tank", f"its tank is low ({tank['left_ml']} ml left)")
            elif tank["days_left"] is None:
                add("tank", "how fast its tank empties isn't known yet: check it holds enough")
        elif device["needs_water"]:
            add("water", "it needs water now, and nothing waters it")
        else:
            forecast = water_forecast(readings, device["water_target"], now)
            if forecast and forecast["days"] is not None and now + forecast["days"] * DAY < until:
                add("water", "it will need water, and nothing waters it", now + forecast["days"] * DAY)
        if not on_usb(device):
            battery = battery_forecast(readings)
            if device["battery"] is not None and device["battery"] <= LOW_BATTERY:
                add("battery", f"its battery is low ({device['battery']} %)")
            elif battery and now + battery["days_left"] * DAY < until:
                add("battery", "its battery runs out", now + battery["days_left"] * DAY)
        result.append({"device_id": device["device_id"], **names(device), "plant": device["plant"],
                       "location": device["location"], "problems": problems})
    result.sort(key=lambda p: (not p["problems"], p["name"].lower()))
    return result


# Restarts that are a problem (application/src/diag.c: the watchdog, a CPU lockup, a crash)
BAD_RESTART = ("watchdog", "lockup", "crash")


def restarts(db, names, days=7):
    """The boards that restarted in the last 'days', most first: {device_id, name, count, bad, last}."""
    now = time.time()
    by_device = {}
    for row in db.activity_kind_between("restart", now - days * 86400, now + 1):
        entry = by_device.setdefault(row["device_id"], {"device_id": row["device_id"], "count": 0, "bad": 0,
                                                        "name": names.get(row["device_id"], row["device_id"])})
        entry["count"] += 1
        entry["bad"] += any(word in row["message"] for word in BAD_RESTART)
        entry["last"] = {"time": row["time"], "message": row["message"]}
    return sorted(by_device.values(), key=lambda e: (-e["bad"], -e["count"]))


def _version(text):
    """'1.1.346+0' or '1.0.339': (1, 1, 346), for comparing; () when it isn't one."""
    parts = re.findall(r"\d+", (text or "").split("+")[0])[:3]
    return tuple(int(p) for p in parts)


def fleet_image(db):
    """The image the fleet should run: the release image when one is marked (Images), otherwise
    the newest battery build (the boards' variant, not a debug one) whose image is still in the
    library: the image with {"source": "release"} or {"source": "build", "build": the build},
    or None."""
    release = db.release_image()
    if release is not None:
        return {**release, "source": "release", "build": None}
    build = next((b for b in db.builds(limit=50) if b["result"] == "done" and b["variant"] == "battery"
                  and b["image_hash"] and db.image(b["image_hash"]) is not None), None)
    if build is None:
        return None
    return {**db.image(build["image_hash"]), "source": "build", "build": build}


def newest_build(db, devices):
    """The image the fleet should run (fleet_image) and the boards not running it yet:
    {source, build_id, profile, image_hash, version, built, boards: [{device_id, name,
    image_version}], total}, or None when every board runs it (or there's none). A board on a
    newer version (flashed from elsewhere) doesn't count, nor one without an address (over the
    air: no way to reach it)."""
    image = fleet_image(db)
    if image is None:
        return None
    version = _version(image["version"])
    reachable = [d for d in devices if d.get("address")]
    behind = [d for d in reachable if d.get("image_hash") != image["hash"]
              and not (version and _version(d.get("image_version")) > version)]
    if not behind:
        return None
    build = image["build"] or {}
    return {"source": image["source"], "build_id": build.get("id"), "profile": build.get("profile", ""),
            "image_hash": image["hash"], "version": image["version"],
            "built": build.get("finished") or build.get("started") or image.get("added"),
            "boards": [{"device_id": d["device_id"], "name": display_name(d), "image_version": d.get("image_version") or ""}
                       for d in sorted(behind, key=display_name)],
            "total": len(reachable)}


def dashboard(db, inventory, topology, weather=None):
    devices = inventory.devices()
    release = db.release_image()
    images = {i["hash"]: i for i in db.images()}
    by_image = {}
    outdated, unknown, low, offline, dry, soon = [], [], [], [], [], []
    names_of = {d["device_id"]: display_name(d) for d in devices}
    for device in devices:
        health = device_health(db, device, release, weather=weather)
        entry = {"device_id": device["device_id"], **names(device),
                 "battery": device["battery"], "last_seen": device["last_seen"], "online": device["online"],
                 "image_version": device["image_version"], "image_hash": device["image_hash"],
                 "battery_forecast": health["battery_forecast"], "tags": device["tags"], "plant": device["plant"],
                 "photo": device["photo"], "soil_moisture": device["soil_moisture"],
                 "water_target": device["water_target"], "water_forecast": health["water_forecast"]}
        key = device["image_hash"] or ""
        group = by_image.setdefault(key, {"image_hash": key, "version": device["image_version"],
                                          "notes": images.get(key, {}).get("notes", ""), "count": 0,
                                          "release": bool(release and key == release["hash"])})
        group["count"] += 1
        if health["image_status"] == "outdated":
            outdated.append(entry)
        elif health["image_status"] == "unknown":
            unknown.append(entry)
        forecast = health["battery_forecast"]
        if not on_usb(device) and ((device["battery"] is not None and device["battery"] <= LOW_BATTERY) or
                                   (forecast and forecast["days_left"] < 30)):
            low.append(entry)
        if not device["online"]:
            offline.append(entry)
        if device["needs_water"]:
            dry.append(entry)
        elif (health["water_forecast"] or {}).get("days") is not None and health["water_forecast"]["days"] <= SOON_DAYS:
            soon.append(entry)
    dry.sort(key=lambda e: e["soil_moisture"] - e["water_target"])  # the driest first
    low.sort(key=lambda e: (e["battery_forecast"] or {}).get("days_left", e["battery"] or 0))
    soon.sort(key=lambda e: e["water_forecast"]["days"])
    return {
        "counts": {"devices": len(devices), "online": sum(1 for d in devices if d["online"]),
                   "outdated": len(outdated), "unknown": len(unknown), "low_battery": len(low),
                   "needs_water": len(dry)},
        "release": release,
        "firmware": sorted(by_image.values(), key=lambda g: -g["count"]),
        "outdated": outdated,
        "unknown": unknown,
        "low_battery": low,
        "offline": offline,
        "needs_water": dry,
        "water_soon": soon,
        "weak_links": weak_links(topology)[:10],
        "recent_updates": [{**u, "name": names_of.get(u["device_id"], u["device_id"])} for u in db.updates(limit=8)],
        "restarts": restarts(db, names_of),
        "network_read": topology.get("fetched") if topology else None,
        "trends": trends(db, inventory),
    }


# ---------------------------------------------------------------- every board on one chart

GRAPH_METRICS = ("soil_moisture", "battery", "air_humidity", "temperature", "link_margin", "parent_rssi")
GRAPH_POINTS = 400  # per board, at most: longer histories are averaged into this many points


def downsample(points, limit=GRAPH_POINTS):
    """[(t, v)] averaged into at most 'limit' points, by equal time slices."""
    if len(points) <= limit:
        return points
    t0, t1 = points[0][0], points[-1][0]
    width = (t1 - t0) / limit or 1
    buckets = {}
    for t, v in points:
        buckets.setdefault(min(int((t - t0) / width), limit - 1), []).append((t, v))
    return [(sum(t for t, _ in b) / len(b), round(sum(v for _, v in b) / len(b), 1))
            for _, b in sorted(buckets.items())]


def graph(db, inventory, metric, days, device_ids=None):
    """One metric for every board (or the given ones): [{device_id, name, plant, points: [[t, v]]}]."""
    if metric not in GRAPH_METRICS:
        raise ValueError(f"unknown metric {metric}")
    since = time.time() - days * DAY
    result = []
    for device in inventory.devices():
        if device_ids and device["device_id"] not in device_ids:
            continue
        if metric in ("link_margin", "parent_rssi"):
            key = "link_margin" if metric == "link_margin" else "average_rssi"
            rows = db.link_samples(device["device_id"], since)
            points = [(r["time"], r[key]) for r in rows if r[key] is not None]
        else:
            points = [(r["time"], r[metric]) for r in db.readings(device["device_id"], since) if r[metric] is not None]
        result.append({"device_id": device["device_id"], **names(device),
                       "plant": device["plant"], "tags": device["tags"],
                       "points": [list(p) for p in downsample(points)]})
    return result


def fleet_health(db, inventory):
    """A row per board for the devices list's health view: restarts this week, its name's
    registration, its signal, its battery drain under the image it runs, its firmware."""
    now = time.time()
    release = db.release_image()
    this_week = {r["device_id"]: r for r in restarts(db, {}, days=7)}
    rows = []
    for device in inventory.devices():
        periods = [p for p in battery_drain(db, device, now) if p["rate"]]
        current = periods[-1] if periods else None
        week = this_week.get(device["device_id"], {})
        rows.append({"device_id": device["device_id"], "restarts": week.get("count", 0), "bad_restarts": week.get("bad", 0),
                     "drain_per_day": current["rate"]["per_day"] if current else None,
                     "image_status": image_status(device, release)})
    return rows
