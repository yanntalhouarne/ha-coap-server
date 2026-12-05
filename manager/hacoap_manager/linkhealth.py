"""How well each board's link really works, over the last day and week, for the network map's
lenses and a board's details: the app's own reads of it (every refresh, every 15 minutes: did it
answer, and how many of the requests had to be sent again, both ways of its link), and its radio's
own counters ('diag': frames sent, sent again, given up on, not sent for a busy channel). From what
the app keeps as it goes: nothing here asks a board for anything.

Not its samples: a board pushes only the ones that changed enough, the app fetches the others at
its next read, so a sample that came late says nothing about its link."""

DAY = 86400
WINDOWS = {"day": DAY, "week": 7 * DAY}
RADIO_KEYS = ("tx", "retry", "tx_fail", "cca", "attach")
READ_KEYS = ("reads", "answered", "requests", "resends")


def reads(db, now):
    """{device_id: {day: {reads, answered, requests, resends}, week: ...}}: the app's reads of it in
    each window (None in a window without any)."""
    found = {}
    for window, seconds in WINDOWS.items():
        for device_id, totals in db.read_totals(now - seconds).items():
            found.setdefault(device_id, dict.fromkeys(WINDOWS))[window] = {k: int(totals[k] or 0) for k in READ_KEYS}
    return found


def _sums(rows, start):
    """What a board's radio counted from 'start' on, from its counters as read (oldest first):
    each step's growth; across a restart (another boot count, or counters lower than before),
    what it counted since. The reading before 'start', if any, is where it starts from. None
    without two readings to compare."""
    before = [r for r in rows if r["time"] < start]
    inside = [r for r in rows if r["time"] >= start]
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
