import asyncio

import pytest

from hacoap_manager import mcuboot
from hacoap_manager.mcumgr import DeviceLink, LinkSettings, McumgrError

from conftest import NEW_HASH, NEW_IMAGE, OLD_HASH


def settings_for(server, **overrides):
    return LinkSettings(**{"udp_port": server.smp_port, "timeout_s": 0.5, **overrides})


async def test_reads_the_slots(start_sim):
    server = await start_sim()
    async with DeviceLink("udp", "127.0.0.1", settings_for(server)) as link:
        slots = await link.image_states()
    assert len(slots) == 1
    assert (slots[0].slot, slots[0].version, slots[0].hash) == (0, "1.0.0", OLD_HASH)
    assert slots[0].active and slots[0].confirmed


async def test_upload_test_reset_confirm(start_sim):
    server = await start_sim()
    settings = settings_for(server)
    offsets = []
    async with DeviceLink("udp", "127.0.0.1", settings) as link:
        await link.upload(NEW_IMAGE, lambda offset, size: offsets.append(offset))
        slots = {s.slot: s for s in await link.image_states()}
        assert slots[1].hash == NEW_HASH and not slots[1].pending
        slots = {s.slot: s for s in await link.test(NEW_HASH)}
        assert slots[1].pending
        await link.reset()
    assert offsets[-1] == len(NEW_IMAGE)
    assert offsets == sorted(offsets)

    import asyncio
    await asyncio.sleep(0.5)  # the simulator's reboot
    async with DeviceLink("udp", "127.0.0.1", settings) as link:
        slots = {s.slot: s for s in await link.image_states()}
        assert slots[0].hash == NEW_HASH and not slots[0].confirmed
        slots = {s.slot: s for s in await link.confirm()}
        assert slots[0].confirmed


async def test_upload_resumes_after_lost_packets(start_sim):
    server = await start_sim(drop_smp_every=4)
    async with DeviceLink("udp", "127.0.0.1", settings_for(server, timeout_s=0.3)) as link:
        await link.upload(NEW_IMAGE)
    assert server.device.slots[1].info.hash == NEW_HASH


async def test_a_lost_chunk_is_sent_again_after_a_few_round_trips(start_sim):
    # The simulator answers in about a millisecond: a lost chunk is sent again after the
    # shortest wait (upload_timeout_min_s), not after the full timeout (10 s here)
    server = await start_sim(drop_smp_every=6)
    settings = settings_for(server, timeout_s=10.0, upload_timeout_min_s=0.05)
    loop = asyncio.get_running_loop()
    start = loop.time()
    async with DeviceLink("udp", "127.0.0.1", settings) as link:
        await link.upload(NEW_IMAGE)
    assert server.device.slots[1].info.hash == NEW_HASH
    assert loop.time() - start < 5.0  # 10 s for each lost chunk before


def test_the_chunk_wait_follows_the_round_trips():
    link = DeviceLink("udp", "::1", LinkSettings(timeout_s=10.0))
    assert link._chunk_timeout([], 0) == 10.0                # nothing known yet: the full timeout
    assert link._chunk_timeout([0.4] * 5, 0) == 2.0          # 4 x 0.4 s is under the 2 s floor
    assert link._chunk_timeout([1.0, 1.0, 9.0], 0) == 4.0    # the median: one slow answer doesn't count
    assert link._chunk_timeout([0.4] * 5, 1) == 4.0          # twice as long after each timeout in a row
    assert link._chunk_timeout([0.4] * 5, 3) == 10.0         # timeout_s at most


async def test_a_late_answer_is_not_an_error(start_sim):
    # A board waking up after a reset answers an earlier request late, on the same socket
    server = await start_sim()
    async with DeviceLink("udp", "127.0.0.1", settings_for(server)) as link:
        await link.image_states()
        server.device.late_smp_replies = 1
        slots = await link.image_states()
        assert slots[0].hash == OLD_HASH
        server.device.late_smp_replies = 1
        await link.upload(NEW_IMAGE)
    assert server.device.slots[1].info.hash == NEW_HASH and server.device.late_smp_replies == 0


async def test_upload_gives_up_when_the_device_is_gone(start_sim):
    server = await start_sim()
    async with DeviceLink("udp", "127.0.0.1", settings_for(server, timeout_s=0.2, first_upload_timeout_s=0.2,
                                                                 upload_retries=1)) as link:
        server.device.drop_smp_every = 1  # everything is lost from now on
        with pytest.raises(McumgrError, match="no answer"):
            await link.upload(NEW_IMAGE)


async def test_upload_waits_for_a_board_that_stopped_answering(start_sim):
    # Mid-way, the board stops answering (its parent's link is weak) for longer than the quick
    # retries: the upload pauses and goes on from where it got to
    server = await start_sim()
    stopped, waits = [], []

    def progress(offset, size):
        if not stopped and offset > size // 3:
            stopped.append(offset)
            server.device.drop_smp_every = 1

    def waiting(offset, pause_s):
        waits.append((offset, pause_s))
        if len(waits) == 2:
            server.device.drop_smp_every = 0  # it hears us again

    settings = settings_for(server, timeout_s=0.2, upload_retries=1, upload_pause_s=0.1, upload_stall_s=10)
    async with DeviceLink("udp", "127.0.0.1", settings) as link:
        await link.upload(NEW_IMAGE, progress, waiting)
    assert server.device.slots[1].info.hash == NEW_HASH
    assert [offset for offset, _ in waits] == [stopped[0]] * 2   # from where it got to, not from the start
    assert [pause for _, pause in waits] == [0.1, 0.2]           # longer each time


async def test_upload_gives_up_after_waiting(start_sim):
    server = await start_sim()

    def progress(offset, size):
        if offset > size // 3:
            server.device.drop_smp_every = 1  # gone for good

    waits = []
    settings = settings_for(server, timeout_s=0.1, upload_retries=1, upload_pause_s=0.1, upload_stall_s=0.5)
    async with DeviceLink("udp", "127.0.0.1", settings) as link:
        with pytest.raises(McumgrError, match="stopped at .* no answer"):
            await link.upload(NEW_IMAGE, progress, lambda offset, pause: waits.append(pause))
    assert 1 <= len(waits) <= 3 and sum(waits) <= 0.5


async def test_a_waiting_upload_can_be_stopped(start_sim):
    server = await start_sim()

    def progress(offset, size):
        if offset > size // 3:
            server.device.drop_smp_every = 1

    def waiting(offset, pause_s):
        raise RuntimeError("cancelled")

    settings = settings_for(server, timeout_s=0.1, upload_retries=1, upload_pause_s=5, upload_stall_s=60)
    async with DeviceLink("udp", "127.0.0.1", settings) as link:
        with pytest.raises(RuntimeError, match="cancelled"):
            await asyncio.wait_for(link.upload(NEW_IMAGE, progress, waiting), 5)


async def test_refused_upload_is_an_error(start_sim):
    server = await start_sim()
    not_an_image = b"\x00" * 4000
    async with DeviceLink("udp", "127.0.0.1", settings_for(server)) as link:
        with pytest.raises(McumgrError, match="refused"):
            await link.upload(not_an_image)


async def test_test_with_an_unknown_hash_is_an_error(start_sim):
    server = await start_sim()
    async with DeviceLink("udp", "127.0.0.1", settings_for(server)) as link:
        with pytest.raises(McumgrError):
            await link.test("00" * 32)


def test_unknown_transport():
    with pytest.raises(ValueError):
        DeviceLink("ble", "x")


async def test_upload_chunks_fit_the_mtu(start_sim):
    server = await start_sim()
    sizes = []
    original = server.device.handle_smp

    def record(frame):
        sizes.append(len(frame))
        return original(frame)

    server.device.handle_smp = record
    async with DeviceLink("udp", "127.0.0.1", settings_for(server, udp_mtu=600)) as link:
        await link.upload(mcuboot.build_image(b"y" * 5000))
    assert max(sizes) <= 600 - 28  # IPv4 + UDP headers (IPv6 would be 48)
    assert max(sizes) > 400       # and they're not needlessly small
