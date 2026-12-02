"""The Network page: the border router's view of the Thread network, with the boards from
the inventory named, a log of boards changing parent, and every reading kept (compressed)
to look back at."""

import asyncio
import json
import time
import zlib
from pathlib import Path

from .otbr import BorderRouter, BorderRouterError
from .naming import board_name, display_name
from .otctl import CliBorderRouter
from .pictures import PictureError, picture_type

# How recent a board's own report ('diag') must be to name it on the map by its short address
BOARD_REPORT_FRESH_S = 2 * 3600

MESHCOP_SERVICE = "_meshcop._udp.local."  # every Thread border router advertises it
REST_PORT = 8081


class NetworkError(Exception):
    pass


# A parent change with a cause: the board restarted or was updated just before (it attaches
# again, to whichever router answers first), its router went away, or several boards changed in the
# same reading (the network changed: a router or the border router restarted). Not a board on
# the edge between two routers.
EXPECTED_AFTER_S = 30 * 60   # how long after a restart or an update a change is put down to it
TOGETHER_BOARDS = 3          # boards changing parent in one reading: the network changed
ROUTER_WENT_AWAY = "its router went away"
CHANGE_WHY = {"update": "after its update", "restart": "after it restarted", "router": ROUTER_WENT_AWAY,
              "together": "with other boards at once"}


def change_reasons(db, events):
    """Why each parent change among 'events' (network events, any order) happened, when it had a
    cause other than the board's link: {event id: 'update' | 'restart' | 'router' | 'together'}."""
    switches = sorted((e for e in events if "parent changed" in e["message"]), key=lambda e: e["time"])
    reasons = {}
    together = set()
    group = []
    for event in switches + [None]:
        if event is not None and group and event["time"] - group[0]["time"] <= 5:
            group.append(event)    # one reading logs its changes within moments
            continue
        if len({e["device_id"] for e in group}) >= TOGETHER_BOARDS:
            together.update(e["id"] for e in group)
        group = [event] if event is not None else []
    since = (switches[0]["time"] - EXPECTED_AFTER_S) if switches else 0
    restarts, updates = {}, {}
    for event in switches:
        device_id, at = event["device_id"], event["time"]
        if device_id not in restarts:
            restarts[device_id] = [a["time"] for a in db.activity_kind_since(device_id, "restart", since)]
            updates[device_id] = [(u["started"], u["finished"]) for u in db.updates(device_id, limit=200)
                                  if u["result"] == "updated" and (u["finished"] or 0) >= since]
        if any(started <= at and (finished or at) >= at - EXPECTED_AFTER_S for started, finished in updates[device_id]):
            reasons[event["id"]] = "update"
        elif any(at - EXPECTED_AFTER_S <= t <= at for t in restarts[device_id]):
            reasons[event["id"]] = "restart"
        elif ROUTER_WENT_AWAY in event["message"]:
            reasons[event["id"]] = "router"
        elif event["id"] in together:
            reasons[event["id"]] = "together"
    return reasons


def changes_with_reasons(db, start, end):
    """The network events between two times, each parent change with why ('why': a reason key, or None)."""
    events = db.network_events_between(start, end)
    reasons = change_reasons(db, events)
    return [{**e, "why": reasons.get(e["id"])} for e in events]


def _pct(part, whole):
    return round(100 * part / whole, 1) if whole > 0 else None


def radio_rates(before, after):
    """How each router did since the reading before, from its MAC counters (they only grow,
    until it restarts): node["radio"] = {sent, received, send_failed_pct, receive_errors_pct,
    window_s}, and for the border router also channel_busy_pct (the channel was busy when it
    tried to send: interference) and undelivered_to_sleepy (messages its sleepy children never
    collected). Discards aren't errors: they're mostly duplicates."""
    if not before:
        return
    window = (after.get("fetched") or time.time()) - (before.get("fetched") or 0)
    old_nodes = {n["id"]: n for n in before.get("nodes", [])}
    for node in after.get("nodes", []):
        old = old_nodes.get(node["id"])
        if not old:
            continue
        if node.get("mac") and old.get("mac"):
            d = {k: node["mac"].get(k, 0) - old["mac"].get(k, 0) for k in node["mac"]}
            if min(d.values()) < 0:
                continue  # it restarted: counting again from 0
            sent, received = d["out_ucast"] + d["out_broadcast"], d["in_ucast"] + d["in_broadcast"]
            node["radio"] = {"sent": sent, "received": received, "window_s": window,
                             "send_failed_pct": _pct(d["out_errors"], sent + d["out_errors"]),
                             "receive_errors_pct": _pct(d["in_errors"], received + d["in_errors"])}
        if node.get("mac_br") and old.get("mac_br"):
            d = {k: node["mac_br"].get(k, 0) - old["mac_br"].get(k, 0) for k in node["mac_br"]}
            if min(d.values(), default=0) < 0:
                continue
            sent, received = d.get("TxTotal", 0), d.get("RxTotal", 0)
            busy = d.get("TxErrCca", 0) + d.get("TxErrBusyChannel", 0)
            failed = d.get("TxDirectMaxRetryExpiry", 0) + d.get("TxErrAbort", 0)
            bad = d.get("RxErrFcs", 0) + d.get("RxErrNoFrame", 0) + d.get("RxErrOther", 0) + d.get("RxErrSec", 0)
            node["radio"] = {"sent": sent, "received": received, "window_s": window,
                             "channel_busy_pct": _pct(busy, sent), "send_failed_pct": _pct(failed, sent),
                             "receive_errors_pct": _pct(bad, received),
                             "undelivered_to_sleepy": d.get("TxIndirectMaxRetryExpiry", 0)}


def round_trip_history(rows, now=None, days=7):
    """Each board's silent pings over the last days: {device_id: {points: [[time, ms or None]],
    median_ms, answered_pct, last: {time, ms}}}. None in points: no answer."""
    now = now or time.time()
    since = now - days * 86400
    result = {}
    for row in rows:
        if row["time"] < since:
            continue
        entry = result.setdefault(row["device_id"], {"points": []})
        entry["points"].append([round(row["time"]), row["ms"]])
    for entry in result.values():
        answered = sorted(ms for _, ms in entry["points"] if ms is not None)
        entry["median_ms"] = answered[len(answered) // 2] if answered else None
        entry["answered_pct"] = round(100 * len(answered) / len(entry["points"]))
        entry["last"] = {"time": entry["points"][-1][0], "ms": entry["points"][-1][1]}
    return result


def signal_history(samples, now=None, days=7, bucket_s=3600):
    """Each board's link to its parent over the last days, an hourly average: {device_id: [[time,
    margin dB]]}. A sample without a margin counts by its RSSI (above the radio's noise floor, -100
    dBm, as the map does), else by its link quality (0-3 as about 5-35 dB)."""
    now = now or time.time()
    since = now - days * 86400
    buckets = {}
    for row in samples:
        if row["time"] < since:
            continue
        margin = row["link_margin"]
        if margin is None and row.get("average_rssi") is not None:
            margin = max(0, row["average_rssi"] + 100)
        if margin is None and row["link_quality"] is not None:
            margin = row["link_quality"] * 10 + 5
        if margin is None:
            continue
        key = (row["device_id"], int(row["time"] // bucket_s))
        buckets.setdefault(key, []).append(margin)
    history = {}
    for (device_id, hour), values in sorted(buckets.items()):
        history.setdefault(device_id, []).append([hour * bucket_s + bucket_s / 2, round(sum(values) / len(values), 1)])
    return history


class NetworkService:
    def __init__(self, data_dir, db, settings, events):
        self.data_dir = Path(data_dir)
        self.cache = self.data_dir / "network.json"
        self.scan_cache = self.data_dir / "channel-scan.json"
        self.floorplan_file = self.data_dir / "floorplan.img"
        self.floorplan_meta = self.data_dir / "floorplan.json"
        self.gone_file = self.data_dir / "routers-gone.json"
        self.db = db
        self.settings = settings
        self.events = events
        self._lock = asyncio.Lock()

    def last(self):
        """The last topology read, or None."""
        try:
            return json.loads(self.cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def state(self):
        events = self.db.network_events()
        reasons = change_reasons(self.db, events)
        return {"topology": self.last(), "events": [{**e, "why": reasons.get(e["id"])} for e in events],
                "border_router_url": self.settings.border_router_url,
                "border_router_container": self.settings.border_router_container, "channel_scan": self._read(self.scan_cache),
                "floorplan": self.floorplan_info(), "positions": self.db.floorplan_positions()}

    @staticmethod
    def _read(path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def configured(self):
        return bool(self.settings.border_router_container.strip() or self.settings.border_router_url.strip())

    def _border_router(self):
        """Its command line when it runs in Docker here (faster, steadier), else its REST API."""
        container = self.settings.border_router_container.strip()
        if container:
            try:
                return CliBorderRouter(container)
            except BorderRouterError as exc:
                raise NetworkError(str(exc)) from exc
        url = self.settings.border_router_url.strip()
        if not url:
            raise NetworkError("Set the border router's address first (for example http://192.168.1.20:8081)")
        return BorderRouter(url)

    async def channel_scan(self):
        """Measures the radio noise on every Thread channel, from the border router."""
        border_router = self._border_router()
        try:
            channels = await asyncio.to_thread(border_router.energy_scan)
            current = await asyncio.to_thread(border_router.channel)
        except BorderRouterError as exc:
            raise NetworkError(str(exc)) from exc
        scan = {"time": time.time(), "channels": channels, "current_channel": current}
        self.scan_cache.write_text(json.dumps(scan), encoding="utf-8")
        self.events.publish("network")
        return scan

    # ------------------------------------------------------------ floor plan

    def floorplan_info(self):
        meta = self._read(self.floorplan_meta)
        return meta if meta and self.floorplan_file.exists() else None

    def set_floorplan(self, data, name=""):
        try:
            content_type = picture_type(data)
        except PictureError as exc:
            raise NetworkError(str(exc)) from exc
        self.floorplan_file.write_bytes(data)
        self.floorplan_meta.write_text(json.dumps({"content_type": content_type, "name": name, "time": time.time()}),
                                       encoding="utf-8")
        self.events.publish("network")
        return self.floorplan_info()

    def remove_floorplan(self):
        self.floorplan_file.unlink(missing_ok=True)
        self.floorplan_meta.unlink(missing_ok=True)
        self.events.publish("network")

    def set_position(self, node_key, x, y):
        if x is not None and not (0 <= x <= 1 and 0 <= y <= 1):
            raise NetworkError("Positions are fractions of the picture, from 0 to 1")
        self.db.set_floorplan_position(node_key, x, y)

    async def refresh(self):
        border_router = self._border_router()
        if self._lock.locked():
            raise NetworkError("Already reading the network")
        async with self._lock:
            try:
                topology = (await asyncio.to_thread(border_router.topology)).as_dict()
            except BorderRouterError as exc:
                raise NetworkError(str(exc)) from exc
            self._name_boards(topology)
            radio_rates(self.last(), topology)
            self._log_changes(self.last(), topology)
            self._note_routers_gone(self.last(), topology)
            self._record_links(topology)
            text = json.dumps(topology)
            self.cache.write_text(text, encoding="utf-8")
            self.db.add_network_snapshot(topology.get("fetched") or time.time(), len(topology["nodes"]),
                                         sum(1 for n in topology["nodes"] if n.get("device_id")),
                                         zlib.compress(text.encode("utf-8")), keep=max(self.settings.keep_network_readings, 2))
        self.events.publish("network")
        return self.state()

    def history(self):
        """The readings kept: [{id, time, nodes, boards}], oldest first."""
        return self.db.network_snapshots()

    def snapshot(self, snapshot_id):
        """An earlier reading's topology, or None."""
        row = self.db.network_snapshot(snapshot_id)
        return json.loads(zlib.decompress(row["topology"])) if row else None

    def _name_boards(self, topology):
        """Names the nodes that are boards in the inventory: by their IPv6 address, else by the
        short address the board itself reported in 'diag' lately (the border router has no
        addresses for another router's children, nor an older one for any). Such a board gets the
        address the app reaches it at (ipv6_from_app). A board's own measure of its parent fills
        in a link the border router gave no signal for."""
        devices = self.db.devices()
        by_address = {d["address"].lower(): d for d in devices if d["address"]}
        recent = time.time() - BOARD_REPORT_FRESH_S
        by_rloc16 = {d["rloc16"].lower(): d for d in devices if d["rloc16"] and (d["diag_time"] or 0) > recent}
        boards = {}
        for node in topology["nodes"]:
            for address in node["ipv6"]:
                device = by_address.get(address.lower())
                if device is not None:
                    boards[node["id"]] = device
                    break
        named = {d["device_id"] for d in boards.values()}
        for node in topology["nodes"]:
            device = by_rloc16.get((node.get("rloc16_hex") or "").lower())
            if node["id"] not in boards and device is not None and device["device_id"] not in named:
                boards[node["id"]] = device
                named.add(device["device_id"])
                node["named_by"] = "rloc16"
        nodes = {n["id"]: n for n in topology["nodes"]}
        for node_id, device in boards.items():
            node = nodes[node_id]
            node["device_id"] = device["device_id"]
            node["name"] = display_name(device)
            node["board"] = board_name(device)
            if not node.get("ipv6") and device["address"]:
                node["ipv6"] = [device["address"]]
                node["ipv6_from_app"] = True
            parent = nodes.get(node.get("parent"), {})
            if device["parent_rssi"] is None or device["parent_rloc16"] != parent.get("rloc16_hex"):
                continue
            link = next((l for l in topology["links"] if {l["a"], l["b"]} == {node_id, parent["id"]}), None)
            if link is not None and link["average_rssi"] is None and link["link_margin"] is None:
                link["average_rssi"] = device["parent_rssi"]
                if link["link_quality_in"] is None:
                    link["link_quality_in"] = device["link_quality"]
                link["from_board"] = True

    def _record_links(self, topology):
        """Each board's link to its parent, for the link history."""
        nodes = {n["id"]: n for n in topology["nodes"]}
        for node in topology["nodes"]:
            if not node.get("device_id") or not node.get("parent"):
                continue
            parent = nodes.get(node["parent"], {})
            link = next((l for l in topology["links"] if {l["a"], l["b"]} == {node["id"], node["parent"]}), {})
            self.db.add_link_sample(node["device_id"], parent.get("rloc16_hex", ""), link.get("link_margin"),
                                    link.get("average_rssi"), link.get("link_quality_in"),
                                    when=topology.get("fetched"))

    def _log_changes(self, before, after):
        if not before:
            return
        def parents(topology):
            nodes = {n["id"]: n for n in topology["nodes"]}
            return {n["device_id"]: (nodes.get(n["parent"]) or {}) for n in topology["nodes"] if n.get("device_id")}

        old, new = parents(before), parents(after)
        names = {n["device_id"]: n.get("name") for n in after["nodes"] if n.get("device_id")}
        here = {n["id"] for n in after["nodes"]}
        for device_id, parent in new.items():
            previous = old.get(device_id)
            if previous is None:
                continue
            if parent.get("id") != previous.get("id"):
                describe = lambda p: p.get("rloc16_hex") or "no parent"  # noqa: E731
                gone = f" ({ROUTER_WENT_AWAY})" if previous.get("id") is not None and previous["id"] not in here else ""
                self.db.add_network_event(device_id, f"{names.get(device_id)}: parent changed from "
                                                     f"{describe(previous)} to {describe(parent)}{gone}")
        for device_id in set(old) - set(new):
            self.db.add_network_event(device_id, f"{device_id}: not in the network any more")

    def routers_gone(self):
        """The routers boards went through that weren't in the readings since (unplugged, their PC
        asleep): {node_id: {label, rloc16, boards: [device_id], names: [name], since, times_this_week}}."""
        return self._read(self.gone_file) or {}

    def _note_routers_gone(self, before, after):
        """A router that boards went through in the last reading and isn't in this one went away (a
        network event, and an alert while it lasts); one back in a reading is back."""
        gone = self.routers_gone()
        here = {n["id"] for n in after["nodes"]}
        changed = False
        for node_id in [i for i in gone if i in here]:
            self.db.add_network_event("", f"{gone.pop(node_id)['label']} is back")
            changed = True
        if before:
            boards = {}
            for node in before["nodes"]:
                if node.get("device_id") and node.get("parent"):
                    boards.setdefault(node["parent"], []).append(node)
            for node in before["nodes"]:
                if node["id"] in here or node["id"] in gone or node.get("border_router") or node.get("kind") != "router"                         or not boards.get(node["id"]):
                    continue
                label = node.get("hostname") or f"router {node.get('rloc16_hex') or node['id']}"
                children = boards[node["id"]]
                names = [c.get("name") or c["device_id"] for c in children]
                self.db.add_network_event("", f"{label} went away (it was the router of {', '.join(names)})")
                week = time.time() - 7 * 86400
                times = sum(1 for e in self.db.network_events_between(week, time.time() + 1)
                            if e["message"].startswith(f"{label} went away"))
                gone[node["id"]] = {"label": label, "rloc16": node.get("rloc16_hex") or "",
                                    "boards": [c["device_id"] for c in children], "names": names,
                                    "since": after.get("fetched") or time.time(), "times_this_week": times}
                changed = True
        if changed:
            self.gone_file.write_text(json.dumps(gone), encoding="utf-8")

    async def find_border_router(self, timeout=4.0):
        """Looks for border routers on the LAN (mDNS). Returns their REST URLs, best first."""
        from zeroconf import IPVersion, ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

        names = set()

        def on_change(zeroconf, service_type, name, state_change):
            if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
                names.add(name)

        aiozc = AsyncZeroconf()
        urls = []
        try:
            browser = AsyncServiceBrowser(aiozc.zeroconf, MESHCOP_SERVICE, handlers=[on_change])
            await asyncio.sleep(timeout)
            await browser.async_cancel()
            for name in sorted(names):
                info = AsyncServiceInfo(MESHCOP_SERVICE, name)
                if not await info.async_request(aiozc.zeroconf, 3000):
                    continue
                for address in info.parsed_addresses(IPVersion.V4Only) + info.parsed_addresses(IPVersion.V6Only):
                    host = f"[{address}]" if ":" in address else address
                    url = f"http://{host}:{REST_PORT}"
                    if url not in urls and not address.startswith("fe80"):
                        urls.append(url)
        finally:
            await aiozc.async_close()

        working = []
        for url in urls:
            try:
                if await asyncio.to_thread(BorderRouter(url, timeout=3).node_info) is not None:
                    working.append(url)
            except BorderRouterError:
                continue
        return working
