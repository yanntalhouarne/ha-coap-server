# Next steps (updated 2026-11-15)

Start here when you come back. To pick up with Claude, say: *"Resume from docs/NEXT-STEPS.md"*.

## Where things stand

| What | State |
|---|---|
| Boards | Five in use (ha-coap-3, -7, -9, -10, -11), all on the newest firmware (d17066d, image 03de8c17, Production profile). Boards 4 and 5 are off. Their bootloaders still have **MCUboot's development key**: updates must be signed with it (the Builds tab chooses it). **ha-coap-10 has been offline since 2026-11-13 21:57**: its battery read 0 % all week (not measured), so it probably ran flat unseen. **Every board's soil reads 100 %** (40 to 95 mV from the sensor) and always has: sensors not in soil, unplugged, or uncalibrated |
| Server | The VM `hacoap` (LAN 192.168.50.178, ZeroTier 10.243.120.130) runs the fleet manager (always on, deployed from `fleet-manager`) and the Thread border router (Docker container `otbr`, its radio dongle passed through from the Proxmox host). See `manager/README.md` → Running it on a server, and Reaching the server |
| Home Assistant | The [HA CoAP integration](https://github.com/yanntalhouarne/ha-coap-integration) v2.5.0 (released 2026-11-13; **v2.6.0 tagged 2026-11-15, to publish**: Needs attention, the fleet manager's alerts as Repairs, unknown readings, Battery voltage): the boards, their pushes, the fleet manager's firmware updates, tanks, battery forecasts, care tasks, each board's round trip, and the plant card |
| `main` | Merged from `fleet-manager` on 2026-11-13 (4b6a857); `fleet-manager` has moved on since (the Devices tab, the stuck sensor alert) |
| `fleet-manager` | Where the work goes on (the server deploys from it), merged into `main` by pull request now and then |

## Next, in order

1. **Roll out the firmware of 2026-11-15** (c085098: a sensor it can't read is sent as unknown, not 0; `diag` gives the battery's voltage and the failed sensors). Order: publish integration **v2.6.0** and restart Home Assistant first (older versions would show 255 %), then Builds → Production, **sign with: the development key** → Build, then Updates.
2. **ha-coap-10:** charge it or plug it in on USB, and check its battery wire (its level read 0 % all week while it ran).
3. **The soil sensors:** put them in the soil (or plug them in), then calibrate each (its page → Settings on the board → **Calibrate the soil sensor…**). Until then the **stuck sensor** alerts say which ones still read 100 %.
4. **Set the plants up** (Devices → More → **Set up the plants…**: names, rooms, targets and tanks on one form; care tasks on each plant's page), so they show in the fleet manager and in Home Assistant.
5. **Ping all** once (Network tab), and set **Ping every** (Settings → Network and timing) to fill the round trip charts and Home Assistant's Round trip sensors.
6. **At a board visit, with a J-Link**: flash each board's bootloader made with your own key (Builds tab → Flash a board over SWD, a build signed with your key). From then on, its updates are signed with your key, and anyone with MCUboot's public development key can no longer update it.

## Not tried on the real hardware yet

- Flashing over SWD with a J-Link (no J-Link has been attached).
- Adding boards over the air, and moving the network to another channel (Border router tab): tested only against a simulated border router.
- An update over USB.
- The console over the air (a **Log over the air** build).

## Still to decide

- **PSKd:** left as it is for now (your call, 2026-11-11).
- **Rev 2.1 hardware:** remove the power LED and rework SW2/R36 (about 1.3 mA together, about 100 times what the firmware draws: they decide the battery life).
- **Current measurement:** a PPK2 or a µA meter would confirm the power review's estimates (`docs/firmware/ha-coap-node-power-review.pdf`). The dashboard's **Battery drain by firmware** gives the real drain meanwhile.

## Housekeeping left

- Old branches, all merged into `main` (or abandoned): `build-issue`, `mcu-boot-usb-dual-slots`, `mcu-mgr-udp-ota`, `pwm_integration`, `claude`, `updatehub` and `updatehub-2` (never merged). In the integration's repository: `branch`, `hacs-repo`, `main`, `new-setup`, `signed-temperature`, `v2`, `v2.1`, `zeroconf_discovery`.
- The integration's tag `v2.1.2` was pushed by mistake (it's v2.1.1's commit): never publish it; delete it on GitHub (Tags).
- The macOS run of the fleet manager's tests fails now and then (since 2026-11-10, also on commits that change no code): a flaky test, not found yet. Rerunning the job passes. Since 2026-11-13 CI shows a failing test as an annotation (its name and why), readable without the job's log: the next failure names it.

## Where the details are

- The firmware: `README.md` (building, flashing, joining, the CoAP API, pushes, settings, updates).
- The fleet manager: `manager/README.md`, its changes in `manager/CHANGELOG.md`, and how it was planned in `docs/FLEET-MANAGER-PLAN.md`.
- The reviews: `docs/hardware/` and `docs/firmware/` (PDF).
