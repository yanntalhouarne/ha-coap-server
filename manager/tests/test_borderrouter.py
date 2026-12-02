"""The Border router tab's service: a fake `docker` (containers, images, ot-ctl inside) stands in
for the real one. The network's settings here are made up (never a real network key)."""

import asyncio
import io
import json
import threading
import time
import zipfile

import httpx
import pytest

from hacoap_manager import backup, config
from hacoap_manager.app import create_app, create_services
from hacoap_manager.borderrouter import (LATEST, BorderRouterService, BorderRouterSetupError, dataset_tlvs, decode_dataset,
                                         pending_dataset)
from hacoap_manager.events import EventBus

CHANGE = {"X-HACoap": "1"}
FAKE_KEY = "00112233445566778899aabbccddeeff"


def tlv(kind, value):
    return bytes([kind, len(value)]) + value


def make_dataset(name="test-net", channel=15, pan_id=0x1234, key=FAKE_KEY):
    return (tlv(14, (1).to_bytes(6, "big") + b"\x00\x00") + tlv(0, b"\x00" + channel.to_bytes(2, "big"))
            + tlv(53, bytes.fromhex("0004001fffe0")) + tlv(2, bytes.fromhex("dead00beef00cafe"))
            + tlv(7, bytes.fromhex("fd00112233440000")) + tlv(5, bytes.fromhex(key)) + tlv(3, name.encode())
            + tlv(4, bytes(16)) + tlv(12, bytes.fromhex("02a0f7f8")) + tlv(1, pan_id.to_bytes(2, "big"))).hex()


DATASET = make_dataset()
OLD = "openthread/border-router@sha256:" + "b8" * 32
NEW = "openthread/border-router@sha256:" + "c9" * 32
BAD = "openthread/border-router@sha256:" + "0d" * 32
RCP = "/dev/serial/by-id/usb-Nordic_Semiconductor_ASA_Thread_Co-Processor_0123456789ABCDEF-if00"


def srp_address(host):
    return f"fd2a:83c:28ba:1::{host[-4:]}"


def srp_host(host, deleted=False):
    """A name as 'srp server host' prints it (OpenThread's border router, 2026)."""
    return (f"{host}.default.service.arpa.\n    deleted: {'true' if deleted else 'false'}\n"
            f"    addresses: [{srp_address(host)}]\n    lease: 1800\n    key-lease: 680400\n"
            f"    remaining lease: 1732.955\n    remaining key-lease: 680332.955\n")


def srp_service(host):
    """Its CoAP service as 'srp server service' prints it: TXT values in hex"""
    txt = lambda text: text.encode().hex()  # noqa: E731
    return (f"{host}._ot._udp.default.service.arpa.\n    deleted: false\n    subtypes: (null)\n    port: 5683\n"
            f"    priority: 0\n    weight: 0\n    ttl: 1800\n    lease: 1800\n    key-lease: 680400\n"
            f"    remaining lease: 1732.879\n    remaining key-lease: 680332.879\n"
            f"    TXT: [id={txt(host[-8:])}, fw={txt('a3e7032')}, hw={txt('v2.0')}, ver={txt('1.0.310+0')}]\n"
            f"    host: {host}.default.service.arpa.\n    addresses: [{srp_address(host)}]\n")


class FakeDocker:
    """Docker with one border router container; ot-ctl answers like a border router on DATASET's
    network, unless its image is BAD (it never becomes a router)."""

    def __init__(self, container=True, latest=NEW, volume_dataset=DATASET, strict_leader=False):
        self.latest_pulled = OLD
        self.latest_remote = latest
        self.volume_dataset = volume_dataset  # what the border router's own data holds
        self.container = self._container(OLD, "eth0", RCP) if container else None
        self.calls = []
        self.commissioner = "disabled"
        self.joiners = []                     # (eui64, pskd, seconds)
        self.hosts = ["ha-coap-1a2b3c4d"]     # registered with SRP
        self.joins_after = None               # a board joins this many host listings after a joiner is added
        self.strict_leader = strict_leader    # takes a pending dataset only with the commissioner's session
        self.pending = ""
        self.switch_after = None              # the network switches after this many channel readings
        self.channel = 15
        self.txpower = 0                      # dBm: the dongle's default; ot-ctl's setting doesn't survive a restart
        self.log = "00:00:01.000 [I] Platform------: started\n00:00:02.000 [W] Mle-----------: no parent\n"
        self.srp = "running"                  # its name registry: running, disabled
        self.pull_gate = None                 # a threading.Event: 'pull' waits for it (a job held mid-way)

    @staticmethod
    def _container(image, infra, device):
        return {"image": image, "running": True, "infra": infra, "device": device}

    def _role(self):
        if not self.volume_dataset:
            return "disabled"
        return "detached" if self.container["image"] == BAD else "router"

    def __call__(self, args, timeout=60):
        self.calls.append(args)
        command = args[0]
        if command == "version":
            return "27.5.1\n"
        if command == "inspect":
            if not self.container:
                raise BorderRouterSetupError("docker inspect: No such object: otbr")
            c = self.container
            return json.dumps([{"State": {"Running": c["running"], "Status": "running", "StartedAt": "2026-11-10T02:24:30Z"},
                                "Image": "sha256:" + c["image"][-64:],
                                "Config": {"Image": c["image"], "Env": [f"OT_INFRA_IF={c['infra']}", "OT_REST_LISTEN_ADDR=127.0.0.1"]},
                                "HostConfig": {"Devices": [{"PathOnHost": c["device"], "PathInContainer": "/dev/ttyACM0"}]}}])
        if args[:2] == ["image", "inspect"]:
            ref = args[2]
            digest = self.latest_pulled if ref == LATEST else next(
                (d for d in (OLD, NEW, BAD) if ref in (d, "sha256:" + d[-64:])), None)
            if digest is None:
                raise BorderRouterSetupError(f"docker image: No such image: {ref}")
            return json.dumps([{"RepoDigests": [digest], "Created": "2026-11-10T01:54:07Z",
                                "Config": {"Labels": {"org.opencontainers.image.revision": "83ed278506e480e3"}}}])
        if command == "pull":
            if self.pull_gate is not None:
                self.pull_gate.wait(10)
            self.latest_pulled = self.latest_remote
            return ""
        if command == "rm":
            self.container = None
            return ""
        if command == "run":
            image = args[-1]
            device = args[args.index("--device") + 1].split(":")[0]
            infra = next(a.split("=", 1)[1] for a in args if a.startswith("OT_INFRA_IF="))
            self.container = self._container(self.latest_pulled if image == LATEST else image, infra, device)
            return "abc123\n"
        if command == "restart":
            return ""
        if command == "logs":
            return self.log
        if command == "exec":
            return self._ot_ctl(args[3:])
        raise AssertionError(f"unexpected docker {args}")

    def _ot_ctl(self, args):
        role = self._role()
        if args == ["state"]:
            return f"{role}\nDone\n"
        if args == ["br", "state"]:
            return ("running" if role == "router" else "disabled") + "\nDone\n"
        if args == ["dataset", "active", "-x"]:
            return f"{self.volume_dataset}\nDone\n" if self.volume_dataset else "Error 23: NotFound\n"
        if args[:3] == ["dataset", "set", "active"]:
            self.volume_dataset = args[3]
            return "Done\n"
        if args in (["thread", "stop"], ["thread", "start"], ["ifconfig", "up"]):
            return "Done\n"
        if role == "disabled":
            return "Error 13: InvalidState\n"
        # The commissioner, and boards joining
        if args == ["commissioner", "start"]:
            self.commissioner = "active"
            return "Done\n"
        if args == ["commissioner", "stop"]:
            self.commissioner = "disabled"
            return "Done\n"
        if args == ["commissioner", "state"]:
            return f"{self.commissioner}\nDone\n"
        if args == ["commissioner", "sessionid"]:
            return "4660\nDone\n"
        if args[:3] == ["commissioner", "joiner", "add"]:
            self.joiners.append(tuple(args[3:]))
            return "Done\n"
        if args == ["srp", "server", "host"]:
            if self.joins_after is not None and self.joiners:
                self.joins_after -= 1
                if self.joins_after == 0:
                    self.hosts.append("ha-coap-feedbeef")
            return "".join(srp_host(h) for h in self.hosts) + "Done\n"
        if args == ["srp", "server", "service"]:
            return "".join(srp_service(h) for h in self.hosts) + "Done\n"
        if args == ["srp", "server", "state"]:
            return f"{self.srp}\nDone\n"
        if args == ["srp", "server", "lease"]:
            return "min lease: 30\nmax lease: 97200\nmin key-lease: 30\nmax key-lease: 680400\nDone\n"
        if args == ["srp", "server", "domain"]:
            return "default.service.arpa.\nDone\n"
        if args == ["srp", "server", "addrmode"]:
            return "unicast\nDone\n"
        # A channel change: a pending dataset sent to the leader, then the switch
        if args[:4] == ["dataset", "mgmtsetcommand", "pending", "-x"]:
            with_session = "0b021234" in args[4]
            if not self.strict_leader or with_session:
                self.pending = args[4].replace("0b021234", "")
                self.switch_after = 2
            return "Done\n"
        if args == ["dataset", "pending", "-x"]:
            return f"{self.pending}\nDone\n" if self.pending else "Error 23: NotFound\n"
        if args == ["srp", "server", "disable"]:
            self.srp, self.hosts = "disabled", []
            return "Done\n"
        if args == ["srp", "server", "auto", "enable"]:
            self.srp = "running"
            return "Done\n"
        if args == ["txpower"]:
            return f"{self.txpower} dBm\nDone\n"
        if args[:1] == ["txpower"]:
            self.txpower = int(args[1])
            return "Done\n"
        if args == ["channel"]:
            if self.switch_after is not None:
                self.switch_after -= 1
                if self.switch_after <= 0:
                    tlvs = dict(dataset_tlvs(self.pending))
                    self.channel = int.from_bytes(tlvs[0][1:], "big")
                    self.pending, self.switch_after = "", None
            return f"{self.channel}\nDone\n"
        answers = {("networkname",): "test-net", ("panid",): "0x1234", ("extpanid",): "dead00beef00cafe",
                   ("version",): "OPENTHREAD/333f6d9; POSIX", ("rcp", "version"): "OPENTHREAD/d9abe3071; Zephyr",
                   ("br", "omrprefix"): "Local: fd2a:83c:28ba:1::/64\nFavored: fd2a:83c:28ba:1::/64 prf:low",
                   ("leaderdata",): "Partition ID: 825447412\nLeader Router ID: 62",
                   ("router", "table"): "| ID | RLOC16 |\n+----+--------+\n| 16 | 0x4000 |\n| 62 | 0xf800 |",
                   ("child", "table"): "| ID | RLOC16 |\n+----+--------+\n| 1 | 0x4001 |"}
        return answers.get(tuple(args), "Error 35: InvalidCommand") + "\nDone\n"


def service_with(tmp_path, docker):
    service = BorderRouterService(tmp_path, config.Settings(), EventBus(), run=docker)
    service.ready_timeout, service.poll_s, service.leader_wait_s = 0.3, 0.01, 0.2
    return service


async def finished(service):
    await service._task
    return service.job


def test_decode_dataset():
    values = decode_dataset(DATASET)
    assert (values["network_name"], values["channel"], values["pan_id"], values["ext_pan_id"]) == \
        ("test-net", 15, "0x1234", "dead00beef00cafe")
    assert values["mesh_local_prefix"] == "fd00:1122:3344::/64"
    assert values["network_key"] == FAKE_KEY
    with pytest.raises(BorderRouterSetupError):
        decode_dataset("hello")
    with pytest.raises(BorderRouterSetupError, match="network_key"):
        decode_dataset((tlv(3, b"x") + tlv(0, b"\x00\x00\x0f") + tlv(1, b"\x12\x34") + tlv(2, bytes(8))).hex())


def test_a_container_made_by_hand_is_adopted(tmp_path):
    service = service_with(tmp_path, FakeDocker())
    status = service.status()
    assert status["docker"] == {"ok": True, "version": "27.5.1"}
    assert status["config"]["image"] == OLD and status["config"]["rcp_device"] == RCP
    assert status["config"]["infra_if"] == "eth0" and status["config"]["has_dataset"]
    assert "dataset" not in status["config"]  # the network key isn't in the status
    thread = status["thread"]
    assert (thread["state"], thread["network_name"], thread["omr_prefix"], thread["routers"], thread["children"]) == \
        ("router", "test-net", "fd2a:83c:28ba:1::/64", 2, 1)
    assert status["image"]["revision"].startswith("83ed278")
    # Its network's settings are kept, for the backups
    assert json.loads((tmp_path / "border-router.json").read_text())["dataset"] == DATASET


def test_health(tmp_path):
    docker = FakeDocker()
    service = service_with(tmp_path, docker)
    service.status()                                 # adopts the container: its radio is RCP
    assert set(service.health("otbr")) == {"br-radio"}   # no such dongle on this computer
    dongle = tmp_path / "dongle"
    dongle.write_text("")
    service.config.rcp_device = str(dongle)
    assert service.health("otbr") == {}              # all well
    assert service.health("", "") == {}              # nothing set: nothing to check
    docker.volume_dataset = ""                       # it lost its network
    assert "disabled" in service.health("otbr")["br-thread"]
    docker.volume_dataset = DATASET
    docker.container["running"] = False
    assert "isn't running" in service.health("otbr")["br-stopped"]
    service.job = {"action": "restart", "state": "running"}
    assert service.health("otbr") == {}              # an update or a restart is on it: not now
    service.job = None
    docker.container = None
    assert set(service.health("otbr")) == {"br-missing"}

    def missing(args, timeout=60):
        raise BorderRouterSetupError("Docker isn't installed here: run scripts/install-server.sh")
    assert set(service_with(tmp_path, missing).health("otbr")) == {"br-docker"}
    # Elsewhere (a Pi): its REST API
    assert set(service.health("", "http://127.0.0.1:1")) == {"br-unreachable"}


def test_health_keeps_tx_power(tmp_path):
    docker = FakeDocker()
    service = service_with(tmp_path, docker)
    service.status()                                                  # adopts the container
    dongle = tmp_path / "dongle"
    dongle.write_text("")
    service.config.rcp_device = str(dongle)
    assert service.health("otbr") == {} and docker.txpower == 0      # not set: left as it is
    assert ["txpower", "8"] not in [c[3:] for c in docker.calls]
    service.settings.border_router_tx_power = "8"
    assert service.health("otbr") == {} and docker.txpower == 8      # set back
    sent = len([c for c in docker.calls if c[3:] == ["txpower", "8"]])
    assert service.health("otbr") == {}                               # already so: not sent again
    assert len([c for c in docker.calls if c[3:] == ["txpower", "8"]]) == sent == 1
    docker.txpower = 0                                                # the border router restarted
    service.health("otbr")
    assert docker.txpower == 8
    service.settings.border_router_tx_power = "20"                    # out of range: ignored
    docker.txpower = 0
    service.health("otbr")
    assert docker.txpower == 0


CONFLICT = ("12:01:35.831 [W] SrpServer-----: Name conflict: host name ha-coap-73065f3a.default.service.arpa. has "
            "already been allocated\n12:01:35.831 [W] SrpServer-----: Failed to Process DNS Update section - Duplicated\n")


def test_a_refused_name_and_restarting_the_name_registry(tmp_path, monkeypatch):
    docker = FakeDocker()
    service = service_with(tmp_path, docker)
    service.status()
    dongle = tmp_path / "dongle"
    dongle.write_text("")
    service.config.rcp_device = str(dongle)
    assert service.health("otbr") == {}
    docker.log = CONFLICT                                          # it refuses a board's name
    problems = service.health("otbr")
    assert list(problems) == ["srp-dup:ha-coap-73065f3a"] and "ha-coap-73065f3a" in problems["srp-dup:ha-coap-73065f3a"]
    assert any(c[0] == "logs" and "--since" in c for c in docker.calls)
    docker.log = ""                                                # the board retries less and less often:
    assert list(service.health("otbr")) == ["srp-dup:ha-coap-73065f3a"]  # still in conflict meanwhile
    monkeypatch.setattr("hacoap_manager.borderrouter.time.sleep", lambda s: None)
    assert service.restart_name_registry() == {"restarted": True}
    assert docker.srp == "running" and ["srp", "server", "disable"] in [c[3:] for c in docker.calls]
    assert service.health("otbr") == {}                            # forgotten: the boards register again
    service.job = {"action": "update", "state": "running"}
    with pytest.raises(BorderRouterSetupError, match="busy"):
        service.restart_name_registry()


def test_no_docker(tmp_path):
    def missing(args, timeout=60):
        raise BorderRouterSetupError("Docker isn't installed here: run scripts/install-server.sh")
    status = service_with(tmp_path, missing).status()
    assert not status["docker"]["ok"] and "install-server" in status["docker"]["error"]


async def test_update(tmp_path):
    docker = FakeDocker()
    service = service_with(tmp_path, docker)
    service.status()
    service.update()
    job = await finished(service)
    assert job["state"] == "done", job
    assert (service.config.image, service.config.previous_image) == (NEW, OLD)
    assert docker.container["image"] == NEW
    # Pinned: what runs is the digest, not "latest"
    assert any(call[0] == "run" and call[-1] == NEW for call in docker.calls)

    # Already the newest: nothing restarted
    runs = sum(1 for call in docker.calls if call[0] == "run")
    service.update()
    assert (await finished(service))["message"] == "Already running the newest build"
    assert sum(1 for call in docker.calls if call[0] == "run") == runs

    service.rollback()
    assert (await finished(service))["state"] == "done"
    assert (service.config.image, service.config.previous_image, docker.container["image"]) == (OLD, NEW, OLD)


async def test_an_update_that_does_not_come_back_is_undone(tmp_path):
    docker = FakeDocker(latest=BAD)
    service = service_with(tmp_path, docker)
    service.status()
    service.update()
    job = await finished(service)
    assert job["state"] == "failed"
    assert "didn't come back as a router" in job["message"] and "runs again" in job["message"]
    assert docker.container["image"] == OLD
    assert (service.config.image, service.config.previous_image) == (OLD, "")


async def test_one_job_at_a_time(tmp_path):
    service = service_with(tmp_path, FakeDocker())
    service.status()
    service.restart()
    with pytest.raises(BorderRouterSetupError, match="Busy"):
        service.update()
    assert (await finished(service))["state"] == "done"


async def test_setting_up_on_a_new_computer_joins_the_saved_network(tmp_path):
    # A backup restored here: the network's settings, but no container, and a border router
    # whose own data is empty
    (tmp_path / "border-router.json").write_text(json.dumps({"dataset": DATASET, "image": OLD}))
    docker = FakeDocker(container=False, volume_dataset="")
    service = service_with(tmp_path, docker)
    assert service.status()["container"] is None
    with pytest.raises(BorderRouterSetupError, match="radio"):
        service.setup("/etc/passwd", "eth0")
    with pytest.raises(BorderRouterSetupError, match="interface"):
        service.setup(RCP, "eth0; reboot")
    service.setup(RCP, "ens18")
    job = await finished(service)
    assert job["state"] == "done", job
    assert any("saved settings" in step["message"] for step in job["steps"])
    assert docker.volume_dataset == DATASET and docker.container["infra"] == "ens18"
    # The app reads the network through it from now on
    assert service.settings.border_router_container == "otbr"
    assert config.load_settings(tmp_path).border_router_url == "http://127.0.0.1:8081"


async def test_setting_up_without_a_network(tmp_path):
    docker = FakeDocker(container=False, volume_dataset="")
    service = service_with(tmp_path, docker)
    service.setup(RCP, "eth0")
    job = await finished(service)
    assert job["state"] == "done" and "import your network's settings" in job["message"]
    # Pinned to the build it started with
    assert service.config.image == OLD


async def test_network_settings(tmp_path):
    docker = FakeDocker()
    service = service_with(tmp_path, docker)
    hidden = service.network_settings()
    assert hidden["source"] == "border router" and hidden["values"]["network_key"] is None and "dataset" not in hidden
    shown = service.network_settings(reveal=True)
    assert shown["values"]["network_key"] == FAKE_KEY and shown["dataset"] == DATASET

    with pytest.raises(BorderRouterSetupError):
        service.import_dataset("not a dataset")
    other = make_dataset(name="other-net", channel=20)
    service.import_dataset(other)
    job = await finished(service)
    assert job["state"] == "done" and "other-net" in job["message"]
    assert docker.volume_dataset == other and service.config.dataset == other

    # Not answering: as saved
    def down(args, timeout=60):
        raise BorderRouterSetupError("docker exec: not running")
    service._run = down
    saved = service.network_settings()
    assert saved["source"] == "saved" and saved["values"]["network_name"] == "other-net"


async def test_boards_join_over_the_air(tmp_path):
    docker = FakeDocker()
    docker.joins_after = 2
    service = service_with(tmp_path, docker)
    joined = []

    async def discover():
        joined.append("discovered")
    service.on_board_joined = discover
    for wrong in ("J01NU", "j01nuO", "ABC DEF", "X" * 33):
        with pytest.raises(BorderRouterSetupError, match="PSKd"):
            service.commission(wrong)
    with pytest.raises(BorderRouterSetupError, match="EUI-64"):
        service.commission("J01NU5", eui64="12:34")
    with pytest.raises(BorderRouterSetupError, match="minutes"):
        service.commission("J01NU5", minutes=60)

    service.commission("j01nu5", minutes=5)  # capitals or not
    for _ in range(200):
        await asyncio.sleep(0.01)
        if "ha-coap-feedbeef" in docker.hosts and joined:
            break
    assert docker.joiners == [("*", "J01NU5", "300")]
    assert docker.commissioner == "active"
    service.stop_commissioning()
    job = await finished(service)
    assert job["state"] == "done" and "1 board joined (ha-coap-feedbeef)" in job["message"]
    assert joined == ["discovered"]                  # added to the app
    assert docker.commissioner == "disabled"         # stopped at the end
    assert "J01NU5" not in json.dumps(job)           # the PSKd isn't kept anywhere
    assert "J01NU5" not in (tmp_path / "border-router.json").read_text() if (tmp_path / "border-router.json").exists() else True
    with pytest.raises(BorderRouterSetupError):
        service.stop_commissioning()


async def test_only_one_board(tmp_path):
    docker = FakeDocker()
    service = service_with(tmp_path, docker)
    service.commission("J01NU5", minutes=5, eui64="F4CE365FBC183EFA")
    await asyncio.sleep(0.05)
    service.stop_commissioning()
    job = await finished(service)
    assert docker.joiners == [("f4ce365fbc183efa", "J01NU5", "300")] and "no board joined" in job["message"]


def test_the_pending_dataset():
    pending = pending_dataset(DATASET, 20, 300, now=1794282000)
    before, after = dict(dataset_tlvs(DATASET)), dict(dataset_tlvs(pending))
    assert int.from_bytes(after[0][1:], "big") == 20                        # the new channel
    assert int.from_bytes(after[14][:6], "big") == int.from_bytes(before[14][:6], "big") + 1  # newer
    assert int.from_bytes(after[51][:6], "big") == 1794282000              # pending timestamp
    assert int.from_bytes(after[52], "big") == 300000                      # the delay, in ms
    for kind in (1, 2, 3, 5, 7, 12, 53):                                    # the rest as it is
        assert after[kind] == before[kind]
    # Asked again: still one pending timestamp and one delay
    again = dict(dataset_tlvs(pending_dataset(pending, 21, 120, now=1794282100)))
    assert int.from_bytes(again[52], "big") == 120000 and len(dataset_tlvs(pending_dataset(pending, 21, 120))) == len(after)


@pytest.mark.parametrize("strict", [False, True])
async def test_moving_to_another_channel(tmp_path, strict):
    docker = FakeDocker(strict_leader=strict)
    service = service_with(tmp_path, docker)
    with pytest.raises(BorderRouterSetupError, match="11 to 26"):
        service.change_channel(27)
    with pytest.raises(BorderRouterSetupError, match="delay"):
        service.change_channel(20, delay_s=30)
    service.change_channel(20, delay_s=120)
    job = await finished(service)
    assert job["state"] == "done", job
    assert docker.channel == 20 and "on channel 20" in job["message"]
    steps = " ".join(step["message"] for step in job["steps"])
    assert "from channel 15 to 20 in 2 minutes" in steps
    assert ("asking again as the network's commissioner" in steps) == strict
    assert docker.commissioner == "disabled"


async def test_a_change_the_leader_refuses(tmp_path):
    docker = FakeDocker(strict_leader=True)
    service = service_with(tmp_path, docker)
    docker._ot_ctl = (lambda original: lambda args: "Error 13: InvalidState\n"
                      if args == ["commissioner", "sessionid"] else original(args))(docker._ot_ctl)
    service.change_channel(20, delay_s=120)
    job = await finished(service)
    assert job["state"] == "failed" and "stays on channel 15" in job["message"]
    assert docker.channel == 15


async def test_already_on_that_channel(tmp_path):
    service = service_with(tmp_path, FakeDocker())
    service.change_channel(15, delay_s=120)
    assert "already on channel 15" in (await finished(service))["message"]


def test_logs(tmp_path):
    service = service_with(tmp_path, FakeDocker())
    assert len(service.logs()) == 2
    assert service.logs(warnings_only=True) == ["00:00:02.000 [W] Mle-----------: no parent"]


def test_the_backup_carries_the_border_router(tmp_path):
    source, target = tmp_path / "old", tmp_path / "new"
    services = create_services(source, discover=None)
    services.border_router._run = FakeDocker()
    services.border_router.status()  # adopts it, and keeps the dataset
    data = backup.create_backup(source, services.db, services.settings)
    assert "border-router.json" in zipfile.ZipFile(io.BytesIO(data)).namelist()
    services.db.close()

    fresh = create_services(target, discover=None)
    assert not fresh.border_router.config.dataset
    backup.restore_backup(data, target, fresh.db, fresh.settings)
    fresh.border_router.reload()
    assert fresh.border_router.config.dataset == DATASET and fresh.border_router.config.rcp_device == RCP
    fresh.db.close()


async def test_api(tmp_path):
    services = create_services(tmp_path, discover=None)
    docker = services.border_router._run = FakeDocker()
    services.border_router.ready_timeout, services.border_router.poll_s = 0.3, 0.01
    app = create_app(services, background_tasks=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8710") as client:
        status = (await client.get("/api/border-router")).json()
        assert status["thread"]["state"] == "router"
        network = (await client.get("/api/border-router/network")).json()
        assert network["values"]["network_key"] is None
        assert (await client.post("/api/border-router/network/reveal")).status_code == 403  # the app's header
        revealed = (await client.post("/api/border-router/network/reveal", headers=CHANGE)).json()
        assert revealed["dataset"] == DATASET
        assert (await client.get("/api/border-router/logs?warnings=true")).json()["lines"][0].endswith("no parent")
        assert (await client.post("/api/border-router/reboot", headers=CHANGE)).status_code == 404
        assert (await client.post("/api/border-router/setup", json={"rcp_device": "/dev/sda", "infra_if": "eth0"},
                                  headers=CHANGE)).status_code == 400
        # The update held at its download, so it's still running when the restart is asked (a fast
        # machine finished it before: the restart went through, 200, on CI's macOS now and then)
        docker.pull_gate = threading.Event()
        job = (await client.post("/api/border-router/update", headers=CHANGE)).json()
        assert job["state"] == "running"
        assert (await client.post("/api/border-router/restart", headers=CHANGE)).status_code == 409
        docker.pull_gate.set()
        await services.border_router._task
        assert (await client.get("/api/border-router")).json()["config"]["image"] == NEW
        candidates = (await client.get("/api/border-router/candidates")).json()
        assert set(candidates) == {"radios", "interfaces", "config"}
    services.db.close()


async def test_api_joining_and_channel(tmp_path):
    services = create_services(tmp_path, discover=None)
    docker = FakeDocker()
    services.border_router._run = docker
    br = services.border_router
    br.ready_timeout, br.poll_s, br.leader_wait_s = 0.3, 0.01, 0.2
    app = create_app(services, background_tasks=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8710") as client:
        assert (await client.post("/api/border-router/commission", json={"pskd": "bad"}, headers=CHANGE)).status_code == 400
        assert (await client.post("/api/border-router/commission/stop", headers=CHANGE)).status_code == 400
        job = (await client.post("/api/border-router/commission", json={"pskd": "J01NU5", "minutes": 5},
                                 headers=CHANGE)).json()
        assert job["action"] == "commission" and "J01NU5" not in json.dumps(job)
        assert (await client.post("/api/border-router/channel", json={"channel": 20}, headers=CHANGE)).status_code == 409
        await asyncio.sleep(0.05)
        assert (await client.get("/api/border-router")).json()["thread"]["commissioner"] == "active"
        assert (await client.post("/api/border-router/commission/stop", headers=CHANGE)).status_code == 200
        await br._task
        assert (await client.post("/api/border-router/channel", json={"channel": 99}, headers=CHANGE)).status_code == 400
        assert (await client.post("/api/border-router/channel", json={"channel": "x"}, headers=CHANGE)).status_code == 400
        assert (await client.post("/api/border-router/channel", json={"channel": 20, "delay_s": 120},
                                  headers=CHANGE)).status_code == 200
        await asyncio.sleep(0.02)
        pending = (await client.get("/api/border-router")).json()["thread"]["pending"]
        assert pending is None or pending == {"channel": 20, "delay_s": 120}
        await br._task
        assert br.job["state"] == "done" and docker.channel == 20
    services.db.close()


def hub_tags(latest_digest, builds):
    """Docker Hub's tag list: 'latest', and a sha-<commit> tag per build ([(commit, digest, date)], newest first)."""
    latest_date = next(d for c, dg, d in builds if dg == latest_digest)
    results = [{"name": "latest", "digest": latest_digest, "last_updated": latest_date}]
    results += [{"name": f"sha-{c}", "digest": dg, "last_updated": d} for c, dg, d in builds]
    return {"results": results}


BUILDS = [("c9c9c9c", "sha256:" + "c9" * 32, "2026-11-12T10:00:00Z"),
          ("aaaaaaa", "sha256:" + "aa" * 32, "2026-11-11T10:00:00Z"),
          ("b8b8b8b", "sha256:" + "b8" * 32, "2026-11-10T01:54:57Z"),
          ("0000000", "sha256:" + "00" * 32, "2026-11-09T10:00:00Z")]


def test_a_newer_build(tmp_path):
    service = service_with(tmp_path, FakeDocker())
    service.status()  # adopts the container: pinned to OLD (b8...)
    asked = []
    service._fetch = lambda url: asked.append(url) or hub_tags("sha256:" + "c9" * 32, BUILDS)
    newest = service.newest()
    assert newest["update_available"] is True and newest["newer_builds"] == 2
    assert (newest["latest_commit"], newest["current_commit"]) == ("c9c9c9c", "b8b8b8b")
    assert newest["latest_date"].startswith("2026-11-12")
    # Asked once, then kept for a while (opening the tab again doesn't ask again)...
    service.newest()
    assert len(asked) == 1 and "hub.docker.com" in asked[0]
    # ...unless asked to check now
    service.newest(refresh=True)
    assert len(asked) == 2
    # The status says it too, without asking
    assert service.status()["newest"]["update_available"] is True and len(asked) == 2


def test_up_to_date_and_errors(tmp_path):
    service = service_with(tmp_path, FakeDocker())
    service.status()
    assert service.status()["newest"] == {"checked": None}  # not asked yet
    service._fetch = lambda url: hub_tags("sha256:" + "b8" * 32, BUILDS[2:])
    newest = service.newest()
    assert newest["update_available"] is False and newest["newer_builds"] == 0

    def offline(url):
        raise OSError("no route to host")
    service._fetch = offline
    assert "didn't answer" in service.newest(refresh=True)["error"]

    service.config.image = LATEST  # not pinned: can't tell
    service._fetch = lambda url: hub_tags("sha256:" + "c9" * 32, BUILDS)
    assert service.newest(refresh=True)["update_available"] is None


async def test_api_newest(tmp_path):
    services = create_services(tmp_path, discover=None)
    services.border_router._run = FakeDocker()
    services.border_router._fetch = lambda url: hub_tags("sha256:" + "c9" * 32, BUILDS)
    app = create_app(services, background_tasks=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8710") as client:
        await client.get("/api/border-router")
        newest = (await client.get("/api/border-router/newest")).json()
        assert newest["update_available"] and newest["latest_commit"] == "c9c9c9c"
        assert (await client.get("/api/border-router/newest?refresh=true")).status_code == 200
    services.db.close()


def test_the_name_registry_read_and_described(tmp_path):
    from hacoap_manager.borderrouter import describe_registry
    from hacoap_manager.otctl import parse_srp_records
    # As OpenThread prints it: the name, then its fields; TXT values in hex
    host = parse_srp_records(srp_host("ha-coap-33125c33").splitlines())[0]
    assert host["name"] == "ha-coap-33125c33.default.service.arpa" and host["deleted"] is False
    assert host["addresses"] == ["fd2a:83c:28ba:1::5c33"] and host["key_lease"] == 680400
    assert host["remaining_lease"] == 1732.955
    service = parse_srp_records(srp_service("ha-coap-33125c33").splitlines())[0]
    assert service["port"] == 5683 and service["subtypes"] is None
    assert service["TXT"] == {"id": "33125c33", "fw": "a3e7032", "hw": "v2.0", "ver": "1.0.310+0"}

    docker = FakeDocker()
    docker.hosts = ["ha-coap-1a2b3c4d", "ha-coap-5e6f7a8b", "ha-coap-0badf00d", "nrf52840dg-4557c182"]
    service = service_with(tmp_path, docker)
    service.config.container = "otbr"
    service._name_conflicts["ha-coap-99999999"] = time.time()
    registry = service.name_registry()
    assert registry["state"] == "running" and registry["domain"] == "default.service.arpa"
    assert registry["leases"] == {"min_lease": 30, "max_lease": 97200, "min_key_lease": 30, "max_key_lease": 680400}
    assert [h["name"].split(".")[0] for h in registry["hosts"]] == docker.hosts
    assert registry["refused"] == ["ha-coap-99999999"]

    devices = [
        {"device_id": "1a2b3c4d", "name": "ha-coap-1a2b3c4d", "plant": "basil", "address": srp_address("ha-coap-1a2b3c4d"), "online": True},
        {"device_id": "5e6f7a8b", "name": "ha-coap-5e6f7a8b", "plant": "", "address": "fd2a:83c:28ba:1::1", "online": True},
        {"device_id": "99999999", "name": "ha-coap-99999999", "plant": "mint", "address": "fd2a:83c:28ba:1::9", "online": True},
        {"device_id": "cafecafe", "name": "ha-coap-cafecafe", "plant": "", "address": "", "online": False},   # never found: no address
    ]
    view = describe_registry(registry, devices)
    names = {n["name"]: n for n in view["names"]}
    assert names["ha-coap-1a2b3c4d"]["board"] == "basil" and names["ha-coap-1a2b3c4d"]["problems"] == []
    assert names["ha-coap-1a2b3c4d"]["version"] == "1.0.310+0" and names["ha-coap-1a2b3c4d"]["port"] == 5683
    assert names["ha-coap-5e6f7a8b"]["problems"] == ["address"]          # registered at another address than the app knows
    assert names["ha-coap-0badf00d"]["problems"] == ["unknown"] and names["ha-coap-0badf00d"]["board"] == ""
    # Not a board's name (a router dongle): another device, nothing wrong with it, after the boards
    assert names["nrf52840dg-4557c182"]["other"] and names["nrf52840dg-4557c182"]["problems"] == []
    assert [n["name"] for n in view["names"]][-2:] == ["ha-coap-1a2b3c4d", "nrf52840dg-4557c182"]
    assert view["unregistered"] == [{"device_id": "99999999", "board": "mint", "online": True, "refused": True}]

    # A board's registration gone (its lease ended): its name only held for its key
    registry["hosts"][0]["deleted"] = True
    view = describe_registry(registry, devices)
    removed = next(n for n in view["names"] if n["name"] == "ha-coap-1a2b3c4d")
    assert removed["problems"] == ["removed"] and removed["deleted"]
    assert [u["device_id"] for u in view["unregistered"]] == ["1a2b3c4d", "99999999"]


async def test_the_name_registry_api(tmp_path):
    services = create_services(tmp_path, discover=None)
    services.db.upsert_device("1a2b3c4d", name="ha-coap-1a2b3c4d", plant="basil", address=srp_address("ha-coap-1a2b3c4d"))
    app = create_app(services, background_tasks=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8710") as client:
        # No border router container here: said so, not a crash
        assert (await client.get("/api/border-router/names")).status_code == 400
        docker = services.border_router._run = FakeDocker()
        services.border_router.config.container = "otbr"
        docker.hosts = ["ha-coap-1a2b3c4d"]
        view = (await client.get("/api/border-router/names")).json()
        assert [(n["name"], n["board"], n["problems"]) for n in view["names"]] == [("ha-coap-1a2b3c4d", "basil", [])]
        assert view["unregistered"] == [] and view["state"] == "running"
    services.db.close()
