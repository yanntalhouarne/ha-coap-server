# Next steps (updated 2026-12-04)

Start here when you come back. To pick up with Claude, say: *"Resume from docs/NEXT-STEPS.md"*.

## Where things stand

| What | State |
|---|---|
| Boards | Nine in use: ha-coap-1, 2, 3, 4, 5, 7, 9, 10 and 11, all in one room since Dec 3 (ha-coap-4 and -10 a little further away). **Every bootloader has your own key** (flashed over SWD on 2026-11-30): updates are signed with your key. Firmware: **1.1.345** on all nine (Dec 4). ha-coap-1 is a Rev 1 board (bad D2, noted on it) and drains about 4 % a day, ten times the others: about 3 weeks left (the dashboard's low battery). ha-coap-2 has all its LEDs fitted, ha-coap-4 only the USR one. **Every board's soil reads 100 %**: sensors not in soil, unplugged, or uncalibrated |
| Updates | About 3 min 40 s per board on a good link; ha-coap-9 loses about one chunk in three even in the same room (6½ minutes). From the second board on, the next board uploads while the one before restarts. See `manager/README.md`, Firmware → Update boards |
| Network | The border router is the Docker container `otbr` on the server, its transmit power kept at +8 dBm by the fleet manager |
| Server | The VM `hacoap` (LAN 192.168.50.178, ZeroTier 10.243.120.130) runs the fleet manager (always on, deployed from `fleet-manager`; HTTPS for phones on 8711), the border router, and Prometheus with Grafana (`monitoring/`). Backups go nightly to TrueNAS, then Google Drive. See `manager/README.md` → Running it on a server, and Reaching the server |
| Home Assistant | The [HA CoAP integration](https://github.com/yanntalhouarne/ha-coap-integration) v2.6.1. Its firmware updates now offer the newest build when no release image is marked; the fleet manager's page in it has Settings → Firmware |
| `main` | Fleet manager 0.2.0 released on 2026-12-01; pull request #11 merged on 2026-12-04 (3cbd618: faster updates, the new-firmware notice and alert, Cancel mid-upload, the version rule). `fleet-manager` has moved on since (Dec 4, "Easier to use": one layout with a sidebar, short alerts, plant cards that say what to do, Settings in pages, read-first cards, the Devices list's side panel, one Firmware page, the app's own dialogs, buttons on phone notifications, a reading font; then **Ask**, the AI assistant, and the MCP server for Claude Desktop and Claude Code): a pull request merges it when you're ready, and CI checks it on Windows, macOS and Linux |

## Next, in order

1. **Try the new layout on the phone:** the bottom bar and **Menu**, a plant's **Water**, and a notification's buttons (**Water now**, **Snooze 1 day**: on Android; an iPhone shows none). Then click **Build** (Firmware → Build): it should say "Already built" (nothing changed in the firmware since 1.1.345).
2. **ha-coap-1's battery:** measure its sleep current against a Rev 2 board (a µA meter or a PPK2). D2, or something else on the Rev 1 layout, is the likely cause.
3. **ha-coap-9's link:** why it loses so many chunks (the network map: its signal, its parent, its route). A router closer to it, or its antenna's position, would help its updates and its battery.
4. **The soil sensors:** put them in the soil (or plug them in), then calibrate each (its page → Settings on the board → **Calibrate the soil sensor…**). Until then the **stuck sensor** alerts say which ones still read 100 %.
5. **Set the plants up** (Devices → More → **Set up the plants…**: names, rooms, targets and tanks on one form; care tasks on each plant's page), and the **weather** (Settings → Weather: the town the plants are in) if it isn't set.
6. **Try Ask, the AI assistant:** Settings → **AI assistant**: choose the service, paste an API key (from the service's console, billed per question: a subscription doesn't cover it), **Check**, pick a model, **Save**, then ask on the **Ask** page. Ask only reads.
7. **Try Claude Desktop or Claude Code on the fleet:** Settings → AI assistant → **Claude Desktop and Claude Code** → **Make a key**, then **Setup for Windows** (Claude Code in one go), or the command (Claude Code) or the config (Claude Desktop, with Node.js) it shows, with the server's address. Ask Claude which plants need water; try **water_plant** on one that does.
8. **On your phone** (if not done): install the app from its secure address, and turn on notifications (Settings → Notifications). See `manager/README.md`, Installing it on a phone.
9. **The pull request** `fleet-manager` → `main` once all of the above works.

## Not tried on the real hardware yet

- Adding boards over the air, and moving the network to another channel (Border router tab): tested only against a simulated border router.
- An update over USB.
- The buttons on phone notifications (Water now, Snooze 1 day, Dismiss): tried in a computer's browser only.
- The AI assistant with a real service: tested with simulated Claude, OpenAI-format and Gemini answers, and in the browser against a fake service.
- The MCP server with Claude Desktop or Claude Code: tested with the official MCP SDK's client (both protocol versions), not with Claude's apps or the mcp-remote bridge.
- The console over the air (a **Log over the air** build).
- Flashing over SWD from the app (Firmware → Build): the boards were flashed with `scripts/flash-swd.ps1` instead.
- The watchdog's record (`wdt` in `diag`): whether the nRF52840's RAM keeps it through a watchdog reset is only known once a board on the Dec 1 firmware has one.

## Still to decide

- **PSKd:** left as it is for now (your call, 2026-11-11).
- **Rev 2.1 hardware:** remove the power LED and rework SW2/R36 (about 1.3 mA together, about 100 times what the firmware draws: they decide the battery life).
- **Current measurement:** a PPK2 or a µA meter would confirm the power review's estimates (`docs/firmware/ha-coap-node-power-review.pdf`). The dashboard's **Battery drain by firmware** gives the real drain meanwhile.
- **Faster updates, if they ever feel slow** (left for now, 2026-12-03): a 20 ms poll during updates (`CONFIG_HACOAP_MCUMGR_POLL_PERIOD_MS`, about 15 s per board, with the next firmware change), or sending the next chunk before the last one's answer (maybe 30–40 s per board, a bigger change).

## With the next firmware change

Anything under `application/` (but its unit tests) or in the build scripts makes a new firmware version, so these wait for a real firmware change rather than making a version of their own:
- **The board doc** (`application/boards/arm/hacoap/doc/index.rst`): updated (the board, every pin, flashing, the repository's link), kept in a git stash on the main PC ("board doc update: commit with the next firmware change"). With it, leave `application/boards/arm/hacoap/doc` out of the firmware's paths (`FIRMWARE_PATHS`: `application/CMakeLists.txt`, `application/scripts/generate_version.cmake`, `scripts/build.sh` and `.ps1`, `manager/hacoap_manager/images.py`), so a doc change never makes a version again.
- The 20 ms poll during updates, if wanted (Still to decide).

## Housekeeping left

- This repository's old branches were deleted on 2026-12-01; the two never merged (`updatehub`, `updatehub-2`) are kept on the main PC as `archive/updatehub` and `archive/updatehub-2`. The integration's repository still has old ones: `branch`, `hacs-repo`, `main`, `new-setup`, `signed-temperature`, `v2`, `v2.1`, `zeroconf_discovery`.
- The integration's tag `v2.1.2` was pushed by mistake (it's v2.1.1's commit): never publish it; delete it on GitHub (Tags).

## Where the details are

- The firmware: `README.md` (building, flashing, joining, the CoAP API, pushes, settings, updates and versions, restarts and crashes).
- The fleet manager: `manager/README.md`, its changes in `manager/CHANGELOG.md`, and how it was planned in `docs/FLEET-MANAGER-PLAN.md`.
- The long-term charts: `monitoring/README.md`.
- The whole setup on one page: `HA-CoAP System Map.html`.
- The reviews (October 2026): `docs/hardware/` and `docs/firmware/` (PDF).
