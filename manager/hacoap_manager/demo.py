"""The demo: the fleet manager with simulated boards and a simulated border router, in its own
throwaway data folder, to try every page without boards. It runs as a second copy of the app
(Settings → Start the demo, or --demo), so it never touches your own data, and its data folder
is deleted when it stops.

The simulated boards answer on 127.0.0.1 to 127.0.0.9 like the simulator, but on other ports
(CoAP 15683, mcumgr 11337), so a simulator already running doesn't get in the way. They aren't
announced over mDNS, so your own app never finds them. On macOS, where only 127.0.0.1 exists
until more loopback addresses are added, the demo has one board.

Each board follows a small model: the soil dries at the plant's own rate until it's watered
(Run the pump really waters it), and the battery drains faster under the older firmware than
after the update a week ago. Two weeks of that are filled in at the start, so the charts, the
forecasts and the battery drain table have something to show.
"""

import asyncio
import json
import math
import random
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import config, mcuboot, simdevice
from .discovery import Found
from .simborder import SimulatedBorderRouter, scenario

COAP_PORT, SMP_PORT = 15683, 11337
DAY = 86400
HISTORY_DAYS = 14
UPDATED_DAYS_AGO = 7
DEMO_SAMPLE_S = 300  # the boards sample this often (a board: every 15 minutes), and push what changed
# name, plant, location, watering target (%), soil drying (% per day)
PLANTS = [("basil", "basil", "kitchen", 40, 7.0), ("chili", "chili pepper", "balcony", 35, 5.0),
          ("fern", "boston fern", "bathroom", 50, 6.0), ("lemon tree", "lemon tree", "living room", 30, 3.5),
          ("mint", "mint", "kitchen", 45, 8.0), ("monstera", "monstera", "bedroom", 30, 4.0),
          ("orchid", "orchid", "living room", 25, 2.5), ("rosemary", "rosemary", "balcony", 20, 3.0),
          ("tomatoes", "tomatoes", "balcony", 40, 9.0)]
WET = 72   # soil moisture % right after watering


class PlantModel:
    """A board's readings over time: soil drying since its last watering, a battery draining
    (faster before its update), humidity and temperature following the day."""

    def __init__(self, index, start, updated_at):
        self.index = index
        _, _, _, self.target, self.dry_per_day = PLANTS[index % len(PLANTS)]
        self.start = start
        self.updated_at = updated_at          # None: never updated (the older image)
        self.battery_start = 96 - index * 4
        # Waterings in the filled-in history: each time the soil reaches 2 % under the target,
        # starting at a different point of the cycle for each plant.
        cycle = (WET - (self.target - 2)) / self.dry_per_day * DAY
        self.waterings = []
        t = start - cycle * ((index * 0.37) % 1)
        while t < time.time():
            self.waterings.append(t)
            t += cycle

    def water(self, when):
        self.waterings.append(when)

    def soil(self, t):
        last = max((w for w in self.waterings if w <= t), default=self.start)
        return max(5, round(WET - self.dry_per_day * (t - last) / DAY))

    def battery(self, t):
        days = (t - self.start) / DAY
        if self.updated_at is None:
            return max(3, round(self.battery_start - 1.4 * days))
        before = min(t, self.updated_at) - self.start
        after = max(0.0, t - self.updated_at)
        return max(3, round(self.battery_start - 1.4 * before / DAY - 0.6 * after / DAY))

    def reading(self, t):
        day = (t / DAY) % 1
        humidity = round(55 + 8 * math.sin(2 * math.pi * day + self.index))
        temperature = round(20 + 4 * math.sin(2 * math.pi * (day - 0.375)) + self.index % 3)
        return self.soil(t), self.battery(t), humidity, temperature


@dataclass
class DemoDevice(simdevice.SimulatedDevice):
    model: PlantModel = None
    _pump_ms_seen: int = 0

    def readings(self):
        now = time.time()
        if self.pump_ms > self._pump_ms_seen:   # (it goes back to 0 at a restart)
            self.model.water(now)              # A pump run (since the last reading) watered the plant,
        self._pump_ms_seen = self.pump_ms      # even one that ended before this reading
        soil, battery, humidity, temperature = self.model.reading(now)
        return bytes([soil, battery, humidity, temperature & 0xFF])


class Demo:
    def __init__(self, services, count=len(PLANTS), coap_port=COAP_PORT, smp_port=SMP_PORT):
        self.services = services
        self.count = count
        self.ports = (smp_port, coap_port)
        self.servers = []
        self.border = None

    async def start(self):
        s = self.services
        now = time.time()
        start = now - HISTORY_DAYS * DAY
        current = mcuboot.build_image(b"demo firmware" * 100, (1, 0, 0, 0))
        older = mcuboot.build_image(b"demo firmware, older" * 100, (0, 9, 0, 0))
        for i, (host, plain) in enumerate(simdevice.fleet(self.count)):
            older_image = i % 5 == 3
            model = PlantModel(i, start, None if older_image else now - UPDATED_DAYS_AGO * DAY)
            # (Its key too: the plain board registered its name with it, and a name taken by another key is refused)
            device = DemoDevice.with_image(older if older_image else current, device_id=plain.device_id, srp_key=plain.srp_key,
                                           model=model)
            if not self.servers:
                # The first board picks the ports, the next pair along if they're taken (another
                # demo running); the others use the same.
                for attempt in range(10):
                    ports = tuple(p + 10 * attempt if p else 0 for p in self.ports)
                    try:
                        self.servers.append(await simdevice.SimulatorServer(device, host, *ports, sample_s=DEMO_SAMPLE_S).start())
                        self.ports = ports
                        break
                    except OSError:
                        if attempt == 9 or not any(self.ports):
                            raise
                continue
            try:
                self.servers.append(await simdevice.SimulatorServer(device, host, *self.ports, sample_s=DEMO_SAMPLE_S).start())
            except OSError:
                break   # macOS without extra loopback addresses: fewer boards
        self.border = SimulatedBorderRouter("api", "127.0.0.1", 0, scenario([sv.host for sv in self.servers])).start()
        # Each board hears its parent about as well as its parent hears it (its 'diag' rssi), but one
        # hears it 22 dB worse: a lopsided link (the map's "both ways"), one-sided (its alert)
        by_address = {sv.host: sv.device for sv in self.servers}
        boards = [c for c in self.border.net["children"] if c["ipv6"] and c["ipv6"][0] in by_address]
        lopsided = min(boards, key=lambda c: abs(c["margin"] - 42)) if boards else None  # a good link, made one-sided
        for i, child in enumerate(boards):
            device = by_address[child["ipv6"][0]]
            device.rloc16, device.parent_rloc16 = child["rloc16"], child["parent"]  # its 'diag' says where it is
            device.parent_rssi = child["margin"] - 100 + (-22 if child is lopsided else (i % 3) - 1)

        first = self.servers[0]  # the ports the boards got (the same for all, unless 0 for tests)
        s.settings.update({"coap_port": first.coap_port, "smp_port": first.smp_port, "border_router_url": self.border.url,
                           "coap_timeout_s": 1.0, "mcumgr_timeout_s": 3.0, "reboot_timeout_s": 30.0,
                           "auto_refresh_minutes": 5, "discovery_timeout_s": 1.0})
        config.save_settings(s.data_dir, s.settings)
        found = [Found(f"ha-coap-{sv.device.device_id}", sv.device.device_id, sv.host) for sv in self.servers]

        async def discover(timeout):   # Find devices finds the demo's boards (no mDNS)
            return found

        s.inventory._discover = discover
        s.doctor._discover = discover

        release = s.images.add(current, "app_update.bin", "Demo firmware 1.0.0: the release")
        s.images.add(older, "app_update.bin", "Demo firmware 0.9.0: the one before")
        s.db.set_release(release["hash"])
        for i, server in enumerate(self.servers):
            name, plant, location, target, _ = PLANTS[i % len(PLANTS)]
            device_id = server.device.device_id
            if i == 1:  # its last restart: the watchdog, with what it caught (newer firmware)
                server.device.reset_cause, server.device.fault = "watchdog", "push/openthread"
            await s.inventory.add_by_address(server.host)
            s.db.upsert_device(device_id, name=name, plant=plant, location=location, water_below=target,
                               tags="herbs" if plant in ("basil", "mint", "rosemary") else "")
            self._fill_history(device_id, server.device.model, current, now)
            if i < 2:  # two with a water tank: one nearly empty
                s.db.upsert_device(device_id, tank_ml=(300, 2000)[i], tank_filled=now - 10 * 86400)
            if i < 3:  # care tasks: one due today on the first, the others later
                s.db.add_care_task(device_id, ("Fertilize", "Rotate the pot", "Clean the leaves")[i], (14, 7, 30)[i],
                                   now - (3600 if i == 0 else -i * 3 * 86400))
        self._network_history([sv.device.device_id for sv in self.servers], current, now)
        await s.inventory.read_all_slots()
        for _ in range(2):                      # two network readings: the history slider shows
            await s.network.refresh()
        s.alerts.scan()
        s.events.publish("devices")

    def _fill_history(self, device_id, model, current, now):
        db = self.services.db
        rows = []
        t = model.start
        while t < now - 600:
            rows.append((device_id, t, *self._reading(model, t)))
            t += 1800
        db.add_readings(rows)
        # Its link to its parent, hourly: a level of its own, a little worse in the evening (Wi-Fi), and noise
        level = 8 + (int(device_id[:4], 16) % 30)
        t = max(model.start, now - 14 * 86400)
        while t < now - 600:
            hour = (t % 86400) / 3600
            margin = level - (4 if 18 <= hour <= 23 else 0) + 2 * math.sin(t / 5400) + random.uniform(-1.5, 1.5)
            db.add_link_sample(device_id, "", round(max(1, margin)), None, 3 if margin > 20 else 2 if margin > 10 else 1, when=t)
            t += 3600
        # Its silent pings over the week, hourly: a sleepy board answers within its 3 s poll, a weak link
        # sometimes doesn't answer (and one board gets slower over the last days)
        slowing = model.index == 2
        t = now - 7 * 86400
        while t < now - 600:
            days_ago = (now - t) / 86400
            ms = random.uniform(250, 3000) + max(0, (8 - level) * 120) + (1800 * (2 - days_ago) if slowing and days_ago < 2 else 0)
            lost = random.random() < (0.12 if level < 14 else 0.02)
            db.add_round_trip(device_id, None if lost else round(ms), when=t)
            t += 3600
        for i, watered in enumerate(model.waterings):
            if model.start <= watered < now and i % 2 == 0:   # half from the app, half by hand
                db.add_activity(device_id, "pump", "Pump started from the app (3 s)", when=watered)
        if model.updated_at is not None:
            info = mcuboot.parse_image(current)
            db.add_update("demo", device_id, "udp", info.hash, info.mcumgr_version, model.updated_at - 240,
                          model.updated_at, "updated", "Updated and confirmed")

    def _network_history(self, device_ids, current, now):
        """Two weeks of parent changes and dropouts (the Network tab's changes per day): a few a day,
        more on the day of an update (the boards attach again after it: with a cause), and one board
        on the edge between two routers over the last days."""
        db = self.services.db
        info = mcuboot.parse_image(current)
        names = {d["device_id"]: d["name"] for d in db.devices()}
        routers = ("0x5000", "0x6800", "0x7c00")
        def change(device_id, t):
            old, new = random.sample(routers, 2)
            db.add_network_event(device_id, f"{names.get(device_id, device_id)}: parent changed from {old} to {new}", when=t)

        for day in range(13, -1, -1):
            start = now - day * 86400
            for _ in range(random.choice((0, 0, 1, 1, 2))):
                change(random.choice(device_ids), start - random.uniform(0, 86000))
            for _ in range(random.choice((0, 1, 1, 2))):
                device_id = random.choice(device_ids)
                db.add_network_event(device_id, f"{device_id}: not in the network any more", when=start - random.uniform(0, 86000))
        update_day = now - 5 * 86400       # an update of every board: each attached again after it
        for i, device_id in enumerate(device_ids[:8]):
            finished = update_day + i * 600
            db.add_update("demo-net", device_id, "udp", info.hash, info.mcumgr_version, finished - 240, finished,
                          "updated", "Updated and confirmed")
            change(device_id, finished + 120)
        edge = device_ids[-1]              # on the edge: back and forth, alone
        for hours in (40, 30, 20, 9, 3):
            change(edge, now - hours * 3600)

    @staticmethod
    def _reading(model, t):
        soil, battery, humidity, temperature = model.reading(t)
        return battery, soil, humidity, temperature

    async def stop(self):
        if self.border is not None:
            self.border.stop()
        for server in self.servers:
            await server.stop()


# ---------------------------------------------------------------- starting it from the app

def _free_port():
    for port in DEMO_PORTS:
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise OSError("no free port for the demo")


def command(port):
    """Starts this app (packaged, or the source) as the demo, in the background."""
    if getattr(sys, "frozen", False):
        args = [sys.executable]
    else:
        python = Path(sys.executable)
        windowless = python.with_name("pythonw.exe")
        args = [str(windowless if sys.platform == "win32" and windowless.exists() else python),
                str(Path(__file__).resolve().parent.parent / "run_manager.py")]
    return args + ["--demo", "--background", "--port", str(port)]


DEMO_PORTS = range(8790, 8810)


def running():
    """The address of a demo already running on this computer, or None."""
    for port in DEMO_PORTS:
        url = f"http://127.0.0.1:{port}/"
        try:
            with urllib.request.urlopen(url + "api/status", timeout=0.3) as response:
                if json.loads(response.read()).get("demo"):
                    return url
        except (OSError, ValueError):
            continue
    return None


def launch(timeout_s=90.0):
    """Starts the demo (or finds the one running) and waits until it answers. Returns its address."""
    already = running()
    if already:
        return already
    port = _free_port()
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
    process = subprocess.Popen(command(port), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, **flags)
    url = f"http://127.0.0.1:{port}/"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if process.poll() is not None:
            raise OSError(f"the demo stopped at start (exit code {process.returncode})")
        try:
            with urllib.request.urlopen(url + "api/status", timeout=2) as response:
                if json.loads(response.read()).get("demo"):
                    return url
        except (OSError, ValueError):
            pass
        time.sleep(0.5)
    process.kill()
    raise OSError("the demo didn't start in time")


async def launch_async():
    return await asyncio.to_thread(launch)
