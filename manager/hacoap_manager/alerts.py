"""Alerts: a device that stopped answering, a low battery, a plant that needs water, a failed
update, a board that crashed (or was restarted by its watchdog), the border router down (or its
radio unplugged, or off the Thread network), every board silent at once, a board whose link
stays weak for hours, one that keeps changing routers, one that answers but stopped sampling, a sensor
that doesn't measure (its battery at 0 % while it runs, its soil stuck at 0 or 100 %), and a router
boards went through that went away (unplugged, or its PC asleep), and firmware the boards should run
that some don't yet. They're raised when
the condition starts and cleared when it ends (or dismissed), and each new one is sent to the
page, which can show it as a browser notification.

Messages are stored with a {name} placeholder, filled in with the device's name when read, so
an alert follows a rename."""

import time

from . import coap, fleet
from .naming import display_name
from .inventory import reset_text
from .network import change_reasons

NAME = "{name}"

# Alerts about something that happened, rather than a state: they stay until dismissed (a failed
# update also until a later one of that board succeeds, or it's flashed over SWD).
EVENTS = ("update", "restart")
SNOOZE_S = 24 * 3600  # a snoozed alert comes back after this, if it still applies

WEAK_HOURS = 3        # a board's link weak in every network reading of the last this many hours: an alert...
WEAK_READINGS = 3     # ...from this many readings
SWITCHES = 3          # a board that changed routers this many times in the last day: an alert
SWITCH_HOURS = 24
NOT_SAMPLING_S = 2 * 3600  # a board that answers but took no sample for this long: an alert
FLASH_QUIET_S = 30 * 60  # a board's restarts this soon after it was flashed over SWD aren't alerts
STUCK_HOURS = 12      # a sensor whose readings sat at the end of its scale this long...
STUCK_READINGS = 12   # ...in this many readings or more: it isn't measuring

# The sensors a board says it couldn't read ('diag' failed, newer firmware): what that leaves unknown
FAILED_SENSORS = ((coap.SENSOR_FUEL_GAUGE, "fuel gauge", "battery level"), (coap.SENSOR_SOIL, "soil sensor", "soil moisture"),
                  (coap.SENSOR_AIR, "air sensor", "air humidity and temperature"))


def failed_sensors(device):
    """[(sensor, what it leaves unknown)] the board couldn't read at its last sample, while it answers."""
    failed = device.get("sensors_failed") or 0
    return [(name, what) for bit, name, what in FAILED_SENSORS if failed & bit] if device.get("online") else []


def _and(words):
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def stuck_sensors(readings):
    """Which of a board's sensors don't measure, from its readings of the last STUCK_HOURS (STUCK_READINGS
    or more): {"battery": True} when its battery read 0 % in every one while it ran on its battery (a
    flat battery stops the board long before that), {"soil": value} when its soil read the same 0 or
    100 % in every one (a sensor unplugged, or out of the soil: real soil moves a little)."""
    if len(readings) < STUCK_READINGS:
        return {}
    found = {}
    if all(r["battery"] == 0 and r.get("power", "battery") in ("battery", "") for r in readings):
        found["battery"] = True
    soils = {r["soil_moisture"] for r in readings}
    if len(soils) == 1 and soils <= {0, 100}:
        found["soil"] = soils.pop()
    return found


# A short title per alert, from its key (or kind), and how bad it is: bad (something stopped working),
# warn (something to do soon), info (good to know). The message has the details.
TITLES = (
    ("offline:", "{name} isn't answering", "bad"),
    ("battery:", "{name}'s battery is low", "bad"),
    ("dry:", "{name} needs water", "warn"),
    ("tank:", "{name}'s water tank is low", "warn"),
    ("missed:", "{name}'s waterings didn't raise its soil", "warn"),
    ("weak-link:", "{name}'s link is weak", "warn"),
    ("one-sided:", "{name} hears its router badly", "warn"),
    ("switching:", "{name} keeps changing routers", "warn"),
    ("sampling:", "{name} stopped sampling", "warn"),
    ("gauge:", "{name}'s battery isn't measured", "bad"),
    ("sensor-failed:", "{name} couldn't read a sensor", "warn"),
    ("soil-stuck:", "{name}'s soil sensor doesn't measure", "warn"),
    ("srp-dup:", "{name} can't register its name", "warn"),
    ("router-gone:", "A router went away", "warn"),
    ("network:silent", "No board answers", "bad"),
    ("firmware:", "New firmware for the boards", "info"),
    ("update:", "{name}'s update failed", "bad"),
    ("restart:", "{name} restarted", "warn"),
    ("backup-copy", "The backup couldn't be copied", "warn"),
)
KIND_TITLES = {"border-router": ("The border router has a problem", "bad"), "network": ("The network has a problem", "warn")}


def title_for(alert, name):
    """(title, level) of an alert, for the page, Home Assistant and phone notifications."""
    key = alert.get("key") or ""
    for prefix, title, level in TITLES:
        if key.startswith(prefix):
            return title.format(name=name), level
    title, level = KIND_TITLES.get(alert.get("kind"), ("Something needs a look", "warn"))
    return title, level


def _nth(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def weak_link(samples):
    """Whether every one of these link samples (WEAK_READINGS or more) is weak: a link margin
    under fleet.WEAK_MARGIN_DB, else (none measured) a link quality of 1 or less. Samples with
    neither don't tell: not weak."""
    if len(samples) < WEAK_READINGS:
        return False
    for sample in samples:
        margin, quality = sample.get("link_margin"), sample.get("link_quality")
        if margin is not None:
            if margin >= fleet.WEAK_MARGIN_DB:
                return False
        elif quality is None or quality > 1:
            return False
    return True


class AlertService:
    def __init__(self, db, inventory, settings, events):
        self.db = db
        self.inventory = inventory
        self.settings = settings
        self.events = events
        self.border_router = {}  # its problems now ({key: message}), as check_border_router() last found
        self.problems = {}       # other problems the app found: {key: (kind, message)} (a backup copy that failed)
        self._seen_once = {}     # problems found once: an alert only if they're still there next time
        self.network = None      # the NetworkService: its routers that went away

    def set_problem(self, key, problem):
        """A problem found elsewhere: (kind, message), or None once it's gone."""
        if problem is None:
            changed = self.problems.pop(key, None) is not None
        else:
            changed = self.problems.get(key) != problem
            self.problems[key] = problem
        if changed:
            self.scan()

    def check_border_router(self, problems):
        """The border router's problems now (BorderRouterService.health(), every minute). One is an
        alert from the second check in a row that finds it: a restart doesn't raise any."""
        confirmed = {key: message for key, message in problems.items() if key in self._seen_once}
        self._seen_once = dict(problems)
        if confirmed != self.border_router:
            self.border_router = confirmed
            self.scan()

    def forget_border_router(self, prefix):
        """Drops the border router's problems whose key starts with 'prefix' (fixed just now), its
        others kept."""
        self.border_router = {k: v for k, v in self.border_router.items() if not k.startswith(prefix)}
        self._seen_once = {k: v for k, v in self._seen_once.items() if not k.startswith(prefix)}
        self.scan()

    def conditions(self):
        """What's wrong now: {key: (kind, device_id, message)}."""
        found = {}
        devices = self.inventory.devices()
        ids = {d["device_id"] for d in devices}
        for key, message in self.border_router.items():
            host = key[len("srp-dup:"):] if key.startswith("srp-dup:") else None
            device_id = host[len("ha-coap-"):] if host and host.startswith("ha-coap-") else ""
            if host and device_id in ids:
                # About one board: on its page, by its name
                found[key] = ("network", device_id, f"{NAME} can't register its name ({host}): the border router holds it "
                                                    f"for the key the board had before (its settings were erased). It "
                                                    f"answers at its address meanwhile, but can't be found by name. "
                                                    f"Restart the border router's name registry (the button): every "
                                                    f"board registers its name again within a minute")
            else:
                found[key] = ("border-router", "", message)
        for key, (kind, message) in self.problems.items():
            found[key] = (kind, "", message)
        # Every board silent together: the network, not the boards (a single board's is its own alert)
        known = [d for d in devices if d["address"] and d["last_seen"] is not None]
        if self.inventory.refreshed and len(known) >= 2 and not any(d["online"] for d in known):
            found["network:silent"] = ("network", "", f"None of the {len(known)} boards answer: the border router "
                                                      f"or the Thread network is probably down")
        for node_id, router in (self.network.routers_gone() if self.network else {}).items():
            names = router["names"]
            who = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
            often = f" It's the {_nth(router['times_this_week'])} time this week." if router.get("times_this_week", 0) > 1 else ""
            found[f"router-gone:{node_id}"] = ("network", "", f"{router['label'].capitalize()} went away: {who} went "
                                                              f"through it. Is it unplugged, or is its computer asleep?{often}")
        now = time.time()
        switches = {}
        events = self.db.network_events_between(now - SWITCH_HOURS * 3600, now + 1)
        explained = change_reasons(self.db, events)   # after an update, a restart, a router gone: not the board's link
        for event in events:
            if "parent changed" in event["message"] and event["id"] not in explained:
                switches[event["device_id"]] = switches.get(event["device_id"], 0) + 1
        for device in devices:
            device_id = device["device_id"]
            if weak_link(self.db.link_samples(device_id, now - WEAK_HOURS * 3600)):
                found[f"weak-link:{device_id}"] = ("network", device_id,
                                                   f"{NAME}'s link to its router has been weak for {WEAK_HOURS} hours: "
                                                   f"move it closer to a router, or add a router between them")
            one_sided = device.get("one_sided")
            if one_sided and device["online"]:
                found[f"one-sided:{device_id}"] = ("network", device_id, self._one_sided_text(one_sided))
            last_sample = device.get("last_sample")
            if device["online"] and last_sample and now - last_sample > NOT_SAMPLING_S:
                # Its readings are its last sample's, over and over (the Boot probe firmware of Nov 2026
                # left boards sampling every 5.6 hours)
                found[f"sampling:{device_id}"] = ("sampling", device_id,
                                                  f"{NAME} answers but hasn't taken a sample for over "
                                                  f"{NOT_SAMPLING_S // 3600} hours: its readings don't change. Is its "
                                                  f"sampling period too long (its page, Settings on the board)?")
            if switches.get(device_id, 0) >= SWITCHES:
                found[f"switching:{device_id}"] = ("network", device_id,
                                                   f"{NAME} changed routers {switches[device_id]} times in a day: it's "
                                                   f"probably on the edge between two (it costs battery)")
            # Only once the app has asked every device: at start, the last answers are old.
            if self.inventory.refreshed and not device["online"] and device["last_seen"] is not None:
                found[f"offline:{device_id}"] = ("offline", device_id, f"{NAME} stopped answering")
            stuck = stuck_sensors(self.db.readings(device_id, now - STUCK_HOURS * 3600))
            if stuck.get("battery"):
                # Instead of a low battery: it isn't low, it isn't measured
                found[f"gauge:{device_id}"] = ("sensor", device_id,
                                               f"{NAME}'s battery has read 0 % for {STUCK_HOURS} hours while it kept "
                                               f"running: its battery level isn't measured, so nothing can warn "
                                               f"you before it runs flat. Is its battery wire loose?")
            failed = failed_sensors(device)
            if failed:
                # Said by the board itself (newer firmware): no need to wait for readings that don't move
                found[f"sensor-failed:{device_id}"] = ("sensor", device_id,
                                                       f"{NAME} couldn't read its {_and([n for n, _ in failed])}: its "
                                                       f"{_and([w for _, w in failed])} {'is' if len(failed) == 1 else 'are'} unknown. A loose "
                                                       f"wire, or a sensor not fitted?")
            if "soil" in stuck:
                mv = f" (its sensor gives {device['soil_mv']} mV)" if device.get("soil_mv") is not None else ""
                found[f"soil-stuck:{device_id}"] = ("sensor", device_id,
                                                    f"{NAME}'s soil has read exactly {stuck['soil']} % for "
                                                    f"{STUCK_HOURS} hours{mv}: is its sensor unplugged, or out "
                                                    f"of the soil? If it is in, calibrate it (its page, Settings "
                                                    f"on the board)")
            if (device["battery"] is not None and device["battery"] <= fleet.LOW_BATTERY and not fleet.on_usb(device)
                    and not stuck.get("battery")):
                found[f"battery:{device_id}"] = ("battery", device_id,
                                                 f"{NAME}'s battery is low (under {fleet.LOW_BATTERY + 1} %)")
            if device["needs_water"]:
                found[f"dry:{device_id}"] = ("dry", device_id,
                                             f"{NAME} needs water (soil under {device['water_target']} %)")
            tank = device.get("tank")
            if tank and tank["low"]:
                found[f"tank:{device_id}"] = ("tank", device_id, f"{NAME}'s water tank is about {tank['percent']} % full "
                                                                 f"({tank['left_ml']} ml left): refill it")
            if device.get("watering_missed"):
                found[f"missed:{device_id}"] = ("tank", device_id,
                                                f"{NAME}'s soil didn't rise after its last {fleet.NO_RISE_RUNS} waterings: "
                                                f"its tank may be empty, or the tube out of the pot")
        # Firmware the boards should run (the release image, or else the newest battery build) that
        # some don't yet: one alert per image, cleared once they all run it
        newest = fleet.newest_build(self.db, devices)
        if newest:
            which = "the release image" if newest["source"] == "release" else "the newest build"
            found[f"firmware:{newest['image_hash'][:16]}"] = (
                "firmware", "", f"Firmware {newest['version']} ({which}) isn't on every board yet: Settings → "
                                f"Firmware updates them (also Update all on the fleet manager's dashboard, or each "
                                f"board's firmware update in Home Assistant)")
        return found

    def _one_sided_text(self, link):
        """The one-sided link alert: how each end hears the other, and what to do about it."""
        topology = self.network.last() if self.network else None
        border_router = ((topology or {}).get("border_router") or {}).get("rloc16", "")
        ways = (f"{link['hears_db']} dB of margin one way, {link['heard_db']} dB the other" if "hears_db" in link
                else f"link quality {link['hears_lq']} of 3 one way, {link['heard_lq']} the other")
        if link["parent"] == border_router:
            power = fleet.tx_power_text(getattr(self.settings, "border_router_tx_power", ""))
            fix = (f"The border router is already at {power}: move it, or put a router closer" if power == "+8 dBm" else
                   f"Raise the border router's transmit power to 8 (Settings, Border router transmit power; now {power}), "
                   f"or put a router closer")
            who = "the border router"
        else:
            fix = ("Raise that router's transmit power (a Thread CLI dongle: txpower 8 on its console), or put a "
                   "router closer")
            who = f"its router ({link['parent']})"
        return (f"{NAME} hears {who} much less well than it's heard: {ways}. Messages to it get lost (updates stall, "
                f"reads time out) while its own go through. {fix}")

    def _named(self, alert):
        """The alert with its device's current name in the message, a short title and how bad it is
        (title_for)."""
        device = self.db.device(alert["device_id"]) if alert["device_id"] else None
        name = display_name(device) or alert["device_id"] or "A board"
        title, level = title_for(alert, name)
        return {**alert, "message": alert["message"].replace(NAME, name), "title": title, "level": level}

    def scan(self):
        """Raises the new alerts and clears the ones that went away. Returns the new ones."""
        now = self.conditions()
        open_alerts = self.db.open_alerts()
        open_keys = {a["key"] for a in open_alerts}
        quiet = self.db.quiet_alert_keys()  # dismissed: not again while it lasts (snoozed: nor until its snooze is over)
        new = []
        for key, (kind, device_id, message) in now.items():
            if key not in open_keys and key not in quiet:
                new.append(self._named(self.db.add_alert(key, kind, device_id, message)))
        for key in self.db.dismissed_alert_keys() - now.keys():
            self.db.end_quiet_alert(key)  # it ended: the next time, it's raised again
        cleared = [a for a in open_alerts if a["kind"] not in EVENTS and a["key"] not in now]
        cleared += self._updated_since(open_alerts)
        cleared += [a for a in self._older_update_alerts(open_alerts) if a not in cleared]
        for alert in cleared:
            self.db.clear_alert(alert["id"])
        for alert in new:
            self.events.publish("alert", alert=alert)
        if new or cleared:
            self.events.publish("alerts")
        return new

    def update_failed(self, job_id, device_id, label, message):
        """One alert per board: a board that fails again has its earlier alert replaced by one that
        counts the tries (a success in between would have closed it: they're in a row)."""
        who = NAME if device_id else label  # a board on USB that isn't in the list has only its port
        earlier = [a for a in self.db.open_alerts() if device_id and a["kind"] == "update" and a["device_id"] == device_id]
        text = f"Update of {who} failed: {message}"
        if earlier:
            since = min(a["raised"] for a in earlier)
            tries = sum(1 for u in self.db.updates(device_id, limit=100)
                        if u["result"] == "failed" and (u["finished"] or 0) >= since - 1)
            tries = max(tries, len(earlier) + 1)
            text = f"Update of {who} failed for the {_nth(tries)} time in a row: {message}"
        alert = self._named(self.db.add_alert(f"update:{job_id}:{device_id or label}", "update", device_id, text))
        for old in earlier:
            self.db.clear_alert(old["id"])
        self.events.publish("alert", alert=alert)
        self.events.publish("alerts")

    @staticmethod
    def _older_update_alerts(open_alerts):
        """A board's failed-update alerts but its newest (from before they were one per board)."""
        newest = {}
        for alert in open_alerts:
            if alert["kind"] == "update" and alert["device_id"]:
                kept = newest.get(alert["device_id"])
                if kept is None or alert["raised"] > kept["raised"]:
                    newest[alert["device_id"]] = alert
        kept_ids = {a["id"] for a in newest.values()}
        return [a for a in open_alerts if a["kind"] == "update" and a["device_id"] and a["id"] not in kept_ids]

    def _updated_since(self, open_alerts):
        """The failed-update alerts of boards updated since (a later update succeeded, or found the
        board already running its image)."""
        settled = []
        for alert in open_alerts:
            if alert["kind"] != "update" or not alert["device_id"]:
                continue
            if any(u["result"] in ("updated", "already-current") and (u["finished"] or 0) > alert["raised"]
                   for u in self.db.updates(alert["device_id"], limit=20)):
                settled.append(alert)
        return settled

    def update_succeeded(self, device_id):
        """A board's update succeeded (or it was flashed over SWD): its failed updates are behind it."""
        settled = [a for a in self.db.open_alerts() if a["kind"] == "update" and a["device_id"] == device_id]
        for alert in settled:
            self.db.clear_alert(alert["id"])
        if settled:
            self.events.publish("alerts")
        return len(settled)

    def restarted(self, device, cause, fault):
        """A board restarted for a bad reason: a crash, its watchdog, a CPU lockup. Not just after it
        was flashed over SWD (FLASH_QUIET_S): the probe's reads halt its CPU, and its watchdog fires."""
        flashed = self.db.activity_kind_since(device["device_id"], "update", time.time() - FLASH_QUIET_S)
        if any(entry["message"].startswith("Flashed over SWD") for entry in flashed):
            return
        alert = self._named(self.db.add_alert(f"restart:{device['device_id']}:{time.time():.0f}", "restart",
                                              device["device_id"], f"{NAME} restarted: {reset_text(cause, fault)}"))
        self.events.publish("alert", alert=alert)
        self.events.publish("alerts")

    def _dismiss_one(self, alert_id, open_alerts):
        """Clears it, and notes who did (in its board's activity, its name left out)."""
        alert = next((a for a in open_alerts if a["id"] == alert_id), None)
        if alert is None or not self.db.clear_alert(alert_id, dismissed=True):
            return False
        what = alert["message"].replace(f"{NAME}'s ", "its ").replace(f"{NAME} ", "").replace(NAME, "it")
        self.db.add_activity(alert["device_id"], "dismiss", f"Alert dismissed: {what}")
        return True

    def dismiss(self, alert_id):
        """Clears an open alert. One about a state (a dry plant, say) isn't raised again while it lasts."""
        done = self._dismiss_one(alert_id, self.db.open_alerts())
        if done:
            self.events.publish("alerts")
        return done

    def snooze(self, alert_id, seconds=SNOOZE_S):
        """Dismisses an open alert for a while (a phone notification's Snooze): raised again then if
        it still applies, and sent to the phones again."""
        alert = next((a for a in self.db.open_alerts() if a["id"] == alert_id), None)
        if alert is None or not self.db.snooze_alert(alert_id, time.time() + seconds):
            return False
        what = alert["message"].replace(f"{NAME}'s ", "its ").replace(f"{NAME} ", "").replace(NAME, "it")
        hours = round(seconds / 3600)
        self.db.add_activity(alert["device_id"], "dismiss",
                             f"Alert snoozed for {'a day' if hours == 24 else f'{hours} h'}: {what}")
        self.events.publish("alerts")
        return True

    def dismiss_many(self, alert_ids):
        open_alerts = self.db.open_alerts()
        count = sum(self._dismiss_one(alert_id, open_alerts) for alert_id in alert_ids)
        if count:
            self.events.publish("alerts")
        return count

    def state(self):
        return {"open": [self._named(a) for a in self.db.open_alerts()],
                "recent": [self._named(a) for a in self.db.recent_alerts(30)]}
