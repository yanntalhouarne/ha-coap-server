"""Where the app keeps its data, and its settings (settings.json in that folder)."""

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import platformdirs

from .mcumgr import LinkSettings


def default_data_dir():
    """The per-user data folder, or $HACOAP_MANAGER_DATA."""
    if os.environ.get("HACOAP_MANAGER_DATA"):
        return Path(os.environ["HACOAP_MANAGER_DATA"])
    return Path(platformdirs.user_data_dir("hacoap-manager", appauthor=False))


@dataclass
class Settings:
    coap_port: int = 5683
    smp_port: int = 1337
    udp_mtu: int = 1280
    serial_buffer: int = 512
    mcumgr_timeout_s: float = 10.0
    coap_timeout_s: float = 4.0     # before the first retransmission; then 8 s more
    discovery_timeout_s: float = 4.0
    online_minutes: int = 30        # a device that answered within this time is online
    auto_refresh_minutes: int = 15  # refresh every device's status while the app runs (0: never)
    ping_every_minutes: int = 0     # a silent ping to every board this often, for its round-trip history (0: off)
    reboot_timeout_s: float = 180.0  # how long an updated device has to come back
    silent_board_wait_minutes: float = 30.0  # an update waits this long for a board that doesn't answer (0: fails)
    border_router_url: str = ""     # the border router's REST API, such as http://192.168.1.20:8081
    border_router_container: str = ""  # a border router in Docker on this machine (such as otbr): read through its ot-ctl
    border_router_tx_power: str = ""   # its radio's transmit power (dBm, -40 to 8), kept set; '': as it is
    grafana_url: str = "http://127.0.0.1:3000"  # Grafana on this computer, served by the app under /grafana/ ('': none)
    # The Grafana charts a board's page shows (Long term), and the Network tab (Over months): the
    # panel IDs of the ha-coap fleet dashboard (static/js/grafana.js CHARTS), ticked in their menus
    grafana_board_panels: list = field(default_factory=lambda: [17, 22, 19, 13])
    grafana_network_panels: list = field(default_factory=lambda: [19, 17])
    min_battery_for_update: int = 20  # % under which an over-the-air update skips a device (0: never)
    water_below_default: int = 30   # soil moisture % under which a plant needs water (0: off), unless set per device
    pump_flow_ml_s: float = 20.0    # how much water a pump moves per second (ml), for the tanks, unless set per device
    check_app_updates: bool = False  # ask GitHub once a day whether there's a newer version of this app
    keep_readings_days: int = 730   # readings, link samples and activity older than this are deleted (0: keep all)
    keep_network_readings: int = 1000  # network readings kept for the history slider
    keep_backups: int = 7           # automatic daily backups kept
    backup_copy_dir: str = ""       # a folder each daily backup is also copied to (a NAS share, a USB disk), or ''
    home_assistant_url: str = ""    # such as http://homeassistant.local:8123, to import its history
    away_until: float = 0.0         # away until then (a time): the plants are checked for it (0: not away)
    # Where the plants are, for the weather (weather.py, Open-Meteo): '' for no weather
    weather_place: str = ""
    weather_latitude: float = 0.0   # rounded to 2 decimals (about 1 km): all that's sent
    weather_longitude: float = 0.0
    # The AI assistant (assistant.py, Settings → AI assistant): the service, its model, and its address
    # for Ollama or another service in OpenAI's format ('' : the service's own). The keys: ai-keys.json
    ai_service: str = ""
    ai_model: str = ""
    ai_base_url: str = ""
    ai_web_search: bool = True      # the service's own web search, where it has one (Claude, OpenAI, Grok)

    def link_settings(self):
        return LinkSettings(udp_port=self.smp_port, udp_mtu=self.udp_mtu, serial_buffer=self.serial_buffer,
                            timeout_s=self.mcumgr_timeout_s)

    def as_dict(self):
        return asdict(self)

    def update(self, values):
        """Sets the known fields from 'values', converted to each field's type."""
        for f in fields(self):
            if f.name in values:
                kind, value = type(getattr(self, f.name)), values[f.name]
                if kind is bool and isinstance(value, str):
                    value = value.strip().lower() in ("1", "true", "yes", "on")  # bool("false") is True
                setattr(self, f.name, kind(value))


def load_settings(data_dir):
    settings = Settings()
    path = Path(data_dir) / "settings.json"
    if path.exists():
        try:
            settings.update(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, TypeError):
            pass  # a damaged file: defaults
    return settings


def save_settings(data_dir, settings):
    path = Path(data_dir) / "settings.json"
    path.write_text(json.dumps(settings.as_dict(), indent=2), encoding="utf-8")
