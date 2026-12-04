import asyncio

import pytest

from hacoap_manager import config
from hacoap_manager.db import Database
from hacoap_manager.events import EventBus
from hacoap_manager.images import ImageLibrary
from hacoap_manager.inventory import Inventory
from hacoap_manager.updates import UpdateError, UpdateManager

from conftest import NEW_HASH, NEW_IMAGE, OLD_HASH, fast_settings


@pytest.fixture
def fleet(tmp_path):
    """An update manager with an empty inventory and NEW_IMAGE in the library."""
    class Fleet:
        pass

    f = Fleet()
    f.settings = config.Settings()
    f.db = Database(tmp_path / "test.db")
    f.events = EventBus()
    f.inventory = Inventory(f.db, f.settings, f.events, discover=None)
    f.images = ImageLibrary(tmp_path, f.db)
    f.images.add(NEW_IMAGE, "app_update.bin")
    f.updates = UpdateManager(f.db, f.images, f.inventory, f.settings, f.events)
    yield f
    f.db.close()


async def run(fleet, targets, **kwargs):
    job = fleet.updates.start(NEW_HASH, targets, **kwargs)
    return await asyncio.wait_for(fleet.updates.wait(job.id), 60)


async def test_updates_one_device(fleet, start_sim):
    server = await start_sim()
    fast_settings(fleet.settings, server)
    fleet.db.upsert_device("1a2b3c4d", address="127.0.0.1", name="tomatoes")
    events = []
    with fleet.events.subscribe() as queue:
        job = await run(fleet, [{"device_id": "1a2b3c4d"}])
        while not queue.empty():
            events.append(queue.get_nowait())

    target = job.targets[0]
    assert (job.state, target.status) == ("done", "updated"), target.message
    assert target.label == "tomatoes"
    slot0 = server.device.slots[0]
    assert slot0.info.hash == NEW_HASH and slot0.confirmed
    assert server.device.resets == 1

    device = fleet.db.device("1a2b3c4d")
    assert device["image_hash"] == NEW_HASH
    assert device["fw_version"] == NEW_HASH[:7]  # refreshed over CoAP after the update
    history = fleet.db.updates()
    assert [(h["device_id"], h["result"]) for h in history] == [("1a2b3c4d", "updated")]

    steps = [e["job"]["targets"][0]["step"] for e in events if e["type"] == "job"]
    for step in ("connecting", "uploading", "testing", "rebooting", "waiting for the device", "confirming"):
        assert step in steps


async def test_a_restarted_board_is_noticed_soon(fleet, start_sim, monkeypatch):
    # The board is gone for a while after its reset (swapping the images, joining again). Each
    # "are you back?" waits probe_timeout_s (4 s), once, on a new link: not the full timeout (10 s
    # here, twice: at connect and for the request, then again on a retry). Checked on the links
    # opened, not on the clock (a busy computer, tests run in parallel, makes any time longer).
    from hacoap_manager import updates

    probes = []

    class Recorded(updates.DeviceLink):
        async def image_states(self, retries=2):
            if self._job_target.step == "waiting for the device":
                probes.append((self.settings.timeout_s, retries))
            return await super().image_states(retries)

    server = await start_sim(reboot_s=1.5)
    fast_settings(fleet.settings, server)
    fleet.settings.mcumgr_timeout_s = 10.0
    fleet.db.upsert_device("1a2b3c4d", address="127.0.0.1", name="tomatoes")
    job = fleet.updates.start(NEW_HASH, [{"device_id": "1a2b3c4d"}])
    Recorded._job_target = job.targets[0]
    monkeypatch.setattr(updates, "DeviceLink", Recorded)
    job = await asyncio.wait_for(fleet.updates.wait(job.id), 60)
    assert (job.state, job.targets[0].status) == ("done", "updated"), job.targets[0].message
    assert probes and all(probe == (4.0, 0) for probe in probes), probes


async def test_a_device_already_running_the_image_is_left_alone(fleet, start_sim):
    server = await start_sim()
    fast_settings(fleet.settings, server)
    fleet.db.upsert_device("1a2b3c4d", address="127.0.0.1")
    await run(fleet, [{"device_id": "1a2b3c4d"}])
    job = await run(fleet, [{"device_id": "1a2b3c4d"}])
    assert job.targets[0].status == "already-current"
    assert server.device.resets == 1


async def test_a_reverted_update_fails_and_stops_the_rollout(fleet, start_sim):
    first = await start_sim(fail_boot=True)
    fast_settings(fleet.settings, first)
    try:
        second = await start_sim("::1", smp_port=first.smp_port, coap_port=first.coap_port)
    except OSError:
        pytest.skip("no IPv6 loopback")
    fleet.db.upsert_device("aaaa", address="127.0.0.1")
    fleet.db.upsert_device("bbbb", address="::1")

    job = await run(fleet, [{"device_id": "aaaa"}, {"device_id": "bbbb"}])
    assert job.state == "failed"
    assert job.targets[0].status == "failed"
    assert "reverted" in job.targets[0].message
    assert job.targets[0].failed_at == "waiting for the device"   # where the page's timeline shows it stopped
    assert job.targets[1].status == "skipped"
    assert first.device.slots[0].info.hash == OLD_HASH  # still runs the old image
    assert second.device.resets == 0
    assert [h["result"] for h in fleet.db.updates()] == ["skipped", "failed"]


async def test_a_permanent_update_isnt_reverted(fleet, start_sim):
    # A board whose firmware can't start right after a soft reset: a test is reverted, a
    # permanent image stays (it starts cleanly after the watchdog reset)
    server = await start_sim(fail_boot=True)
    fast_settings(fleet.settings, server)
    fleet.db.upsert_device("aaaa", address="127.0.0.1")
    job = await run(fleet, [{"device_id": "aaaa"}], permanent=True)
    assert job.targets[0].status == "updated", job.targets[0].message
    assert job.targets[0].message == "Updated (permanent)"
    primary = server.device.slots[0]
    assert primary.info.hash == NEW_HASH and primary.confirmed
    assert job.as_dict()["permanent"] is True


async def test_two_devices_one_after_the_other(fleet, start_sim):
    first = await start_sim()
    fast_settings(fleet.settings, first)
    try:
        second = await start_sim("::1", smp_port=first.smp_port, coap_port=first.coap_port)
    except OSError:
        pytest.skip("no IPv6 loopback")
    fleet.db.upsert_device("aaaa", address="127.0.0.1")
    fleet.db.upsert_device("bbbb", address="::1")

    job = await run(fleet, [{"device_id": "aaaa"}, {"device_id": "bbbb"}])
    assert [t.status for t in job.targets] == ["updated", "updated"], [t.message for t in job.targets]
    assert second.device.slots[0].info.hash == NEW_HASH


async def start_boards(fleet, start_sim, *fields):
    """One simulated board per 'fields' (dict), at 127.0.0.1, 127.0.0.2...: devices aaaa, bbbb..."""
    servers = []
    for i, extra in enumerate(fields):
        try:
            server = await start_sim(f"127.0.0.{i + 1}", **({"smp_port": servers[0].smp_port,
                                                           "coap_port": servers[0].coap_port} if servers else {}),
                                     **extra)
        except OSError:
            pytest.skip("only 127.0.0.1 on this computer")
        servers.append(server)
        fleet.db.upsert_device(chr(ord("a") + i) * 4, address=f"127.0.0.{i + 1}")
    fast_settings(fleet.settings, servers[0])
    return servers


async def test_the_next_board_starts_while_one_restarts(fleet, start_sim):
    # bbbb takes 1.5 s to come back: cccc is updated meanwhile. aaaa, the first, is seen back
    # before any other starts (a bad image stops at it)
    await start_boards(fleet, start_sim, {}, {"reboot_s": 1.5}, {})
    job = await run(fleet, [{"device_id": d} for d in ("aaaa", "bbbb", "cccc")])
    a, b, c = job.targets
    assert [t.status for t in job.targets] == ["updated"] * 3, [t.message for t in job.targets]
    assert b.started >= a.finished
    assert c.started < b.finished
    assert [h["result"] for h in fleet.db.updates()] == ["updated"] * 3


async def test_a_board_that_fails_once_restarted_stops_the_rest_not_the_one_updating(fleet, start_sim, monkeypatch):
    # bbbb comes back with its old image (MCUboot reverted it) while cccc updates: cccc goes
    # on to the end, dddd isn't started
    await start_boards(fleet, start_sim, {}, {"fail_boot": True}, {}, {})
    steps = fleet.updates._update_steps

    async def cccc_waits_for_bbbb(job, target, data):
        if target.device_id == "cccc":
            while job.targets[1].status != "failed":
                await asyncio.sleep(0.05)
        return await steps(job, target, data)

    monkeypatch.setattr(fleet.updates, "_update_steps", cccc_waits_for_bbbb)
    job = await run(fleet, [{"device_id": d} for d in ("aaaa", "bbbb", "cccc", "dddd")])
    assert [t.status for t in job.targets] == ["updated", "failed", "updated", "skipped"],         [t.message for t in job.targets]
    assert job.state == "failed"


async def until(condition, timeout=30):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not condition():
        assert loop.time() < end, "timed out"
        await asyncio.sleep(0.02)


async def test_cancel_stops_an_upload_in_progress(fleet, start_sim):
    # A slow upload (a lost chunk now and then): cancelled half-way, the board keeps its firmware
    server = await start_sim(drop_smp_every=4)
    fast_settings(fleet.settings, server)
    fleet.settings.mcumgr_timeout_s = 0.3
    fleet.db.upsert_device("1a2b3c4d", address="127.0.0.1", name="tomatoes")
    job = fleet.updates.start(NEW_HASH, [{"device_id": "1a2b3c4d"}])
    await until(lambda: job.targets[0].progress > 0.1)
    fleet.updates.cancel(job.id)
    await asyncio.wait_for(fleet.updates.wait(job.id), 30)
    target = job.targets[0]
    assert (job.state, target.status) == ("cancelled", "cancelled"), target.message
    assert "during its upload" in target.message and "as before" in target.message
    assert server.device.resets == 0 and server.device.slots[0].info.hash == OLD_HASH
    assert [h["result"] for h in fleet.db.updates()] == ["cancelled"]


async def test_cancel_lets_a_restarting_board_finish(fleet, start_sim):
    # bbbb restarts (3 s) while cccc uploads (slowly): a cancel then stops cccc, not bbbb
    await start_boards(fleet, start_sim, {}, {"reboot_s": 3.0}, {"drop_smp_every": 4}, {})
    fleet.settings.mcumgr_timeout_s = 0.3
    job = fleet.updates.start(NEW_HASH, [{"device_id": d} for d in ("aaaa", "bbbb", "cccc", "dddd")])
    a, b, c, d = job.targets
    await until(lambda: c.step == "uploading" and c.progress > 0.05 and b.step == "waiting for the device")
    fleet.updates.cancel(job.id)
    await asyncio.wait_for(fleet.updates.wait(job.id), 30)
    assert [t.status for t in job.targets] == ["updated", "updated", "cancelled", "cancelled"], [t.message for t in job.targets]
    assert "during its upload" in c.message and d.message == "Cancelled before it started"


async def test_a_permanent_update_waits_for_each_board(fleet, start_sim):
    # Nothing could take a permanent image back: each board is seen back before the next starts
    await start_boards(fleet, start_sim, {}, {"reboot_s": 1.0}, {})
    job = await run(fleet, [{"device_id": d} for d in ("aaaa", "bbbb", "cccc")], permanent=True)
    a, b, c = job.targets
    assert [t.status for t in job.targets] == ["updated"] * 3, [t.message for t in job.targets]
    assert b.started >= a.finished and c.started >= b.finished


async def test_going_on_after_a_failure_when_asked(fleet, start_sim):
    first = await start_sim(fail_boot=True)
    fast_settings(fleet.settings, first)
    try:
        await start_sim("::1", smp_port=first.smp_port, coap_port=first.coap_port)
    except OSError:
        pytest.skip("no IPv6 loopback")
    fleet.db.upsert_device("aaaa", address="127.0.0.1")
    fleet.db.upsert_device("bbbb", address="::1")
    job = await run(fleet, [{"device_id": "aaaa"}, {"device_id": "bbbb"}], stop_on_failure=False)
    assert [t.status for t in job.targets] == ["failed", "updated"]


async def test_an_unreachable_device_fails(fleet, start_sim):
    server = await start_sim(drop_smp_every=1)
    fast_settings(fleet.settings, server)
    fleet.db.upsert_device("1a2b3c4d", address="127.0.0.1")
    job = await run(fleet, [{"device_id": "1a2b3c4d"}])
    assert job.targets[0].status == "failed"
    assert "cannot connect" in job.targets[0].message or "no answer" in job.targets[0].message


async def test_cancel_skips_devices_not_started(fleet, start_sim):
    server = await start_sim()
    fast_settings(fleet.settings, server)
    fleet.db.upsert_device("aaaa", address="127.0.0.1")
    fleet.db.upsert_device("bbbb", address="127.0.0.1")
    job = fleet.updates.start(NEW_HASH, [{"device_id": "aaaa"}, {"device_id": "bbbb"}])
    while job.targets[0].step != "waiting for the device":
        await asyncio.sleep(0.01)
    fleet.updates.cancel(job.id)
    assert job.as_dict()["cancelling"] is True   # the page shows it at once: the rest won't start
    job = await asyncio.wait_for(fleet.updates.wait(job.id), 60)
    assert job.state == "cancelled" and job.as_dict()["cancelling"] is False
    assert job.targets[0].status == "updated"  # restarting into the new image: it finishes
    assert job.targets[1].status == "cancelled"


async def test_start_checks_its_input(fleet):
    fleet.db.upsert_device("noaddr")
    with pytest.raises(UpdateError, match="Unknown image"):
        fleet.updates.start("00" * 32, [{"device_id": "noaddr"}])
    with pytest.raises(UpdateError, match="No devices"):
        fleet.updates.start(NEW_HASH, [])
    with pytest.raises(UpdateError, match="no network address"):
        fleet.updates.start(NEW_HASH, [{"device_id": "noaddr"}])
    with pytest.raises(UpdateError, match="serial port"):
        fleet.updates.start(NEW_HASH, [{"transport": "serial"}])
    with pytest.raises(UpdateError, match="Unknown transport"):
        fleet.updates.start(NEW_HASH, [{"device_id": "noaddr", "transport": "ble"}])


async def test_one_job_at_a_time(fleet, start_sim):
    server = await start_sim()
    fast_settings(fleet.settings, server)
    fleet.db.upsert_device("1a2b3c4d", address="127.0.0.1")
    job = fleet.updates.start(NEW_HASH, [{"device_id": "1a2b3c4d"}])
    with pytest.raises(UpdateError, match="already running"):
        fleet.updates.start(NEW_HASH, [{"device_id": "1a2b3c4d"}])
    await fleet.updates.wait(job.id)


def test_simulated_fleet():
    from hacoap_manager.simdevice import fleet
    devices = fleet(24)
    assert [host for host, _ in devices][:3] == ["127.0.0.1", "127.0.0.2", "127.0.0.3"]
    assert devices[0][1].device_id == "1a2b3c4d"
    assert len({d.device_id for _, d in devices}) == 24
    assert len({d.slots[0].info.hash for _, d in devices}) == 2   # some run an older image
    assert len({d.readings() for _, d in devices}) > 12          # and their readings differ


async def test_a_stalled_upload_waits_and_can_be_cancelled(fleet, start_sim, monkeypatch):
    # The board stops answering mid-upload: the job waits for it (the page says so), and a
    # cancel during the wait stops it instead of waiting out the pauses
    server = await start_sim()
    fast_settings(fleet.settings, server)
    plain = fleet.settings.link_settings
    monkeypatch.setattr(fleet.settings, "link_settings", lambda: _with(plain(), upload_retries=1, upload_pause_s=0.3))
    fleet.db.upsert_device("1a2b3c4d", address="127.0.0.1")
    # The board stops answering a third of the way: at a set offset, not after the test saw 30 %
    # (on Linux the rest of the upload could finish between two looks, and the wait never came)
    server.device.stall_upload_at = len(NEW_IMAGE) // 3
    job = fleet.updates.start(NEW_HASH, [{"device_id": "1a2b3c4d"}])
    target = job.targets[0]

    async def until(condition):
        while not condition():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(until(lambda: target.waiting_until), 30)
    assert 0 < target.progress < 1
    assert target.step == "uploading"                  # the same step: the page's timeline stays on it
    assert job.as_dict()["targets"][0]["waiting_until"] > 0
    fleet.updates.cancel(job.id)
    job = await asyncio.wait_for(fleet.updates.wait(job.id), 30)
    assert target.status == "cancelled" and "Cancelled" in target.message and "as before" in target.message


def _with(settings, **changes):
    for name, value in changes.items():
        setattr(settings, name, value)
    return settings


async def test_a_silent_board_is_waited_for_and_updated_once_heard(fleet, start_sim, monkeypatch):
    # The board doesn't answer when its update starts (a weak link, missed polls): the job waits
    # for it, and goes on as soon as the app hears from it, instead of failing within a minute
    from hacoap_manager import updates
    monkeypatch.setattr(updates, "SILENT_RETRY_S", 30)    # longer than the test: being heard starts it
    monkeypatch.setattr(updates, "SILENT_POLL_S", 0.05)
    server = await start_sim(drop_smp_every=1)
    fast_settings(fleet.settings, server)
    fleet.settings.silent_board_wait_minutes = 5
    fleet.db.upsert_device("1a2b3c4d", address="127.0.0.1", last_seen=1.0)
    job = fleet.updates.start(NEW_HASH, [{"device_id": "1a2b3c4d"}])
    target = job.targets[0]

    async def waits():
        while not target.waiting_until:
            await asyncio.sleep(0.01)
    await asyncio.wait_for(waits(), 30)
    assert target.step == "connecting" and target.gives_up_at > target.waiting_until - 1
    assert target.status == "running"
    server.device.drop_smp_every = 0
    fleet.db.upsert_device("1a2b3c4d", last_seen=2.0)     # a push from it
    job = await asyncio.wait_for(fleet.updates.wait(job.id), 60)
    assert target.status == "updated" and target.waiting_until == 0


async def test_a_silent_board_fails_after_the_wait_or_a_cancel(fleet, start_sim, monkeypatch):
    from hacoap_manager import updates
    monkeypatch.setattr(updates, "SILENT_RETRY_S", 0.2)
    monkeypatch.setattr(updates, "SILENT_POLL_S", 0.05)
    server = await start_sim(drop_smp_every=1)
    fast_settings(fleet.settings, server)
    fleet.settings.silent_board_wait_minutes = 0.05       # 3 s
    fleet.db.upsert_device("1a2b3c4d", address="127.0.0.1")
    job = await run(fleet, [{"device_id": "1a2b3c4d"}])
    target = job.targets[0]
    assert target.status == "failed" and "waited" in target.message and target.failed_at == "connecting"

    monkeypatch.setattr(updates, "SILENT_RETRY_S", 30)
    fleet.settings.silent_board_wait_minutes = 5
    job = fleet.updates.start(NEW_HASH, [{"device_id": "1a2b3c4d"}])

    async def waits():
        while not job.targets[0].waiting_until:
            await asyncio.sleep(0.01)
    await asyncio.wait_for(waits(), 30)
    fleet.updates.cancel(job.id)
    job = await asyncio.wait_for(fleet.updates.wait(job.id), 10)
    assert job.targets[0].status == "cancelled" and "Cancelled" in job.targets[0].message
