"""Firmware updates: upload, trial boot, check, confirm, one device after the other, except that
the next device starts while one restarts into the new image (once a first device came back
with it, and not for a permanent update): seeing it back and confirming it overlaps the next
upload. A failure there stops the devices not started yet (stop_on_failure), not the one updating.

Each device goes through:
  1. connect, read its slots (already running this image: nothing to do). A board that doesn't
     answer is waited for (settings.silent_board_wait_minutes), and tried as soon as it's heard
  2. upload the image to slot 1 (skipped if it's already there)
  3. mark it for test, and reset: MCUboot swaps the images
  4. wait for the device to come back running the new image. If it comes back running the
     old one, MCUboot reverted it: the update failed and the device is as it was
  5. confirm the new image, so it stays

A device whose battery was last read under the limit (settings.min_battery_for_update) is
skipped over the air, unless it's on USB power: a flat battery mid-update leaves it running the old image, but costs
a battery change. An update job stops at the first failure unless asked to go on, so a bad
image reaches one device, not the whole fleet. A staged job also pauses after the first device, until
asked to continue. Cancelling skips the devices not started yet, and stops the one in progress
while it's still connecting or uploading (at its next chunk: it runs its firmware as before, the
partial image unused); once it's restarting into the new image, it finishes, so it's never left
half-way.
"""

import asyncio
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field, fields, replace

from .fleet import ON_USB
from .mcumgr import DeviceLink, McumgrError
from .naming import display_name

log = logging.getLogger(__name__)

SILENT_RETRY_S = 120   # a board that doesn't answer at first: tried again this often, or as soon as it's heard
SILENT_POLL_S = 2      # how often the wait looks whether the board was heard (a push, a refresh)


class UpdateError(Exception):
    pass


class Cancelled(UpdateError):
    """The update was cancelled before the board's restart: it still runs its previous firmware."""


@dataclass
class Restarted:
    """A device reset into the new image: what's left is to see it back, and confirm it."""
    old_hash: str


@dataclass
class Target:
    device_id: str    # "" for a board on USB that isn't in the inventory
    transport: str    # "udp" or "serial"
    address: str      # IPv6 address or serial port
    label: str = ""
    status: str = "queued"   # queued, running, updated, already-current, failed, skipped, cancelled
    step: str = ""
    failed_at: str = ""      # the step a failed update stopped at
    progress: float = 0.0    # upload, 0 to 1
    waiting_until: float = 0.0  # the upload stopped (no answer): tried again then (a time; 0: going on)
    gives_up_at: float = 0.0    # waiting for a board that doesn't answer at first: until then (a time)
    message: str = ""
    started: float = None
    finished: float = None


@dataclass
class UpdateJob:
    id: str
    image_hash: str
    image_version: str
    targets: list
    stop_on_failure: bool = True
    staged: bool = False     # pause after the first device
    ignore_battery: bool = False  # update devices under the battery limit too
    permanent: bool = False  # marked permanent before the reset: MCUboot never goes back to the old image
    state: str = "running"   # running, paused, done, failed, cancelled
    created: float = field(default_factory=time.time)
    cancel_requested: bool = False
    resume: asyncio.Event = field(default_factory=asyncio.Event)

    def as_dict(self):
        data = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in ("cancel_requested", "resume")}
        data["targets"] = [asdict(t) for t in self.targets]
        data["cancelling"] = self.cancel_requested and self.state in ("running", "paused")  # the page says so
        return data


class UpdateManager:
    def __init__(self, db, images, inventory, settings, events):
        self.db = db
        self.images = images
        self.inventory = inventory
        self.settings = settings
        self.events = events
        self.jobs = {}
        self._tasks = {}
        self.on_failure = None  # called with (job, target) when a device's update fails
        self.on_success = None  # called with (job, target) when it succeeds (or it already ran the image)

    def running_job(self):
        return next((j for j in self.jobs.values() if j.state in ("running", "paused")), None)

    def start(self, image_hash, targets, stop_on_failure=True, staged=False, console=None, ignore_battery=False,
              permanent=False):
        """Starts an update job. 'targets' are dicts with device_id, and transport ("udp" by
        default) or serial_port. 'permanent': the image is marked permanent before the reset, not
        for a test, so a first start that fails isn't reverted (for boards whose firmware can't
        start right after a soft reset: the watchdog resets it, and it starts cleanly then)."""
        if self.running_job() is not None:
            raise UpdateError("An update is already running")
        image = self.db.image(image_hash)
        data = self.images.data(image_hash)
        if image is None or data is None:
            raise UpdateError("Unknown image")
        if not targets:
            raise UpdateError("No devices selected")

        job_targets = []
        for item in targets:
            device_id = item.get("device_id", "")
            transport = item.get("transport", "udp")
            if transport == "serial":
                address = item.get("serial_port", "")
                if not address:
                    raise UpdateError("A USB update needs a serial port")
                if console is not None and console.port == address:
                    raise UpdateError(f"The console has {address} open: close it first")
            elif transport == "udp":
                device = self.db.device(device_id)
                if device is None or not device["address"]:
                    raise UpdateError(f"{device_id or 'Device'} has no network address")
                address = device["address"]
            else:
                raise UpdateError(f"Unknown transport {transport!r}")
            device = self.db.device(device_id) if device_id else None
            label = (display_name(device) if device else device_id) or f"USB {address}"
            job_targets.append(Target(device_id, transport, address, label=label))

        job = UpdateJob(uuid.uuid4().hex[:12], image_hash, image["version"], job_targets, stop_on_failure,
                        staged=staged and len(job_targets) > 1, ignore_battery=ignore_battery, permanent=permanent)
        self.jobs[job.id] = job
        self._tasks[job.id] = asyncio.create_task(self._run(job, data))
        self._publish(job)
        return job

    def cancel(self, job_id):
        job = self.jobs.get(job_id)
        if job is None:
            raise UpdateError("Unknown job")
        job.cancel_requested = True
        job.resume.set()
        self._publish(job)
        return job

    def resume(self, job_id):
        """Lets a staged job go on with the rest of the devices."""
        job = self.jobs.get(job_id)
        if job is None or job.state != "paused":
            raise UpdateError("This update isn't waiting")
        job.resume.set()
        return job

    async def wait(self, job_id):
        task = self._tasks.get(job_id)
        if task is not None:
            await task
        return self.jobs[job_id]

    def _publish(self, job):
        self.events.publish("job", job=job.as_dict())

    async def _run(self, job, data):
        finishing = []  # devices restarting into the new image while the next one updates
        for target in job.targets:
            failed = any(t.status == "failed" for t in job.targets)
            if job.cancel_requested:
                target.status, target.message = "cancelled", "Cancelled before it started"
            elif failed and job.stop_on_failure:
                target.status, target.message = "skipped", "Skipped: an earlier device failed"
            elif (low := self._low_battery(job, target)) is not None:
                target.status, target.message = "skipped", (
                    f"Skipped: battery at {low} %, under {self.settings.min_battery_for_update} %. Replace or "
                    "charge it, or start the update with \"update low batteries too\"")
            else:
                # The next device starts while this one restarts, once a device runs the image:
                # the first is seen back before any other starts, so a bad image stops at it. Not
                # for a permanent update, which nothing could take back.
                proven = any(t.status in ("updated", "already-current") for t in job.targets)
                task = await self._update_target(job, target, data, overlap=proven and not job.permanent)
                if task is not None:
                    finishing.append(task)
            if target.status in ("cancelled", "skipped") and target.started is None:  # never started (those that did: recorded)
                self._record(job, target)
            self._publish(job)
            failed = any(t.status == "failed" for t in job.targets)
            if job.staged and target is job.targets[0] and not failed and not job.cancel_requested:
                job.state = "paused"  # check the first device, then continue
                self._publish(job)
                await job.resume.wait()
                job.state = "running"
                self._publish(job)
        await asyncio.gather(*finishing)
        failed = any(t.status == "failed" for t in job.targets)
        job.state = "cancelled" if job.cancel_requested else ("failed" if failed else "done")
        self._publish(job)

    def _low_battery(self, job, target):
        """The device's last battery reading if it's under the limit for an over-the-air update."""
        limit = self.settings.min_battery_for_update
        if job.ignore_battery or not limit or target.transport != "udp" or not target.device_id:
            return None  # over USB, the board runs from USB power
        device = self.db.device(target.device_id)
        if device and device["power"] in ON_USB:
            return None  # plugged in: it can't run flat mid-update
        battery = device["battery"] if device else None
        return battery if battery is not None and battery < limit else None

    def _record(self, job, target):
        self.db.add_update(job.id, target.device_id or f"usb:{target.address}", target.transport, job.image_hash,
                           job.image_version, target.started or time.time(), target.finished or time.time(),
                           target.status, target.message)

    def _step(self, job, target, step):
        target.step = step
        self._publish(job)

    async def _update_target(self, job, target, data, overlap=False):
        """Updates one device. With 'overlap', returns once it's reset into the new image: a task
        sees it back and confirms it (or None when it's already over)."""
        target.status = "running"
        target.started = time.time()
        try:
            result = await self._update_when_heard(job, target, data)
        except Exception as exc:  # noqa: BLE001 - reported (_failed), and the next device can go on
            self._failed(target, exc)
        else:
            if isinstance(result, Restarted):
                finishing = self._finish_target(job, target, result.old_hash)
                if overlap:
                    return asyncio.create_task(finishing)
                await finishing
                return None
            target.status, target.message = result
        await self._target_done(job, target)
        return None

    async def _finish_target(self, job, target, old_hash):
        try:
            target.status, target.message = await self._finish_steps(job, target, old_hash)
        except Exception as exc:  # noqa: BLE001 - as above
            self._failed(target, exc)
        await self._target_done(job, target)

    def _failed(self, target, exc):
        if isinstance(exc, Cancelled):
            target.status, target.message = "cancelled", str(exc)
            return
        if not isinstance(exc, (McumgrError, UpdateError, OSError)):
            log.error("update of %s", target.label, exc_info=exc)
            exc = f"Unexpected error: {exc}"
        target.status, target.message, target.failed_at = "failed", str(exc), target.step

    async def _target_done(self, job, target):
        target.step = ""
        target.finished = time.time()
        self._record(job, target)
        if target.status == "failed" and self.on_failure is not None:
            try:
                self.on_failure(job, target)
            except Exception:  # noqa: BLE001 - an alert is a nicety, never a reason to stop
                log.exception("update failure alert")
        if target.device_id and target.status in ("updated", "already-current") and self.on_success is not None:
            try:
                self.on_success(job, target)
            except Exception:  # noqa: BLE001 - as above
                log.exception("update success")
        if target.device_id and target.status in ("updated", "already-current"):
            self.db.upsert_device(target.device_id, image_hash=job.image_hash, image_version=job.image_version,
                                  last_seen=time.time())
            if target.transport == "udp":
                try:
                    await self.inventory.refresh(target.device_id)  # the new firmware version
                except Exception:  # noqa: BLE001 - best effort
                    pass

    async def _update_when_heard(self, job, target, data):
        """The update's steps. A board that doesn't answer at first (nothing changed on it yet) is
        waited for, up to settings.silent_board_wait_minutes: tried again every SILENT_RETRY_S, or as
        soon as the app hears from it (a push, a refresh). A board on a weak link misses a few polls
        in a row now and then, and answers a minute later."""
        wait_s = self.settings.silent_board_wait_minutes * 60 if target.transport == "udp" and target.device_id else 0
        gives_up_at = time.time() + wait_s
        while True:
            try:
                return await self._update_steps(job, target, data)
            except McumgrError as exc:
                if target.step != "connecting" or "no answer" not in str(exc):
                    raise
                if time.time() >= gives_up_at:
                    if wait_s:
                        raise McumgrError(f"{exc} (waited {wait_s / 60:.0f} min for it)") from exc
                    raise
                await self._wait_to_be_heard(job, target, gives_up_at)

    async def _wait_to_be_heard(self, job, target, gives_up_at):
        seen_before = self._last_seen(target)
        next_try = min(gives_up_at, time.time() + SILENT_RETRY_S)
        target.waiting_until, target.gives_up_at = next_try, gives_up_at
        self._publish(job)
        try:
            while time.time() < next_try:
                if job.cancel_requested:
                    raise Cancelled("Cancelled while waiting for the board to answer: it runs its firmware as before")
                if self._last_seen(target) > seen_before:
                    break   # it answered something: try now
                await asyncio.sleep(min(SILENT_POLL_S, max(0.0, next_try - time.time())))
        finally:
            target.waiting_until = 0.0
            self._publish(job)
        device = self.db.device(target.device_id)
        if device is not None and device["address"]:
            target.address = device["address"]   # it may have come back with another address

    def _last_seen(self, target):
        device = self.db.device(target.device_id)
        return (device["last_seen"] or 0) if device is not None else 0

    async def _update_steps(self, job, target, data):
        """Steps 1 to 3, to the reset: Restarted, or (status, message) when there's nothing to do."""
        settings = self.settings.link_settings()
        self._step(job, target, "connecting")
        async with DeviceLink(target.transport, target.address, settings) as link:
            slots = {s.slot: s for s in await link.image_states()}
            running = slots.get(0)
            if running is not None and running.hash == job.image_hash and running.confirmed:
                return "already-current", "Already running this image"
            old_hash = running.hash if running is not None else ""

            staged = slots.get(1)
            if job.cancel_requested:
                raise Cancelled("Cancelled before its upload: it runs its firmware as before")
            if staged is None or staged.hash != job.image_hash:
                self._step(job, target, "uploading")
                last = [0.0]

                def progress(offset, size):
                    if job.cancel_requested and offset < size:  # before its restart: stopping changes nothing on it
                        raise Cancelled(f"Cancelled during its upload ({round(100 * offset / size)} %): it runs its "
                                        "firmware as before")
                    target.progress = offset / size
                    if target.waiting_until:
                        target.waiting_until = 0.0
                        self._publish(job)
                    if target.progress - last[0] >= 0.01 or offset == size:
                        last[0] = target.progress
                        self._publish(job)

                def waiting(offset, pause_s):
                    if job.cancel_requested:
                        raise Cancelled(f"Cancelled: the board had stopped answering at {offset} of {len(data)} bytes; "
                                        "it runs its firmware as before")
                    target.waiting_until = time.time() + pause_s
                    self._publish(job)

                await link.upload(data, progress, waiting)
                slots = {s.slot: s for s in await link.image_states()}
                if slots.get(1) is None or slots[1].hash != job.image_hash:
                    raise UpdateError("The image isn't in slot 1 after the upload")
            target.progress = 1.0
            if job.cancel_requested:  # the last moment it changes nothing: the image waits, unused
                raise Cancelled("Cancelled before its restart: it runs its firmware as before (the new image "
                                "is on it, unused)")

            self._step(job, target, "making it permanent" if job.permanent else "testing")
            await link.test(job.image_hash, permanent=job.permanent)
            self._step(job, target, "rebooting")
            await link.reset()
        return Restarted(old_hash)

    async def _finish_steps(self, job, target, old_hash):
        """Steps 4 and 5: back with the new image, and confirmed."""
        settings = self.settings.link_settings()
        self._step(job, target, "waiting for the device")
        await self._wait_for_new_image(target, job.image_hash, old_hash, settings)

        self._step(job, target, "confirming")
        async with DeviceLink(target.transport, target.address, settings) as link:
            slots = {s.slot: s for s in await link.confirm()}
        if slots.get(0) is None or slots[0].hash != job.image_hash or not slots[0].confirmed:
            raise UpdateError("The device didn't confirm the new image")
        return "updated", "Updated (permanent)" if job.permanent else "Updated and confirmed"

    async def _wait_for_new_image(self, target, image_hash, old_hash, settings):
        """Waits until the device runs the new image (slot 0) after the reset. It's asked often,
        each time briefly (probe_timeout_s), on a new link: while it swaps the images and joins
        the network again, a long wait for each answer only noticed it was back half a minute late."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.reboot_timeout_s
        probe = replace(settings, timeout_s=min(settings.timeout_s, settings.probe_timeout_s))
        await asyncio.sleep(1.0)  # the device takes a moment to reset
        last_error = "no answer"
        while loop.time() < deadline:
            try:
                async with DeviceLink(target.transport, target.address, probe) as link:
                    slots = {s.slot: s for s in await link.image_states(retries=0)}
            except McumgrError as exc:
                last_error = str(exc)
                await asyncio.sleep(1.0)
                continue
            running, staged = slots.get(0), slots.get(1)
            if running is not None and running.hash == image_hash:
                return
            if staged is not None and staged.hash == image_hash and staged.pending:
                await asyncio.sleep(1.0)  # hasn't reset yet
                continue
            raise UpdateError("The device came back running its previous image: MCUboot reverted the update "
                              "(the new image failed to start, or isn't signed with this board's key)")
        raise UpdateError(f"The device didn't come back within {self.settings.reboot_timeout_s:.0f} s ({last_error})")
