"""How well each board's link really works, over the last day and week, for the network map's
lenses and a board's details: the app's own reads of it (every refresh, every 15 minutes: did it
answer, and how many of the requests had to be sent again, both ways of its link), and its radio's
own counters ('diag': frames sent, sent again, given up on, not sent for a busy channel). From what
the app keeps as it goes: nothing here asks a board for anything.

Not its samples: a board pushes only the ones that changed enough, the app fetches the others at
its next read, so a sample that came late says nothing about its link.

And a change marked (a board moved, a new antenna, a router added: compare()): its link, or every
board's, on equal stretches before and after it, measure by measure, better, worse or the same."""

from statistics import median

from .naming import display_name

DAY = 86400
WINDOWS = {"day": DAY, "week": 7 * DAY}
RADIO_KEYS = ("tx", "retry", "tx_fail", "cca", "attach")
READ_KEYS = ("reads", "answered", "requests", "resends")

# A marker (a change made: a board moved, a new antenna, a router added) is judged on equal
# stretches before and after it: as long as it's been since, up to a week each side, from 6 hours.
MIN_AFTER_S = 6 * 3600
MAX_SIDE_S = 7 * DAY
MIN_SAMPLES = 3     # link samples or pings on a side, to say anything about them
MIN_READS = 4       # the app's reads on a side
MIN_FRAMES = 200    # its radio's frames on a side
# (key, label, unit, which way is better: 1 higher, -1 lower, the least change that counts, and as a
# share of the value before; None: any)
METRICS = [
    ("margin_db", "signal to its parent", "dB", 1, 3, None),
    ("reads_answered_pct", "reads answered", "%", 1, 2, None),
    ("requests_resent_pct", "requests sent again", "%", -1, 3, None),
    ("radio_resent_pct", "radio frames sent again", "%", -1, 3, 0.25),
    ("radio_failed_pct", "radio frames given up on", "%", -1, 0.5, None),
    ("parent_changes_per_day", "parent changes a day", "", -1, 0.5, None),
    ("ping_ms", "ping round trip", "ms", -1, 30, 0.25),
]


def reads(db, now):
    """{device_id: {day: {reads, answered, requests, resends}, week: ...}}: the app's reads of it in
    each window (None in a window without any)."""
    found = {}
    for window, seconds in WINDOWS.items():
        for device_id, totals in db.read_totals(now - seconds).items():
            found.setdefault(device_id, dict.fromkeys(WINDOWS))[window] = {k: int(totals[k] or 0) for k in READ_KEYS}
    return found


def _sums(rows, start, end=None):
    """What a board's radio counted from 'start' on (until 'end'), from its counters as read
    (oldest first): each step's growth; across a restart (another boot count, or counters lower
    than before), what it counted since. The reading before 'start', if any, is where it starts
    from. None without two readings to compare."""
    before = [r for r in rows if r["time"] < start]
    inside = [r for r in rows if start <= r["time"] and (end is None or r["time"] < end)]
    previous = before[-1] if before else (inside.pop(0) if inside else None)
    if previous is None or not inside:
        return None
    sums = dict.fromkeys(RADIO_KEYS, 0)
    first = previous["time"]
    for row in inside:
        restarted = row["boots"] != previous["boots"] or any(row[k] < previous[k] for k in RADIO_KEYS)
        for key in RADIO_KEYS:
            sums[key] += row[key] if restarted else row[key] - previous[key]
        previous = row
    sums["hours"] = round((previous["time"] - first) / 3600, 1)
    return sums


def radio(db, now):
    """{device_id: {day: {tx, retry, tx_fail, cca, attach, hours} or None, week: ...}}: what its
    radio counted in each window ('hours': how much of it the readings cover)."""
    rows = db.radio_samples(now - WINDOWS["week"] - DAY)  # and the reading before the week, to start from
    by_device = {}
    for row in rows:
        by_device.setdefault(row["device_id"], []).append(row)
    return {device_id: {window: _sums(samples, now - seconds) for window, seconds in WINDOWS.items()}
            for device_id, samples in by_device.items()}


def board_links(db, now):
    """Both, per board: {device_id: {reads: ..., radio: ...}}."""
    found = {}
    for device_id, totals in reads(db, now).items():
        found.setdefault(device_id, {})["reads"] = totals
    for device_id, sums in radio(db, now).items():
        found.setdefault(device_id, {})["radio"] = sums
    return found


# ------------------------------------------------------------------ before and after a change

def _pct(part, whole):
    return round(100 * part / whole, 1)


def _whole(value):
    """13 rather than 13.0 (a median of whole numbers); 13.5 stays."""
    return int(value) if value == int(value) else value


def _side(db, start, end):
    """What each board's link did from 'start' until 'end': {device_id: {metric key: value, or None
    when there's too little to say}}: its signal to its parent (the network readings' median margin),
    the app's reads it answered and the requests sent again, its radio's frames sent again and given
    up on, its parent changes a day (while it was in the network readings), its pings' median."""
    margins, pings, changes, seen = {}, {}, {}, set()
    for sample in db.all_link_samples(start):
        if sample["time"] < end:
            seen.add(sample["device_id"])
            if sample["link_margin"] is not None:
                margins.setdefault(sample["device_id"], []).append(sample["link_margin"])
    for ping in db.round_trips(start):
        if ping["time"] < end and ping["ms"] is not None:
            pings.setdefault(ping["device_id"], []).append(ping["ms"])
    for event in db.network_events_between(start, end):
        if "parent changed" in event["message"]:
            changes[event["device_id"]] = changes.get(event["device_id"], 0) + 1
    totals = db.read_totals(start, end)
    counters = {}
    for row in db.radio_samples(start - DAY):  # and the reading before 'start', to start from
        counters.setdefault(row["device_id"], []).append(row)
    days = (end - start) / DAY
    found = {}
    for device_id in seen | set(totals) | set(counters) | set(pings) | set(changes):
        read = totals.get(device_id)
        read = read if read and read["reads"] >= MIN_READS else None
        sums = _sums(counters.get(device_id, []), start, end)
        sums = sums if sums and sums["tx"] >= MIN_FRAMES else None
        margin, ping = margins.get(device_id, []), pings.get(device_id, [])
        found[device_id] = {
            "margin_db": _whole(round(median(margin), 1)) if len(margin) >= MIN_SAMPLES else None,
            "reads_answered_pct": _pct(read["answered"], read["reads"]) if read else None,
            "requests_resent_pct": _pct(read["resends"], read["requests"]) if read and read["requests"] else None,
            "radio_resent_pct": _pct(sums["retry"], sums["tx"]) if sums else None,
            "radio_failed_pct": _pct(sums["tx_fail"], sums["tx"]) if sums else None,
            "parent_changes_per_day": round(changes.get(device_id, 0) / days, 2) if device_id in seen else None,
            "ping_ms": round(median(ping)) if len(ping) >= MIN_SAMPLES else None,
        }
    return found


def _verdict(before, after, better, least, share):
    """better, worse or same (a change smaller than 'least', or than 'share' of the value before);
    None when a side has too little to say."""
    if before is None or after is None:
        return None
    change = after - before
    if abs(change) < least or (share is not None and abs(change) < share * abs(before)):
        return "same"
    return "better" if change * better > 0 else "worse"


def compare(db, marker, now):
    """A marker with its board's link (or every board's, for the whole network) before and after it:
    {id, time, device_id, text, created, actor, status: too_early (ready_at) or compared (side_h: the
    hours on each side; better, worse: how many measures went which way), boards: [{device_id, name,
    metrics: [{key, label, unit, before, after, verdict}]}]}."""
    found = {key: marker[key] for key in ("id", "time", "device_id", "text", "created", "actor")}
    when = marker["time"]
    if now - when < MIN_AFTER_S:
        return {**found, "status": "too_early", "ready_at": when + MIN_AFTER_S, "boards": []}
    side = min(MAX_SIDE_S, now - when)
    before, after = _side(db, when - side, when), _side(db, when, when + side)
    devices = {d["device_id"]: d for d in db.devices()}
    ids = [marker["device_id"]] if marker["device_id"] else sorted(devices, key=lambda i: display_name(devices[i]).lower())
    boards = []
    for device_id in ids:
        was, now_ = before.get(device_id, {}), after.get(device_id, {})
        metrics = [{"key": key, "label": label, "unit": unit, "before": was.get(key), "after": now_.get(key),
                    "verdict": _verdict(was.get(key), now_.get(key), better, least, share)}
                   for key, label, unit, better, least, share in METRICS
                   if was.get(key) is not None or now_.get(key) is not None]
        boards.append({"device_id": device_id, "name": display_name(devices.get(device_id)) or device_id, "metrics": metrics})
    verdicts = [m["verdict"] for board in boards for m in board["metrics"]]
    return {**found, "status": "compared", "side_h": round(side / 3600, 1), "better": verdicts.count("better"),
            "worse": verdicts.count("worse"), "boards": boards}
