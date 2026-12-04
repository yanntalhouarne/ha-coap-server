# Next steps (updated 2026-12-01)

Start here when you come back. To pick up with Claude, say: *"Resume from docs/NEXT-STEPS.md"*.

## Where things stand

| What | State |
|---|---|
| Boards | Nine in use: ha-coap-1, 2, 3, 4, 5, 7, 9, 10 and 11. **Every bootloader has your own key** (flashed over SWD on 2026-11-30): updates are signed with your key. All run **1.0.306** (22cf1ef: a beep after 30 min without a network, how the parent heard it in `diag`); ha-coap-9 took five tries on Dec 1 (four "no answer": the weakest link in the fleet, -79 dBm). ha-coap-1 is a Rev 1 board; ha-coap-2 has all its LEDs fitted, ha-coap 4 only the USR one (both drain faster). **Every board's soil reads 100 %**: sensors not in soil, unplugged, or uncalibrated |
| Network | The border router is the Docker container `otbr` on the server, its transmit power kept at +8 dBm by the fleet manager. ha-coap-9 and -10 are in the bedroom, with a router dongle there. **Router changes jumped on Nov 30 and Dec 1** (17 and 23 a day, against 0 to 3 before; 26 to 30 dropouts a day), the days of the updates, the transmit power change and the name registry restart: the Network tab's changes now show per day whether it settles |
| Server | The VM `hacoap` (LAN 192.168.50.178, ZeroTier 10.243.120.130) runs the fleet manager (always on, deployed from `fleet-manager`) and the border router. See `manager/README.md` → Running it on a server, and Reaching the server |
| Home Assistant | The [HA CoAP integration](https://github.com/yanntalhouarne/ha-coap-integration): v2.6.0 is tagged (Needs attention, the fleet manager's alerts as Repairs, unknown readings, Battery voltage) |
| `main` | Merged from `fleet-manager` on 2026-11-13 (4b6a857); `fleet-manager` has moved on a long way since: a pull request merges it (Fleet manager 0.2.0) |

## Next, in order

1. **Watch the network settle** for a day without updates: the Network tab → **changes** → Per day. Changes with a cause (after an update or a restart, a router gone, several boards at once) are grey and no longer count toward the "changed routers" alert. If changes down to the link stay over about 10 a day, try the border router's transmit power back at its default (Settings → Network and timing → empty) for a day, and compare.
2. **The firmware of Dec 1** (Builds → Production → Build, then Updates, when you choose): what the watchdog caught (ha-coap-7 and -11 restarted by the watchdog on Nov 30, with no clue why) and each board's radio counters (frames sent again, lost, a busy channel, attach attempts), on its page. Needs no Home Assistant change. A board that doesn't answer when its update starts is now waited for, up to 30 minutes (Settings → **Wait for a silent board**).
3. **The soil sensors:** put them in the soil (or plug them in), then calibrate each (its page → Settings on the board → **Calibrate the soil sensor…**). Until then the **stuck sensor** alerts say which ones still read 100 %.
4. **Set the plants up** (Devices → More → **Set up the plants…**: names, rooms, targets and tanks on one form; care tasks on each plant's page).
5. **Dismiss** the old watchdog alerts of ha-coap-7 and -11 once read; mark the image the fleet runs as the **release** (Images).

## Not tried on the real hardware yet

- Adding boards over the air, and moving the network to another channel (Border router tab): tested only against a simulated border router.
- An update over USB.
- The console over the air (a **Log over the air** build).
- The watchdog's record (`wdt` in `diag`): whether the nRF52840's RAM keeps it through a watchdog reset is only known once a board on the Dec 1 firmware has one.

## Still to decide

- **PSKd:** left as it is for now (your call, 2026-11-11).
- **A new firmware version only when the firmware changes** (raised 2026-12-03, kept as it is for the update speed tests): today any commit, even one to the web app only, makes a new image. The version's patch level is the whole repository's commit count (`application/CMakeLists.txt`), the image carries the commit's ID (`GIT_COMMIT_HASH`), and the app's **Build** says "already built" only when the whole repository's commit is unchanged (`manager/hacoap_manager/builds.py`, `recipe`). The way to do it: take the count and the ID from the last commit that touched the firmware (`application/`, the build scripts, `external/`), in all three places. The count would then drop (about 1.0.108 instead of 1.0.343): bump `VERSION`'s minor to 1.1 at the same time so the numbers keep going up.
- **Rev 2.1 hardware:** remove the power LED and rework SW2/R36 (about 1.3 mA together, about 100 times what the firmware draws: they decide the battery life).
- **Current measurement:** a PPK2 or a µA meter would confirm the power review's estimates (`docs/firmware/ha-coap-node-power-review.pdf`). The dashboard's **Battery drain by firmware** gives the real drain meanwhile.

## Housekeeping left

- This repository's old branches were deleted on 2026-12-01; the two never merged (`updatehub`, `updatehub-2`) are kept on the main PC as `archive/updatehub` and `archive/updatehub-2`. The integration's repository still has old ones: `branch`, `hacs-repo`, `main`, `new-setup`, `signed-temperature`, `v2`, `v2.1`, `zeroconf_discovery`.
- The integration's tag `v2.1.2` was pushed by mistake (it's v2.1.1's commit): never publish it; delete it on GitHub (Tags).

## Where the details are

- The firmware: `README.md` (building, flashing, joining, the CoAP API, pushes, settings, updates, restarts and crashes).
- The fleet manager: `manager/README.md`, its changes in `manager/CHANGELOG.md`, and how it was planned in `docs/FLEET-MANAGER-PLAN.md`.
- The reviews: `docs/hardware/` and `docs/firmware/` (PDF).
