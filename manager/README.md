<img src="hacoap_manager/static/icon.svg" alt="ha-coap logo" width="88" align="right">

# HA-CoAP Fleet Manager

One application for Windows, macOS and Linux to look after a fleet of ha-coap devices. It finds them on the network, shows their status, draws the Thread mesh they form, builds firmware with the settings you choose, keeps a library of firmware images, and updates devices over the air or over USB.

It runs on your PC when you need it, or always on a server (see [Running it on a server](#running-it-on-a-server), and [Reaching the server](#reaching-the-server-ssh-and-vs-code) to open it, or edit its code in VS Code, from any PC). The app starts a small web server that only this computer can reach (`http://127.0.0.1:8710`), and opens it in your browser; your phone or another computer can open it too, after signing in, once you allow it (Settings → **Other devices**). Close the app's window and everything stops.

**Status (2026-11-13):** version 0.1.0 and everything since (see [CHANGELOG.md](CHANGELOG.md)). Since November 2026 it runs on a server (a Debian VM) with the real boards and the Thread border router, and Home Assistant's HA CoAP integration uses it (firmware updates, water tanks, battery forecasts, care tasks). Not tried on the real hardware yet: flashing over SWD with a J-Link, an update over USB, adding boards over the air and moving the network to another channel (tested against a simulated border router only), and the console over the air.

## Getting it

**Packaged app** (no Python needed):
1. Download it:
   - **From a release** (once one is published): the repository's **Releases** page, a `Fleet manager <version>` release, then `hacoap-manager-<version>-<platform>.zip` for Windows (x64), macOS (Apple silicon), Linux (x64) or Linux on ARM (Raspberry Pi 4/5 with a 64-bit OS).
   - **From the latest build of the branch:** the repository's **Actions** tab, the latest **Build firmware** run on the `fleet-manager` branch, then under **Artifacts** `hacoap-manager-Windows-…`, `-macOS-…` or `-Linux-…`.
2. Unzip it.
3. Run it:
   - **Windows:** double-click `hacoap-manager.exe`. SmartScreen warns about an unknown publisher the first time: **More info → Run anyway**.
   - **macOS:** in Terminal, `chmod +x hacoap-manager && xattr -d com.apple.quarantine hacoap-manager && ./hacoap-manager`. Gatekeeper otherwise blocks an unsigned download.
   - **Linux:** `chmod +x hacoap-manager && ./hacoap-manager`.

The app isn't code-signed, which is why each OS warns once.

**From the source** (Python 3.10 or newer), from this folder:

| | Set up once | Start |
|---|---|---|
| Windows (PowerShell) | `py -m venv .venv` then `.venv\Scripts\pip install -r requirements.txt` | `.venv\Scripts\python -m hacoap_manager` |
| macOS, Linux | `python3 -m venv .venv` then `.venv/bin/pip install -r requirements.txt` | `.venv/bin/python -m hacoap_manager` |

**As an app window:** in Edge or Chrome, the page offers to **install** itself (the icon at the right of the address bar, or the browser's menu → Apps → Install). It then opens in its own window with the ha-coap icon, from the Start menu or the dock, like a desktop program. It's still the same page on this computer: the app must be running.

Options: `--port 8710` (the next free port is used if it's taken), `--data-dir <folder>`, `--no-browser`, `--background` (no browser and no window; it logs to `hacoap-manager.log` in the data folder), `--workdir <folder>` (work from this folder, such as the ha-coap-server checkout), `--demo` (the demo, see below). Starting the app while it already runs (same data folder) opens the running one in the browser instead of starting a second.

## Before you use it
- **Same network as the border router.** The PC reaches the devices through the border router, exactly like the scripts: CoAP on UDP 5683 for status, mcumgr on UDP 1337 for updates, and mDNS to find them. If `ping` to a device's address fails from this PC, the app can't reach it either.
- **Check my connection** (Devices tab) checks each step from this PC to the boards, and says which one fails and what usually fixes it. Run it first on a new PC or network (see Devices below).
- **Images signed with your key.** Build on the PC that has `application/keys/mcuboot-signing-key.pem` (see the main README). An image signed with another key uploads fine, but the board refuses to boot it, and the app reports that MCUboot reverted the update.

## Using it

The look follows [Omarchy](https://omarchy.org/): a terminal feel, JetBrains Mono, and its colour themes, with the ha-coap logo and Home Assistant's blue as the accent in every theme. Icons ([Lucide](https://lucide.dev), bundled with the app) mark the tabs, the status bar and the map. The dashboard's tiles have an icon and, for online, needs water, low battery and weak links, a small chart of the last 7 days. Tabs fade in, and cards show a shimmering placeholder while they load. Motion tells what just happened on a board: a reading that changes counts to its new value and flashes (the soil gauges sweep to it); a button that asks a board something (**Beep**, **Refresh**, **Run the pump**, **Read from the board**…) says "waiting for the board…" with a ring that fills over its poll period, as a sleepy board answers at its next poll, then a check; and the board's card, row and page pulse when it answers, at a refresh too. While the pump runs (started from the app), drops fall over the plant's photo with the seconds left. Cards slide to their new place when you sort or filter. A finished update's last step draws its check, and a board's firmware badge flips to the new one. None of this with "reduce motion" set in the OS. Everything works from the keyboard: a visible outline shows where you are, and on the network map **Tab** goes from node to node (lighting up each one's way to the border router) and **Enter** opens one. Text meets the WCAG contrast ratio of 4.5:1 in every theme. Tokyo Night is the default; pick another from the menu at the top right, or press **T** to cycle through them (**Shift+T** goes back). **System**, at the top of that menu, follows the computer's light or dark setting (Tokyo Night by dark, White by light), and switches when the computer does. The browser remembers the choice, and `?theme=gruvbox` in the address picks one too. Keys **1** to **9**, then **0**, switch tabs, and **?** shows all the keyboard shortcuts. **Ctrl+K** (or **search** at the top) jumps to any tab or device, or runs an action (Find devices, Read the network, download a backup, and so on): type a few letters, then Enter. The status bar at the bottom shows the connection to the app, how many devices are online, what's running (an update's progress, a paused update, a build, a setup step, the console), the open alerts, and a newer version of the app if there is one.

On a phone (over Remote Desktop, say) the layout narrows: the tabs show in rows of three (on a narrow window, on their own row under the logo), and two fingers pinch to zoom the network map.

**Simple and advanced.** The app opens on its **simple view**, made for a phone: your plants and little else, with three tabs at the bottom.

- **Plants:** a card per plant, each with a ring around its photo (or the logo) that fills with the battery (as on the wall display), its soil moisture and when it will need water. The ones that need water come first, with a banner naming them.
  Or, with **Plants as: Today list** (Settings; the browser remembers it, and `&layout=today` in a dashboard link's address chooses it there): first **Today**, what to do, the most urgent first: water a plant (**Water** opens its page with How long? open), refill a tank (under 20 %, or running out within 2 days) or check one whose waterings missed (**Refilled**), charge a battery under 20 %, the care tasks due (**Done**), check a board that isn't answering, and the plants that need water within a day. Then **All plants**, a row each: its name, its soil as a bar with its target marked, and its battery.
  Or **Plants as: Rooms** (`&layout=rooms`): the plants by room (their board's location; the ones without one last, under **No room**), each room with what needs doing there ("2 need water · 1 tank to refill", or "all fine"), then a row per plant. A plant's page has **Room** (or **Put it in a room**) to move it, with the rooms there are as a hint (not from a dashboard link).
- **A plant** (tap its card): named by what you called it (its plant field), with the board's own name small under it, and **Rename**; its soil with the watering target, **Water now** (choose how long, 1 to 9 s, with its last run time marked, then confirm "Water ha-coap-9 for 5 seconds?") and **Beep**, its water tank when it has one (how full, with **Refilled**), its **care** tasks, its battery (and how long it lasts, or that it's charging), air and signal, and its soil over the last 7 days. **Advanced details** opens its full device page.
  **Watering, last 30 days:** does watering work? How many waterings and how (automatic, from the app, with its button, by hand: the soil jumping up with no pump run before), how much a pump run raises its soil (from the reading before to the highest within 3 hours, from under 80 %), and how fast it dries, now (the drying spells of the last 7 days) and before. It warns when the pump runs but barely raises the soil (under 2 % in the middle of 3 runs or more: a blocked tube, the tube out of the pot, an empty tank, the sensor out of the soil), and when it dries 1.5 times faster than it did (and 2 % a day more: warmer weather, a plant that grew, roots that fill the pot). The same shows in its device page's **Watering** card.
  **Care:** what the plant needs now and then, such as **Fertilize** every 14 days (**+ Add a task**: what, every how many days, and the first day). A task due shows in the Today list (and on its card); **Done** brings it back that many days later. A dashboard link shows them and marks them done; adding and removing them is for the full app.
- **Alerts:** the open alerts, with their count on the tab, and what happened lately.
- **Settings:** the plants as cards, the Today list or by room, **Going away**, the colour theme, notifications, the wall display and weekly summary, and the way to the advanced view.
  **Going away:** say the day you're back (**Check the plants**): the app lists each plant that won't make it on its own until then, and why: a plant that nothing waters and that will need water before (from how fast it dries), one that waters itself and whose tank runs out before (from the water its pump used lately), or whose tank isn't tracked, a battery that runs out before (or is low now), a board that isn't answering. While you're away a line above the plants says so (and how many need something), until **I'm back** or the day passes. Dashboard links show it too, and can set it (not view-only ones).

The **advanced view** is everything below: the tabs at the top, the status bar, every tool. **Simple | Advanced** at the top of the simple view and **simple view** at the top of the advanced one switch between them, and the browser remembers which you used last. A link to an advanced page (`#devices`, `#device/<id>`…) opens the advanced view; `#plants`, `#plant/<id>`, `#alerts` and `#more` open the simple one; `#home` opens the first page of the current one.

**Dashboard.** The fleet at a glance. On a new setup, a **Getting started** list comes first: check the connection, find your boards, read the network, mark the release, add a plant photo, start with the computer. Each step ticks itself off; **Hide this** puts it away. **Wall display** and **Weekly summary** (top right) open the pages below.
- **Tiles:**
  - devices online
  - plants that need water
  - devices behind the release
  - devices whose firmware was never read
  - low batteries
  - weak links
- **Needs water:** the plants whose soil is under their target, the driest first, with **Run the pump** for each. Under **Soon**, the ones that will be within 3 days, from how fast their soil has dried since they were last watered (a jump of 5 % or more up counts as a watering).
- **Alerts:** what needs attention (see Alerts below), each with its time and a button to dismiss it.
- **Firmware:** how many devices run each image, with the release marked. **Update the N behind…** starts a staged update of those devices (see Updates), and **Read all firmware** asks every device which image it runs.
- **Batteries:** the lowest first, with the days left at the current rate. The estimate is a straight line through the last 14 days of readings. It needs at least three readings over six hours, and a battery that is actually going down. A board on USB power (newer firmware says so) isn't listed, and its readings while plugged in count neither here nor in the drain below.
- **Battery drain by firmware:** how fast batteries go down under each image, as % per day (the median of the devices that ran it) and how long a full battery would last at that rate. Point at a row for each device's rate. It tells whether an update changed the battery life, such as the power changes of the `claude` branch. How it's measured: each device's readings are split at its updates (the 2 hours after an update are left out, the update itself draws power), and at any jump that isn't drain (a rise from charging, or the sudden drop when the charger is unplugged); a straight line through each stretch of 3 readings or more over 6 hours gives the rate. Readings from before a device's first update made here count for "the image before its first update". A device never updated from the app counts for the image it runs now.
- **Offline:** devices that stopped answering.
- **Restarts (7 days):** the boards that restarted, how many times, how many for a bad reason (a crash, the watchdog, a CPU lockup), and the last one's cause. From boards whose firmware reports it (`diag`, see the main README).
- **Weakest links:** from the last network read.
- **Activity:** everything that happened, newest first: updates (and failed ones), alerts, parent changes, pump runs started from the app, board restarts, settings changed on a board, plant photos and builds, each linking to its device. **older** goes further back.
- **Recent updates.**

**Devices.** **Find devices** asks the network for every `ha-coap-*` device (the border router answers for them). Boards with newer firmware also say what they run (their TXT records), which fills in their firmware and hardware at once. It also happens by itself when a board stops answering. A new border router gives every board a new address, so the app browses the network again: once for all the boards that went quiet together, at most every 5 minutes. It then asks a board that moved at its new address, and notes the change in its timeline. You can also add one by its IPv6 address. Each device shows:
- its firmware (the git commit, from `info`)
- the running image's version and hash, once read over mcumgr
- its battery, soil and air readings
- when it last answered

The status refreshes every 15 minutes while the app runs, or with **Refresh all**. Boards with newer firmware keep their latest samples (48 hours of them): each refresh reads the ones the app doesn't have, so after the border router or the network was down the charts have no gap, and registers to be sent the new ones. A sample that changed (soil or battery by 5 % or more, or the board plugged in or unplugged) then arrives as it's taken: the plant's page, its alerts and the automatic watering see it within seconds. Each sample is kept once, with the time it was taken. Older firmware is read as before. **table** or **cards** (top right of the list) switches between the table and a grid of plant cards: each with its photo, a soil gauge (its watering target marked), the battery, when it needs water, when it was last seen, and **behind** when it doesn't run the release. **sort** orders either one by name, needs water soonest, driest first, lowest battery, or last seen. The browser remembers both. Each device's **Actions** menu has:
- Open (its page)
- Refresh
- Firmware slots (what mcumgr reports)
- Update history
- Beep
- Rename
- Notes
- Remove from the list (it comes back with **Find devices**). It goes at once, with **Undo** for 8 seconds; the same for **With selected → Remove from the list**, and for dismissing an alert

- **Check my connection** walks the path from this PC to the boards, one step at a time:
  1. **Border router:** its REST API answers (when its address is set).
  2. **Finding boards (mDNS):** the border router answers for the boards on your LAN.
  3. **Route to the Thread network:** this PC has a route to each Thread prefix the boards use (from the border router's router advertisements).
  4. **Boards answering:** each board (up to 24, four at a time) answers CoAP and mcumgr, and how fast. The first mcumgr answer can wait for a sleepy board's next poll; the second shows the speed during an update, from which it estimates the upload time of the release image.

  A failed step comes with what usually fixes it: the REST API only listening on the border router itself, mDNS blocked by Wi-Fi client isolation or a firewall, Linux not accepting the route (`accept_ra_rt_info_max_plen`), and so on. A device's page has the same check for that one board.
- **Print labels…** prints a label per device (the ticked ones, or all) with the logo, its name, plant, location and device ID: on an A4 sheet of 21 (63.5 × 38.1 mm, Avery L7160), a US Letter sheet of 30 (66.7 × 25.4 mm, Avery 5160), or one per page for a label printer (62 × 29 mm). In the print dialog, keep the scale at 100 % and the margins as set (default), so the labels land on the sheet's.

**The table** shows each board's battery as a bar with how long it lasts (or "on USB"), its soil as a bar with its watering target marked and when it needs water, its signal over the week as a small line with its last value and how fast it usually answers a ping, and the air. A row that needs a look has a red edge (offline, low battery, battery not measured) or an amber one (needs water, tank low, a soil or air sensor not read, weak signal, firmware behind, an error), with why under its name; **needs attention first** (sort) puts them on top. The device ID and address columns are hidden: **IDs** shows them. **More** holds adding a board by its address, **Set up the plants…**, **Read all firmware**, **Check my connection** and **Print labels…**.

**Set up the plants…** (Devices → More, or the command palette) puts every board on one form: its plant's name, its room (the rooms already used are offered), the soil moisture under which it needs water (empty: the default target) and its water tank's size in ml (empty: no tank). **Save** saves only what changed, each change in the board's activity.

**health** (next to table and cards) shows a row per board to spot the one that struggles: its restarts this week (and how many for a bad reason), whether its name is registered with the border router, its signal to its parent, its battery and how fast it drains under the image it runs, and its firmware against the release. Click a column to sort by it.

Tick devices to update them, or to use **With selected**: refresh them, read their firmware, beep, add them to a group or remove them from one, set their location or watering target, change the boards' own settings (**Change the boards' settings…**: the same values on all of them, over the air, one after the other, each one's result shown; empty fields keep each board's own), or remove them from the list, all at once.

- **Groups:** give devices a location and tags (on the device's page, under **About this device**, for example `kitchen` and `herbs`). Click a tag above the list to show only those devices, then tick them all to update one group at a time. The filter box searches names, IDs, addresses, plants, locations, tags and notes.
- **Firmware column:** a badge says whether each device runs the release, an older or other image, or has never been read. **Read all firmware** reads them all.
- **Plants:** a device with a photo shows it next to its name, and a **needs water** badge when its soil is under its target.

**A device's page.** Click a device's name. At the top: the plant's photo, its soil as a big gauge (the watering target marked), and the numbers that matter: when it needs water, the battery and how long it lasts, its signal to its parent, the air temperature and humidity; with **Run the pump**, **Beep** and **Refresh**. Under it, links to the page's sections (they stay at the top as it scrolls). The left column has the plant, its status, controls, firmware, the board's settings and its details; the right one the history, watering and health side by side, and the timeline. The history's charts include its **Round trip** (its silent pings, a red marker for each it didn't answer) once it has been pinged. Then:
- **Plant:** photos of the plant it looks after, over time, shown at the top of the page. **Add a photo** adds one (from a phone, too; big photos are shrunk to 1600 pixels before they're sent), dated by the file's date, so a photo taken last week lands last week. With two or more, a slider steps through them in the photo at the top: each with its date, the soil moisture then, and the soil chart with that date marked; watch the plant grow next to its readings. **Remove this one** removes the photo shown. The newest is the device's photo everywhere else. Then: whether it needs water, when it will at its drying rate ("in about 2 days"), and what a pump run does ("a pump run of 3 s raises its soil by about 17 %", from the runs started from the app over 90 days: tune the run time with it).
- **Watering:** its water tank. Give the tank's size (ml) and, once, how much its pump moves per second (put the tube in a measuring cup, run the pump once, enter how much came out, and **work it out**; otherwise Settings' **Pump flow**, 20 ml/s). The app adds up the pump's runs since you last pressed **I refilled it** (here or on the plant's page) and shows how full it is, and how long it lasts at the pace its pump took over the last 2 weeks (from 2 runs and a day of them: "lasts about 9 days"). Under 20 % left it raises an alert. Whether or not a tank is set, two waterings in a row that didn't raise the soil (by 2 % or more within 3 hours, from under 80 %) raise one too: the tank is probably empty, or the tube out of the pot. The pump runs that count: those started from the app (by hand or automatically), and with newer firmware those with the board's button, which it reports ("Pump run with its button (6 s)" in its timeline), and those started elsewhere, such as from Home Assistant: the board tells how long its pump ran (`diag` pump_ms), and what neither the app nor its button explains is noted as "Pump run from another app (3 s)". The board pushes as each run ends, so they show within seconds.
  **Automatic watering**, under it: the app waters the plant when its soil is under its watering target, at most so many times a day (2), only between two hours (7:00 to 21:00, in the browser's time zone when you saved; 20 to 6 waters at night), at least so many hours after its last watering of any kind (3: the water needs time to reach the sensor), for its run time or the one chosen. It checks every minute, from the latest reading (every 15 minutes). It doesn't water a board that isn't answering or is being updated, one whose last two waterings didn't raise the soil, or one whose tank doesn't hold another run; **Now:** says what it's waiting for. Each one is in the board's timeline ("Watered automatically: soil 18 % under 30 % (3 s)"), counts in its tank, and a board that didn't answer is tried again 15 minutes later. The plant's page says "it waters itself". The app must be running for it: the boards don't water themselves.
- **Status:** its readings, and the days of battery left.
- **Firmware:** what it runs, compared with the release.
- **Controls:**
  - **Run the pump**, **Stop**, and the pump's run time (1 to 9 s)
  - **Beep**

  A command reaches a sleeping board at its next poll: up to 3 s.
- **Health** (from boards whose firmware reports it, read at every refresh): how long it has been running, why it last restarted (power on, the reset button, a software reset such as after an update, the watchdog, a CPU lockup, or a crash, with the fatal error and its address), its number of boots, its parent and its signal as the board measures it, its own short address, and **its name**: whether its registration with the border router (SRP, which makes it findable in Home Assistant and here) succeeds. "The border router refuses it" usually means another key holds that name: see the main README, SRP registration. Under it, its restarts as the app saw them. Several restarts between two refreshes show as one entry ("3 restarts since the last check"), with the last one's cause. A crash, a watchdog reset or a lockup also raises an alert. Older firmware doesn't report this: the card says so, and the app stops asking it until the board runs another firmware.
- **Settings on the board:** settings the board keeps in its flash, through restarts and updates, that change without a new firmware: the sampling period, the pump run time, the poll period, and the soil sensor's calibration (its output when dry and when wet). **Read from the board** shows them, each with its range and default (over the air, or over USB when the board was last seen on a serial port). Change some and **Save on the board**: the board takes all of them or none (it refuses a value out of range, or a dry value at or below the wet one). **Defaults** fills in the firmware's defaults (then Save). Each change goes in the activity feed. Reading or saving makes the board poll fast for 30 s, like an update. **Calibrate the soil sensor…** walks through it: in dry soil, **Measure** (again until the value settles), **Next**; in a glass of water, **Measure**, **Next**; then **Save on the board** (refused when the water reading isn't at least 100 mV under the dry one: the steps swapped, or the sensor unplugged). By hand: put it in dry soil, **Measure now** (the board takes a sample at once and the card shows its output in mV), **Use as dry**; then in a glass of water, **Measure now**, **Use as wet**; then **Save on the board**. Readings use the new calibration from the board's next sample. Older firmware has no settings to change: the card says so. **Forget its network…** makes the board forget its Thread network and restart, to move it to another one: it drops off until a commissioner lets it join again (it keeps trying, see the main README's Joining a Thread network); its settings stay.
- **About this device:** name, plant, location, tags, notes, and **Needs water below**: the soil moisture % under which this plant needs water. Empty uses the default from Settings (30 %). Type a plant and the app suggests the usual target for it (about 30 plants: herbs, vegetables, houseplants, succulents), with **Use it**: a guide to start from, adjust it once you see the plant's readings.
- **History:** **CSV** downloads every reading of the device as a spreadsheet. Its **battery drain by firmware** (see the dashboard), then charts of battery, soil moisture, air humidity, temperature and the link to its parent, over 1, 7, 30 or 90 days, and which parents it had. Every refresh and every network read adds a point, so the charts fill in while the app runs (or import Home Assistant's history, see Settings). Point at a chart to read its values at that time; drag across one to zoom every chart into that period (**whole period** goes back). **compare** draws up to three other plants on the same charts (dashed), to compare their soil, battery, humidity and temperature. Markers on the charts show what happened: updates (and failed ones) and restarts on the battery chart, updates on the link chart too, pump runs started from the app on the soil chart, and parent changes on the link chart. Point at one for when and what.
- **Timeline:** everything that happened to the board, newest first, by day: its updates (with the image, how, and the result), restarts, pump runs (from the app, automatic, or with its button), its tank refilled, care done, settings changes, changes to its details (its name, plant, room, watering target, tank, automatic watering, notes), beeps, parent changes and its network forgotten, plant photos, and alerts (and the ones dismissed). The buttons above filter it by kind, with how many of each.
- **Who did it:** what was done from the app says who, after it: **by this computer** (the computer the app runs on, or an SSH tunnel to it), by a signed-in device's browser (**by Chrome on Android**), by a dashboard link's name (**by the link “Kitchen”**), **by automatic watering**, or **by its button**. What the board reports itself (restarts, power) has no one. The same shows in the activity feeds.

**Images.** The library of firmware images. You can add an `app_update.bin` file, or add a build from this computer: when the app runs from the ha-coap-server folder, it lists `application/build*/zephyr/app_update.bin`. Images are identified by their SHA-256 hash, the same one `mcumgr image list` shows. Their version comes from `application/VERSION` (bump it before building a release), and an image built here also records its git commit. Mark one image as the **release**: the image your fleet should run. The dashboard and the device list compare every device with it.

The **Signed** column says who signed each image. The app checks the image's signature against your signing key:
- **your key:** boards with your bootloader boot it.
- **dev key:** signed with MCUboot's public development key, which every build uses when there's no private key. Your boards refuse it.
- **other key:** someone else's key. Your boards refuse it.
- **unsigned:** real boards refuse it. The simulator takes it.
- **not checked:** this computer has never seen your key.

The app keeps the public half of your key in its data folder (it isn't secret), so the check also works on a computer without the private key, once the app has run where the key is. Backups carry it too.

**Network.** A map of the Thread network, read from your border router's REST API (ot-br-posix, port 8081). Set its address behind the gear (top right of the page, for example `http://192.168.1.20:8081`), or click **Find it on the network** there (the app looks for border routers on the LAN), then **Read the network**.
- **The page:**
  - across the top, when the network was read (and whether with signal strength), the **history** slider, **Read the network** and the gear (the border router's address, and the floor plan picture);
  - then the figures: routers, children (how many sleepy), your boards (how many online), the **weakest link** (click it to see that node), the **average signal** (the margin on each node's way in) and the parent **changes** in the last 24 hours (click it for the list);
  - on the left, every node in a list: routers, your boards, other devices, each with what it is, the node it reaches the border router through ("via plug") and its signal as bars and dB. **Find a node** searches names, plants and addresses; the order is weakest signal first, by name or by hops. Pointing at a row lights up that node on the map, clicking it selects it; under the map on a narrower screen;
  - the map, with its controls floating over it: a toolbar (top left) to switch between **mesh**, **tree** and **floor plan** and turn on the **heatmap**, **all names** and **all links**; zoom and **fit** (top right); and a legend (bottom left, **(i)** for how to read it);
  - under the map, **changes** (boards that changed parent between two readings, or disappeared) and **channels**, as tabs.
- **Nodes look the same in every view:** the border router a blue circle with a router icon (it glows); routers a circle with a radio-tower icon, named after their host name when the border router gives it; other devices (not yours) a smaller circle with a moon (sleepy), a chip (MED, always listening) or a radio tower (FTD child). A router's or device's ring is the strength of its way to the border router: green, amber or red. Your boards are their plant's photo (or the logo) in a circle, ringed by a gauge of their soil moisture (cyan when fine, amber when the plant needs water), with a badge when one is offline, low on battery or needs water.
- **Only each node's way to the border router is drawn** (a child to its parent, a router to the router one hop nearer): solid, coloured by strength (green, amber, red) and thicker when stronger, with dots flowing towards the border router. A router's other links (spares) appear, dashed, when you point at it or select it, or all of them with **all links**. Your boards never link to each other: each one only talks to its parent.
- **Mesh:** the border router in the middle, the routers around it by how many hops they are from it, each router's children fanned out away from the middle, on a faint grid of dots. Distance follows signal strength: a board sits closer to its parent the stronger its link, and a router sits nearer the middle when its link towards the border router is strong, farther when weak. The layout fills the map's shape.
- **Tree:** the border router at the top, each router under the router it reaches the border router through, and each router's children as cards under it (weakest first), with their signal as bars and dB. A board's card also has its battery life, its soil and its signal over the week. Router links are labelled with their margin. No line crosses another, so it's the easiest view to read the network's structure from. It zooms and pans like the mesh.
  - **sideways** (the toolbar, in the tree) draws it from left to right: wide screens, long lists of boards.
  - A router's **–** folds its children into one card ("4 children · 3 your boards · 1 with a weak signal"); click it (or the router's count) to show them again. The folds are remembered.
  - **heatmap** in the tree tints each card and each line by its own signal (green, amber, red): there, places mean nothing, so the colours are the links'.
  - Weak points, the live traffic dots, the lens and the heartbeat work in the tree as on the mesh; a board that moves to another router glides there, with a trail. (What if is for the mesh and the floor plan, where distances mean something.)
- **What your border router reports depends on how the app reads it.**
  - **Its command line, in Docker on this machine** (the gear's **Or its Docker container here**, such as `otbr`): the app runs `docker exec <container> ot-ctl` (its user must be in the `docker` group). It's the quickest (about 5 s, one diagnostic query to every router at once) and doesn't depend on the REST API's version. You get every router with its routes. The border router's own children come with their addresses and RSSI. Other routers' children come with link quality 0–3 only (no addresses: they're named from the boards' own reports, as below). The channel scan uses the border router's own radio.
  - **2025 or later** (`/api/devices`): signal margin and RSSI for every link, and children's addresses, so boards get named.
  - **Older** (`/diagnostics`): link quality 0–3 between routers only, and no addresses for children, so boards show as "SED 0x5c01". The page says which one it got. Boards whose firmware reports it (`diag`) are still named: the app matches the short address each board reported at its last refresh (within 2 hours), and its link to its parent gets the signal the board measured (a link's details then say "Measured by: the board itself").
- **Interacting:** point at a node (on the map or in the list) and its way to the border router lights up (the rest dims), with a small card: what it is, its soil and battery for a board, its link towards the border router and how many hops it is from it. Click a node (or Tab to it and press Enter) to select it: the highlight stays, in every view and the list, and its details slide in over the right of the map (under the map on a phone; × closes them). Clicking one of your boards shows its card: the plant's photo, its name, battery (with the days left), soil moisture (and whether it needs water, and when), air humidity and temperature, with **Open its page**, **Run the pump** when it needs water, and **Beep**. The card follows new readings as they come in. Click a link on the mesh for its details. Drag nodes on the mesh to tidy it: they stay where you put them until the next **Read the network**, which puts every node back where its signal places it. After a new reading, nodes glide to their new places. When a board answers (at a refresh), a short pulse runs along its link to its parent (not with "reduce motion" set in the OS). Scroll (or pinch) to zoom around the pointer, drag the background to move around, and double-click it or click **fit** to see the whole map again; zoom buttons glide.
- **History:** every reading is kept (the last 1000). Once there are two or more, a **history** slider appears. Drag it to see the network as it was, in every view, then click **back to latest**. With a border router address set, the app reads the network by itself at every automatic refresh (every 15 minutes), so the history fills in while it runs.
- **Floor plan:** behind the gear, **Choose a picture** of your home (PNG, JPEG or WebP, up to 10 MB; also from the empty floor plan view), then drag each node from the **Drag onto the plan** list onto where it really is. The picture fills the map's space, in grey tinted towards the accent colour; a plan drawn light on dark is shown inverted in a light theme, and one drawn dark on light inverted in a dark theme (the page measures it), so it always looks like part of the page. Your boards are small pins: their photo, with the soil gauge, above the spot they mark. The other nodes are their circle, on the spot. Names and lines stay out of the way: pointing at a node (or selecting it) shows its name and its way to the border router, names included; **all names** and **all links** show them all. Drag a node to move it (where you put it is saved, and stays); drag it off the picture to take it off the plan (it goes back to the list). It zooms and pans like the mesh. **Heatmap** shades the plan with the signal estimated from the placed nodes: each one counts with its strongest link, as a smooth gradient fading away from the nodes, with a scale (weak to strong) in the corner. Red areas are where a board would struggle, and where a router would help. It's an estimate from a few points, not a measurement: the more nodes you place, the better. The same switch works on the mesh (in bands of 5 dB there), where it shows which parts of the mesh are weak. The picture is shown at most twice its own size (zoom goes further, up to 4 screen pixels per picture pixel), so use a sharp one: a full-size screenshot or export, not a thumbnail. **Replace the picture** or **Remove** it behind the gear; the places are kept.
- **Replay:** **replay**, beside the history slider, plays the last day's readings (or every one kept) in about 20 seconds: links strengthen and weaken, boards move to another router, drop off and come back, with what changed and when in a corner of the map. **pause** (or **back to latest**) stops it.
- **Live traffic:** while the page is open, a dot runs along a board's way to the border router each time it talks: green when it pushes its readings or the end of a pump run, blue when the app reads it (down, then back), amber for a command from the app (pump, beep, settings), violet while an update uploads. Its circle pulses too. Messages Home Assistant sends straight to a board don't go through the app, so they don't show. Nothing extra is sent: it draws the app's own messages.
- **Heartbeat:** each board ripples at the rhythm it checks in with its parent: every 3 seconds on its battery (the poll period), every half second on USB. A board that's offline doesn't.
- **Lens** (on the map's toolbar): what your boards' rings show: their **battery life** (the default: how long the battery lasts at the pace it went down over two weeks, the ring full from six months, red under two weeks, amber under six; full on USB; its % until there's a trend), their **soil**, **firmware** (green on the release image, amber behind it), **signal** to their parent (the link margin), or **last heard** (how long ago, against the online time). Point at a ring for its value.
- **Weak points:** **weak points** (the toolbar) rings in red the routers your boards depend on, with how many ("3 boards on it"): without it, they'd have to find another router in reach. Boards that hear their parent weakly (under 15 dB, or link quality 1) get a dashed ring. The **weak points** tab under the map says the same in words, with what would help (a second powered router nearby).
- **Radio** (the tab under the map, and a figure above it): how each router's radio did since the reading before, from its own counters: what it sent and received, the sends that failed, what it received in error; and for the border router, how often the channel was busy when it wanted to send (interference, such as Wi-Fi), and the messages its sleepy boards never collected. From the border router's command line (Docker here): only the routers and the border router are asked, never a battery board. A router that restarted shows no rates until the next reading.
- **Ping all** (beside Read the network): a silent ping to every board at once (the `ping` resource with 0: no beep), to watch them answer: a cyan dot runs down each board's way as the ping goes, and back up to the border router when it answers, with its round trip in a bubble by the board (up to a few seconds: a sleepy board takes it at its next poll), a line each in the log, and a summary (how many answered, the fastest and the slowest, who didn't). It costs each board one small message.
- **Round trip over the week:** each silent ping is kept (Ping all, and, when **Ping every** is set in Settings → Network and timing, a ping to every board that often: off by default, since each is one more message a board answers). A board's details on the map show its pings over the week: each answer a dot, each ping it didn't answer a red tick, its usual round trip and how many it answered, and a warning when the last day is much slower than the week (its link or its router getting worse, before it drops off). Home Assistant gets each board's last one as a **Round trip** sensor.
- **Wall mode:** **wall** (beside Read the network) fills the screen with the map, for a spare monitor or a tablet: a big clock, the lens changing by itself every 30 seconds, the live log larger, the figures along the bottom, and a banner when a board moves, stops answering or answers again. **Esc** (or **Exit**) leaves it.
- **What if:** **what if** (the toolbar) puts a router you can drag around the mesh or the floor plan, with its reach: the boards it would reach, those it would give a second router (they depend on one now: see Weak points), and those that would hear it better than their parent (with an estimate in dB). With the heatmap on, the heatmap includes it. It's an estimate from the map's distances: the floor plan's (your home) give a better one than the mesh's (radio closeness). Its box's × (or Esc) closes it. The live log and the replay's caption have a × too.
- **More** (the toolbar), each remembered:
  - **rooms** (mesh and floor plan; on at first): a soft, coloured zone around the boards of each room (their plant's room, set on its page or in **Set up the plants**), with the room's name. You see at a glance that, say, the balcony's boards all hang off one weak router.
  - **both ways** (mesh): each link as two lines, one per direction, coloured by how well that end hears the other: between two routers each router's own report, between a board and its parent the parent's (the border router's reading) and the board's own (its `diag`). A **≠** marks a lopsided link (10 dB apart between routers, 14 for a board, whose reading is taken at another time): usually an antenna, a board lying flat or behind metal, or noise next to one end. A link's details show both ways.
  - **busy links** (mesh; on at first): the dots on each link run denser and faster the more goes through it: the router's own counts of what it sent and received (from the border router's command line, Docker here), else how many boards talk through it. Point at a link for the figure.
  - **route between two nodes** (every view): click two nodes for the way between them (up to a board's router, the fewest hops between the routers, down to the other), lit on the map, with each step and how well its receiver hears it, and the weakest step. Clicks pick the route's ends while it's on; **Esc** or its × closes it.
  - **radar** (mesh; on by itself in wall mode): a beam sweeps around the border router every 8 seconds; each board lights up as it passes, brighter the more recently it was heard, an offline one stays dark and grey. It asks nothing of the boards.
  - **3D** (floor plan): the plan tilted, the links and rooms on the floor, and each node standing on its spot as a pillar: a board's as tall and coloured as its lens says (battery life, signal, soil...), its photo on top. To look at and click; drag nodes in the flat view.
  - **Save as a picture**: the view on screen (as zoomed) as a PNG (2000 pixels wide) or an SVG, with the photos and the date, without what moves.
- **Water jars** (a lens): each board's photo filled with water up to its soil moisture, a wave drifting on top (amber when it needs water).
- **Full screen** (the toolbar): the map fills the screen, its toolbar, legend and details with it, in every view (where a page can't go full screen, such as on an iPhone, the whole window); **smaller** or **Esc** brings it back. Unlike **wall**, everything stays usable.
- **Log** (the toolbar): the messages to and from your boards, live, in a small terminal beside the map: pushed its readings, read by the app, told something, being updated, moved to another router, stopped answering, answers again. Click a line to fly to that board. It's the same as the live traffic, in words.
- **Signal over the week:** each board in the node list has a small line of its signal to its parent over the last 7 days (green, amber, red), and a board's link (click it on the map) shows it larger, with the weak line (10 dB) marked: a link that's getting worse, or weak at certain hours, shows. From the link history the app keeps at each reading.
- **Moves:** a board that moves to another router while you watch (or in the replay) glides there with a fading trail, and the log says so.
- **Flying to a node:** clicking a node in the list, the log, the weak points or the radio tab glides the map to it, zoomed in; the arrow keys then hop to the next node that way (its neighbours first).
- **Channels:** **Scan** has the border router measure the radio noise on every Thread channel (11 to 26) and shows the quietest ones. Wi-Fi shares these frequencies. Changing the channel moves the whole network: the Border router tab does it, with the border router in Docker here. The scan needs the 2025+ REST API, or the border router's command line (its Docker container).
- To try it without a border router: `python -m hacoap_manager.simdevice --border-router api` (or `legacy`), then use `http://127.0.0.1:8081`.

**Border router.** When the Thread border router runs in Docker on the app's computer (OpenThread's image `openthread/border-router`, see [Running it on a server](#running-it-on-a-server)), this tab sets it up, watches it and updates it. The app works through the `docker` command, so its user must be in the `docker` group (the installer sees to it). A container made by hand (named `otbr`) is adopted: its settings are read from it.
- **Status:** its Thread role, network name, channel, PAN IDs, the boards' home-network prefix (OMR), border routing, how many routers and children, the leader, the radio's firmware, the border router's version, the exact build it runs (and its commit), and since when.
- **Restart**, and **Update to the newest build**: OpenThread publishes builds of its development branch only (no releases), so the app pins the exact build it runs (its digest) instead of "latest". An update downloads the newest build and starts it on the same data. It's done once the border router is back as a router with border routing running. Otherwise, after 4 minutes, the build it ran before starts again by itself. **Go back to the earlier build** undoes the last update. Under the buttons, the tab says whether OpenThread has published a newer build: its date, its commit (a link to it) and how many builds since yours, or **up to date**. **Update** stands out when there's one. It asks Docker Hub for its public list of builds at most every 6 hours, when you open the tab, or at once with **check now**. Nothing is downloaded until you update.
- **Log:** its recent log, or its warnings only.
- **Network settings:** the network's name, channel, PAN IDs and mesh-local prefix. The network key stays hidden until **Show the network key** (and a confirmation), then **Copy** gives the whole dataset (hex). They're kept in the data folder (`border-router.json`), so they're in the backups: a backup restored on another computer brings the border router back on the same network, and the boards follow by themselves. **Import network settings** joins another network from its dataset (`ot-ctl dataset active -x`).
- **Add boards over the air:** type the PSKd from the firmware's `application/local.conf` (`CONFIG_OPENTHREAD_JOINER_PSKD`), choose for how long (5, 10 or 30 minutes), and optionally one board's EUI-64, then **Let boards join**. The border router becomes the network's commissioner and lets joiners with that PSKd in. A board without a network runs the joiner by itself (every 30 s for 10 minutes after it starts, then every 2 minutes), so power it on, or **Forget its network** on its page for one that's on another network. Each board that joins is listed as it registers, and added to the app. **Stop** closes the window early. The PSKd is never kept: not in the settings, the backups, the steps shown or the log.
- **Channel:** **Move the network** to another channel (11 to 26) in 2, 5 or 10 minutes. The choices show each channel's noise from the Network tab's last channel scan. The app sends the leader a pending dataset: the network's settings on the new channel, with the delay. The leader hands it to every device, then they all switch together, so none is left behind. If the leader only takes it from a commissioner, the app asks again as one. The status shows the change on its way and the time left. A board that was off at the time finds the network again by itself later, which can take a while.
- **Set up:** choose its radio (the USB dongle with OpenThread's RCP firmware, from `/dev/serial/by-id`) and the network interface towards your home network, then **Start the border router**. With network settings saved here (a restored backup), it joins that network. The app then reads the Network tab's map through it. Doing it again with another radio or interface makes the container again on the same data.

**Charts.** One reading of every board on a single chart, to compare them: soil, battery, air humidity, temperature, or the signal to its parent (from network reads), over 1, 7, 30 or 90 days, or a year. Each board has its colour (dashed after the ninth). Point at a board in the legend to bring its line forward, click it to hide or show it (**all**, **none**); a group's button keeps only that group's boards. Point at the chart to read every board's value at that time, highest first; drag across it to zoom into a period (**whole period** goes back). Long periods are averaged to 400 points per board. **Download (CSV)** saves every board's readings over the period as a spreadsheet (each reading, not averaged; with its power: battery, usb, charging).

**Updates.** Choose an image and either the devices ticked on the Devices tab (over the air) or one board on a USB serial port. Each device goes through these steps:
1. **Connect and read its slots.** A device already running this image is left alone.
2. **Upload** to slot 1, with progress. A lost packet is sent again; the upload doesn't start over.
3. **Test and reset.** MCUboot boots the new image on trial.
4. **Wait for the device to come back** (up to 3 minutes). If it comes back running the old image, MCUboot reverted the update: it's reported as failed, and the device keeps working as before.
5. **Confirm**, so the new image stays.

Before it starts, the app checks the image's signature (see Images). An image your boards would refuse (development key, another key, unsigned) needs a confirmation: say yes only for the simulator, or a board with a development bootloader. The other way round asks too: an image signed with your key, for boards that run an image signed with the development key. Their bootloader most likely still has the development key and would refuse yours (MCUboot reverts the update on every one). Home Assistant's updates are refused in that case, with that reason.

Over the air, a device whose last battery reading is under 20 % (**Lowest battery for an update** in Settings) is skipped, so that it can't die mid-update. The form lists those devices. A skipped device isn't a failure: the others go on. Tick **Update batteries under 20 % too** to include them. Over USB, the board runs from USB power, so there's no check. Over the air, a board on USB power isn't skipped either (it can't run flat mid-update): the Updates tab's list shows each board's power (charging, on USB) next to its battery.

Each device's progress shows as a row of steps: connect, upload (a ring with the percentage and the time left), test, reboot, back online, confirm. Done steps turn green; a failed update shows the step it stopped at in red.

Devices are updated one at a time. By default the update stops at the first failure, so a bad image reaches one device, not all of them. **Cancel the rest** skips the devices not started yet; the device in progress finishes, so it's never left half-way. Every result goes into the history.

- **Update one device first, then wait for me:** a staged update. The first device is updated, then the update pauses. Check that device (its readings, its page), then click **Continue with the rest**, or cancel.
- **What's new?** lists the commits between the image the devices run and the chosen one, from the git history of this checkout. It needs both images to have been built here, so their commits are known.

While a device is being updated, it polls its parent every 100 ms instead of every 3 s (firmware on the `claude` branch and later), so uploads aren't slowed by its sleep schedule. Firmware older than that is about three times slower to update.

**Builds.** Builds firmware on this computer, with settings you choose. It needs the app to run from the ha-coap-server folder, which has been set up for building (scripts/setup, see the main README); the packaged app works too if you start it from inside that folder.
- **Build profiles** are named sets of firmware settings: a variant (battery, usb-logging, uart-console or debug) and the values you want to change. The form comes from `application/Kconfig` (the "ha-coap application" options: pump, sensors, LEDs, watchdog, SRP names) plus the Thread poll period. An empty field keeps the firmware's default; only the settings you change are saved, so a profile keeps following the repository's defaults for the rest. The app checks ranges and the rules the firmware enforces (dry soil voltage above wet, and so on) when you save. The tab opens on **Production** (then on the profile last chosen).
- **Build with this profile** runs the repository's own `scripts/build.ps1` or `scripts/build.sh`, exactly as from a terminal, into the variant's usual build folder (`application/build` for battery). The profile's settings go in through a small `.conf` file (`HACOAP_EXTRA_CONF`, which `application/CMakeLists.txt` merges after `local.conf`; a variant's own overlay still wins on the few options it sets). The log streams live, and the finished image goes into the library, named after its profile.
- **Checks** first: the toolchain, the SDK, your signing key and your PSKd. Without your private signing key, the app asks before building with the public development key, and marks such images *DEVELOPMENT KEY*: boards flashed with your bootloader refuse them.
- **Already built:** when nothing changed since a build whose image is still in the library (the same commit, no change that isn't committed, the same profile settings, `local.conf` and key), **Build with this profile** says so instead of building the same image again, and asks whether to build anyway. Builds are reproducible: `scripts/build` sets `SOURCE_DATE_EPOCH` to the commit's date, so the compiler's date and time in the firmware (OpenThread's version string) don't change an image's hash.
- **Sign with:** next to **Build with this profile**, choose **your key** or **the development key**. The app chooses for you from the images the boards run: the development key when more boards run an image signed with it than with yours (it says so under the button), else your key; what you choose stays until the page is opened again. A board only takes updates signed with the key its bootloader was made with. So while boards still have MCUboot's development bootloader (flashed before your own key existed), build their updates with the development key. The app confirms first, and marks the image *DEVELOPMENT KEY*. Once a board has your bootloader (a full image signed with your key, flashed over SWD), it only takes images signed with your key. A server builds with your key once `application/keys/mcuboot-signing-key.pem` is copied there, readable only by the app's user.
- The PSKd and the signing key never go into profiles: they stay in `application/local.conf` and `application/keys/`.
- **Set up this computer.** On a fresh clone, each failed check has a button. Each button runs the repository's own script (the same one as from a terminal), and its log streams below:
  - **Install the build tools:** runs `scripts/setup`, which installs the nRF Connect toolchain and fetches the SDK into `external/` (about 1 GB, 5 to 15 minutes, once).
  - **Create my signing key:** runs `scripts/keygen`. The app never replaces an existing key. Back the new key up: boards flashed with it only accept images signed with it.
  - **Set my PSKd…:** writes your joiner PSKd into `application/local.conf` (not in git), or generates a random one. Note it down: you need it to commission boards.

  - **Install the SWD flashing tools** (optional, only for new boards): runs `nrfutil install device`, a small download into nrfutil's own folder, no admin rights.
  - **J-Link software** (optional, only for new boards) has no button: SEGGER's installer asks you to accept their licence and installs a USB driver (admin rights on Windows), so the app links to SEGGER's download page instead. The optional lines show a grey ○ when missing, not a warning.

  To use these on a new computer: clone the repository, start the app from inside the clone (from the source as above, or the packaged app), open **Builds**, and click the buttons from top to bottom. If you already have a signing key, copy it into `application/keys/` instead of creating one.
- **Flash a board over SWD.** For a new board, or one that no longer boots: writes MCUboot and the application (the build's `merged.hex`, the file `west flash` uses) with a J-Link on the Tag-Connect pads, through `nrfutil device`. Choose a build of this computer and the J-Link (**Find** lists those plugged in), then:
  - **Keep its network:** rewrites only what the firmware covers, so the board keeps its Thread network (like `west flash`).
  - **Erase everything:** for a new board, or a full reset (like `west flash --erase`). It first recovers the chip, which also unlocks a board whose debug port is locked. The board then has to join the network again, with your PSKd.

  Under the build, a line says which key its bootloader takes: the same key that signed its application. A board flashed with a development-key bootloader accepts updates from anyone who has that public key, so that needs a confirmation. The log shows under **Set up this computer**; only one of these jobs, or a build, runs at a time. Not yet tried with a real J-Link: the commands follow Nordic's `nrfutil device` documentation.

**CoAP.** Sends any CoAP request to a board, to try its resources by hand: choose the board, the method (**GET**, **POST**, **PUT**, **DELETE**), then a resource among those that take it (or **another path…**), a query (such as `from=0` for `log`) and, for PUT and POST, a payload as text or hex, with the usual values a click away (`1`/`0` for `pump` and `ping`, a run time for `pumpdc`). **Confirmable** is on by default; `ping` also takes a non-confirmable PUT. The answer shows its code (2.05 Content, 2.04 Changed…), how long it took, its payload as text (when it is text) and hex, and decoded for the board's resources: the readings of `data`, the versions and ID of `info`, the fields of `diag`, the pump's state and run time, and for `log` where to read on (**Read on**). The board doesn't answer a path it doesn't have, or a method a resource doesn't take: those requests time out (about 30 s). **History** keeps this page's requests: click one to fill the form with it again. Changes (PUT, POST, DELETE) go in the board's timeline.

**Console.** Shows what a board prints, live, from one of two places:
- **USB:** a USB serial port, with a line to send commands. On the **usb-logging** variant, the logs are on the board's second USB serial port (the first one is mcumgr, for updates). On **uart-console**, use a USB-to-UART adapter on J4. The battery variant prints nothing. A port open in the console can't be used for a USB update at the same time: close it first.
- **Over the air:** a board's log, over Thread, from firmware built with **Log over the air** (a build profile setting, `CONFIG_HACOAP_REMOTE_LOG`; any variant, the battery one included). Choose the board, or click **Log** on its page. The board keeps its last 4 KB of log, so the console opens on its log since it started (until that fills), then asks for new lines every second. It says when the board restarts (and shows its new log from the start), stops answering, or has firmware without the log. While it's open, the board polls its parent fast, as during an update, which uses more battery: close it when you're done. Nothing can be sent this way, and what happens before the board joins the network, or as it crashes, still needs USB.

**Alerts.** The app raises an alert when:
- a device stops answering (once the app has asked every device since it started)
- a battery is low (20 % or under)
- a plant needs water (soil under its target)
- an update fails
- a board restarted because of a crash, its watchdog or a CPU lockup (from boards whose firmware reports it)
- a water tank is under 20 %, or a plant's last two waterings didn't raise its soil
- the border router is down: its container stopped or is gone, its radio dongle is unplugged, it's off the Thread network, or (one elsewhere, such as a Pi) its REST API doesn't answer. Checked every minute; it takes two checks in a row, so a restart doesn't raise one. Nothing is checked while the app updates or restarts it
- none of the boards answer (two or more): the border router or the Thread network is probably down
- a board's link to its router was weak in every network reading of the last 3 hours (3 readings or more; a link margin under 10 dB, or where none is measured a link quality of 1 or less): move it closer to a router, or add one between. It clears with a good reading
- a board changed routers 3 times or more in the last day (the network's parent changes): it's probably on the edge between two, which costs battery
- a router that boards went through is gone from the next network reading (unplugged, or the computer it's plugged into asleep): which boards went through it, and how many times it went away this week. It clears when the router is back (both are in the network's changes)
- a sensor the board couldn't read at its last sample: its fuel gauge (its battery level is then unknown, and no low battery alert), its soil sensor or its air sensor. Firmware of November 15, 2026 or later says so itself (`diag` failed), and sends such a reading as unknown rather than 0: the app shows "not read" and leaves it out of the charts
- a sensor doesn't measure (older firmware, which sent 0 for a reading it couldn't take): a board's battery read 0 % in every reading of the last 12 hours while it kept running on it (a flat battery stops the board long before; this one replaces the low battery alert, since nothing can warn before it runs flat), or its soil read the same 0 or 100 % in every one (12 readings or more): its sensor is unplugged, out of the soil, or needs calibrating. It clears when the reading moves
- a board answers but its newest sample is over 2 hours old (from its kept samples, `hist`, newer firmware): its readings don't change, they're its last sample's. Most likely its sampling period is too long (its page, **Settings on the board**); a Boot probe build left it at 20092 s (5.6 hours) on every board in Nov 2026, until such builds put their two settings back themselves

An alert clears by itself when the condition ends; a failed update's or a restart's stays until dismissed. Dismiss one with its ✕ (on the dashboard, or on the simple view's Alerts tab, which also has **Dismiss all**), with a few seconds to undo it. A dismissed dry plant, low battery or silent board isn't raised again while that lasts; the next time it happens, it is. Alerts show on the dashboard and in the status bar. **Notify me** (dashboard) or **Turn on** (Settings) also pops them up as browser notifications while the page is open, even in a background tab.

**Wall display** (dashboard, or `#wall`). For a spare monitor: every plant big, with its photo, soil moisture (a bar, with its target marked), when it will need water, and its battery as a ring around the photo (or the logo) that fills with the level: green, yellow under 50 %, red at 20 % and under, and on USB a plug, or a bolt and a slow pulse while charging; the ones that need water first, with a banner naming them. They all show on one page, which scrolls when they don't fit, with the header and its banner kept at the top. Click a plant to open its device page; **← wall display** at its top returns to the wall (in full screen again if it was). **Full screen** fills the screen (Esc leaves); it keeps itself up to date. Only on the PC running the app, which is local-only.

**Weekly summary** (dashboard, or `#summary`). What happened over the last 7, 14 or 30 days, as one page to read or **Print**: the water pumped and the care done, then the plants (soil low to high, now, how many waterings and how: automatic, from the app, with its button, by hand; the water its pump moved and its tank refills; the care done; when each needs water next), the boards (battery at the start and end, % per day, how long each was offline, from its alerts, firmware), battery drain per firmware, the alerts, the updates, the network's parent changes, and **Done by**: who did how many things from the app (this computer, a signed-in device, a dashboard link, automatic watering, a board's button). **← the week before** goes back.

**The demo** (Settings → **Try the demo**, or `--demo`). Opens a second fleet manager, in a new tab, with 9 simulated boards, a simulated border router and two weeks of made-up history: soil drying at each plant's rate and watered when dry, batteries draining faster under the older firmware than after last week's update. Every page has something to show, and **Run the pump** really waters a demo plant. It has its own data folder, deleted when it stops (**Stop the demo**, in its banner), so your fleet isn't touched: its boards answer on other ports than the simulator's (CoAP 15683, mcumgr 11337, or the next ones if taken) and aren't announced over mDNS, so your app never finds them. Starting it while one runs opens that one. Handy to show the project, or to try a new computer before the boards are in range. On macOS, without extra loopback addresses, it has one board.

**Running in the background.** History, alerts and network readings only build up while the app runs. Settings → **Start with this computer, in the background** makes it start at login, without a window, as the PC it was turned on from runs it (the packaged app, or Python with the source; the checkout and data folder too):
- **Windows:** a value in your user's Run key (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`). From the source it starts with `pythonw`, so no window at all; the packaged app shows its window for a moment, then hides it.
- **macOS:** a LaunchAgent in `~/Library/LaunchAgents`.
- **Linux:** an autostart entry in `~/.config/autostart` (desktop sessions).

No admin rights. To see it, open `http://127.0.0.1:8710` (bookmark it), or start the app again: it opens the running one. **Stop the app** (Settings) stops it; it refuses while an update, build or setup step runs. In the background it logs to `hacoap-manager.log` in the data folder.

**Home Assistant history.** Home Assistant already has the boards' readings from before the app ran. Settings → **Home Assistant history**: its address (such as `http://homeassistant.local:8123`) and a long-lived access token (in Home Assistant: your profile, Security tab, Long-lived access tokens). **Check** lists the ha-coap boards it found and which device each one is in the app; **Import history** brings in the last 1 to 90 days. Boards are matched by the integration's device ID sensor (`<name>.device-id` in its version 1, `<name> Device ID` from version 2), so names don't have to match. Home Assistant only stores changes, so the import makes one reading per 15 minutes where anything changed, each value holding until its next change; temperatures in °F are converted. Importing again adds nothing it already has. Home Assistant keeps 10 days of history by default (its recorder's `purge_keep_days`). The token is kept in its own file in the data folder (`ha-token`, readable only by you on macOS and Linux), never in `settings.json`, backups, problem reports or the page.

**Other devices.** By default only the computer the app runs on opens it (and SSH tunnels to it). Settings → **Other devices** lets your phone or another computer open it too, from the networks you tick: your **home network**, **ZeroTier** (each network this computer is on is listed by name, with its address there), or others you type, such as `10.147.17.0/24`. Set a **password** (8 characters or more), turn on **Let other devices open the app** and **Save**: the card then gives the address to open, such as `http://192.168.50.178:8710/`. There, the app asks for the password first, then remembers that device for 30 days after its last use. **Signed in** lists the devices with their browser and address: **Sign out** one, or **Sign everyone out**; a new password signs every device out too. A device signed out (or turned away) goes back to the sign-in page within 15 s, live updates included. On another device, **sign out** (top right) ends its session. Wrong passwords from one address have to wait after the fifth (30 s, doubling, up to 15 min).
- **Only from the computer itself** (or an SSH tunnel to it): turning other devices on or off, the networks, the password, and **Stop the app**. Someone who learned the password can use the app, but can't open it wider or lock you out.
- **From a signed-in device, with the password typed again:** making and revoking dashboard links, and signing devices out. The card shows a field for it there. A wrong one counts with the sign-ins: five, then a wait.
- The app listens on this computer's own address in each network ticked, as it comes and goes (ZeroTier's comes up after the app at boot). The rest stays as before: nothing answers on other networks, and a request must name this computer's address (against DNS rebinding).
- Whoever signs in can do everything else, updating and flashing boards included: choose a password you don't use elsewhere. The connection is plain HTTP, so the password crosses the network as typed: on your home network, or ZeroTier (which encrypts between your devices), not on a network you don't trust.
- The password (as a scrypt hash) and the sessions (as hashes of their tokens) are in `remote-access.json` in the data folder, readable only by you on macOS and Linux, never in backups, problem reports or the page.
- **Dashboard links,** to show the app inside another page, such as a Home Assistant dashboard (a **Webpage** card).
  - **Why they're needed:** browsers don't send the app's sign-in cookie to a page shown in another site's frame, so signing in there asks for the password again and again.
  - **Making one:** under **Dashboard links** (on the app's computer, or from a signed-in device with the password), name a link and click **Make a link**. The app gives an address with a long random key, such as `http://192.168.50.178:8710/?key=…#plants`. It's shown once: copy it into the dashboard, or make another if it's lost.
  - **What it opens:** the plants (the simple view: readings, **Water now**, **Beep**, naming a plant), dismissing alerts, the wall display, and, to look at only, the **network map** (mesh, tree, floor plan, with its history, and **Read the network** to read it again: from a link, at most once a minute, a click sooner shows the last reading; view-only links too, since it changes nothing) and the **charts**. These are in the bottom bar, without the password. Nothing else: no moving nodes, channel scan, advanced view, updates, builds, settings, backups or border router. The app refuses everything else to a link, and only tells it about devices and alerts live.
  - **For the HA CoAP integration** (tick it when making the link): not a page, a key for Home Assistant's integration (**Connect the fleet manager**, with the app's address). It reads the boards' firmware and the release image, and updates one board to the release image, so each board has a firmware update in Home Assistant's Updates. It also reads each plant's water tank, battery forecast, care tasks, photo, round trip, open alerts and the sensors it couldn't read (`/api/ha/plants`, and its photo; with the open alerts about no board apart), and marks a tank refilled or a care task done: Home Assistant shows them as sensors, a Refill button, a to-do list and the plant's picture on its card. Nothing else: not another image, no settings, no care tasks added or removed. The release image's signature isn't checked against this computer's key for it (a board whose bootloader refuses it stays on its image).
  - **Where it works:** like signing in, only from the networks ticked, and only while other devices are allowed.
  - **The full app from there:** the dashboard's **Settings** has **Open the full app**, and a plant's **Advanced details** opens its board's page. Both open the app outside the dashboard (a new tab, or the browser from a phone app), at its address without the key, where you sign in as usual. That sign-in is remembered for 30 days.
  - **Managing them:** each link is listed with when and from where it was last used. **Revoke** stops it at once, and the page in the dashboard then says the link no longer works.
  - **View only:** tick it when making the link (for a wall tablet, or a guest's dashboard): the same pages, without **Water now**, **Beep**, naming plants, **Refilled** or dismissing alerts. The app refuses those to the link too, not only the page. Its list says "view only".
  - **Keep them private:** anyone who can read the dashboard's settings has the key, and can water your plants (unless it's view only). Only the key's hash is kept, in `remote-access.json`.
  - **One limit:** if you open Home Assistant over HTTPS (such as from outside, through Nabu Casa), the browser refuses to show an HTTP page inside it at all.

**Settings.** A menu on the left goes to each part (it shows where you are as you scroll): the settings themselves, in groups (devices and plants, network and timing, keeping data, app), then notifications, running in the background, Home Assistant, other devices, data and backups, the demo, and about. The settings: ports, timeouts, the mcumgr packet size (1280 bytes over the air, which fits Thread without IP fragmentation; 512 over USB), how long a device counts as online, the automatic refresh, the lowest battery for an update, the default watering target, how much history to keep (**Keep readings**: 730 days, 0 keeps everything; **Keep network readings**: 1000; **Keep backups**: 7), and **Check GitHub for app updates**. That last one is off by default. When on, the app asks GitHub once a day whether a newer fleet manager release is out, and says so in the status bar; **Check now** asks once. Under **Data**:
- **Space used:** the data folder's size, by part (database, images, photos, backups), and how many readings, link samples, network readings and pump runs it holds. Old data goes once a day; **Delete old data now** does it at once, and **Compact the database** gives the freed space back to the disk.
- **Simulated boards:** **Remove the simulated boards** removes the boards the simulator added (any at a loopback address, such as 127.0.0.2), with their readings and history. Do it before you use real boards, if you tried the simulator with this data folder. Real boards are never at those addresses.
- **Your signing key** (Data): a copy of your private signing key in the backups, encrypted with a passphrase you keep in your password manager (it isn't stored, and can't be recovered). Boards whose bootloader was made with your key only take updates signed with it, so losing every copy of it means flashing each board over SWD again. A backup restored on another computer brings it back with **Put the key back**; **Download the encrypted key** gives the file alone, to keep elsewhere; without the app, `python -m hacoap_manager.keybackup <backup.zip or signing-key.enc> <key.pem>` decrypts it on any computer with Python and `cryptography` (scrypt, then AES-256-GCM).
- **Export readings (CSV):** every stored reading of every device.
- **Download a problem report:** one `.zip` to look into a problem or attach to an issue. It has the app's recent log, settings, devices, update and build history (with the last build logs), the alerts and the last network reading. It holds no signing key, and the PSKd is blanked out of every text in it.

## Where things are kept
Everything is in one folder: the SQLite database (devices and their readings, images, update history, build profiles and builds, alerts, network history, pump runs), the images themselves, `photos/` (the plants), `settings.json`, the public half of your signing key (`signing-public-key.pem`), `backups/`, the Home Assistant token if you saved one (`ha-token`, never backed up), the other devices' settings, password hash and sessions (`remote-access.json`, never backed up), and `hacoap-manager.log` when it runs in the background.

| OS | Folder |
|---|---|
| Windows | `%LOCALAPPDATA%\hacoap-manager` |
| macOS | `~/Library/Application Support/hacoap-manager` |
| Linux | `~/.local/share/hacoap-manager` |

`--data-dir` or the `HACOAP_MANAGER_DATA` environment variable use another one.

## Backups, and moving to another PC
On the **Settings** tab, under **Data**:
- **Download a backup:** one `.zip` with everything (devices, images, history, build profiles, plant photos, the public half of your signing key, settings, and the border router's settings with its Thread network's). The Thread network's key is in it: anyone with a backup could join your Thread network, so keep backups private.
- **Restore:** replaces all the app's data with a backup's. The data it replaces is saved first, as `backups/before-restore-<date>.zip`.
- **Saved backups:** the app makes one automatically once a day while it runs, and keeps the last 7, in the data folder's `backups/`. They're listed there, to download.
- **Copies elsewhere:** with **Copy backups to** (Settings, Keeping data) set to a folder's full path, each daily backup is also copied there, and the newest ones kept (as many as **Keep backups**): a NAS share or a USB disk mounted on the app's computer, so a backup outlives its disk. The folder must be there already: a share that isn't mounted fails the copy (an alert says so) rather than filling this computer's disk. **Copy now** copies the newest one at once (or makes one), and says how the last copy went. On the server VM, mount a share first, for example a Windows or NAS share with `sudo apt install cifs-utils` and a line in `/etc/fstab` like `//nas/backups /mnt/nas cifs credentials=/etc/nas-credentials,uid=hacoap,gid=hacoap,file_mode=0600,dir_mode=0700 0 0`, then `sudo mount -a`. Keep the folder private: a backup holds the Thread network's key.
- **Export devices (CSV)** gives a spreadsheet of the devices; **Import** adds or updates devices from one, by device ID (name, address and notes; the rest comes from the devices). Handy to label many boards at once.

To move to another PC: download a backup, install the app there, and restore it. With the border router in Docker, see [Running it on a server](#running-it-on-a-server): the installer, then the restore, then **Set up** on the Border router tab. Your signing key and PSKd aren't in the backup (the app never holds them): copy `application/keys/` and `application/local.conf` separately, as for building.

## Running it on a server
An always-on Linux machine (a Proxmox VM, a NAS, a mini PC, a Raspberry Pi) keeps the history going, can build firmware, and can be the Thread border router too, with the radio dongle plugged into it. Everything then moves to another machine with a backup.

**With the border router on it** (Debian 12+, Ubuntu 22.04+ or Raspberry Pi OS, as the user the app runs as):
1. `sudo apt install git`, then `git clone -b fleet-manager https://github.com/yanntalhouarne/ha-coap-server ~/ha-coap-server` and `~/ha-coap-server/scripts/install-server.sh`. It installs Python and Docker, adds the user to the `docker` and `dialout` groups, and turns on IPv6 forwarding while keeping router advertisements accepted on the home network's interface. It then sets up the app and a systemd service that starts it with the machine. On Debian's cloud kernel (no USB serial), it installs the standard kernel: restart, and run it again. Safe to run again.
2. **The radio dongle:** plug it in. On a Proxmox VM: **Hardware → Add → USB Device → Use USB Port** (by port rather than by ID: two Nordic dongles can share an ID).
3. **Open the page** (step 5 below), **restore a backup** from the old machine (Settings), then on the **Border router** tab choose the dongle and the interface and **Start the border router**. It joins the network from the backup's settings, and the boards follow (they're found again at their new addresses by themselves, within a refresh).

**With the border router elsewhere** (a Raspberry Pi with OTBR, a commercial one), on a Debian 12 VM on the same network, as a user `hacoap`:
1. `sudo apt install git python3-venv curl`, clone the repository (the `fleet-manager` branch), then from `manager/`: `python3 -m venv .venv` and `.venv/bin/pip install -r requirements.txt` (or `scripts/install-server.sh`, which also prepares Docker and IPv6 forwarding).
2. **The route to the boards:** Debian's network service takes it from the border router's announcements. To keep it if those lapse, add it once with metric 1024 (the announced one stays preferred), for example in `/etc/netplan/60-thread-route.yaml`: `routes: [{to: <the Thread prefix>/64, via: <the border router's fe80:: address>, metric: 1024}]` under the interface (`ip -6 route` shows the announced route and its `via`). Check with `ping -6 <a board's address>`.
3. **Builds (optional):** `scripts/setup.sh` from the checkout installs the toolchain and the SDK (about 6 GB); copy `application/keys/` (and `local.conf`) from your PC, readable only by that user.
4. **Start it with the machine:** a systemd service running `<checkout>/manager/.venv/bin/python -m hacoap_manager --no-browser --workdir <checkout>` as that user (`Restart=on-failure`), then `sudo systemctl enable --now <service>`. Its data folder is `~/.local/share/hacoap-manager`: restore a backup there from the page.
5. **Open it:** from your PC through an SSH tunnel (`ssh -N -L 8710:127.0.0.1:8710 hacoap@<server>`, then `http://localhost:8710`; see [Reaching the server](#reaching-the-server-ssh-and-vs-code) to set up SSH from any PC), which counts as the computer itself; or allow other devices (Settings → **Other devices**, set up through the tunnel) and open `http://<server>:8710` from the network chosen, ZeroTier included.

## Reaching the server: SSH and VS Code
From any PC on your ZeroTier network, at home or away, you can open a shell on the server, open its page, and edit its code in VS Code.

| | |
|---|---|
| User | `hacoap` |
| From anywhere (ZeroTier) | `10.243.120.130`, called `hacoap` in your SSH config |
| At home (home network) | `192.168.50.178`, called `hacoap-lan` |
| How you sign in | SSH keys only: password login is off |
| The server's own key | `SHA256:QrVf83X9noTSwHB7HFWQsz/DJrmV4RTVVRxQGoPpzc8` (check it the first time a PC connects) |

### Adding a PC
Do this once per PC (Windows, macOS or Linux).
1. **Join the ZeroTier network.**
   - Install ZeroTier on the PC and join your network. To find its ID, run `sudo zerotier-cli listnetworks` on the server, or look in [ZeroTier Central](https://my.zerotier.com).
   - The network is private: in ZeroTier Central, open the network, find the new PC under **Members**, and tick **Auth**.
   - Check that the PC can reach the server: `ping 10.243.120.130`.
2. **Run the script on the PC.** From a clone of this repository, run `scripts\connect-to-server.ps1` (Windows PowerShell) or `scripts/connect-to-server.sh` (macOS, Linux). It:
   - makes the PC its own SSH key, `~/.ssh/hacoap-server`;
   - adds `hacoap` and `hacoap-lan` to `~/.ssh/config`;
   - prints one command.

   It's safe to run again.
3. **Let the PC's key in.** Run the printed command on a PC that can already connect. It adds the key to the server's `~/.ssh/authorized_keys`. With no such PC at hand, log in on the VM's console in Proxmox (the VM → **Console**) and add the key's line to that file there.
4. **Test it:** run `ssh hacoap hostname` on the new PC. The first time, ssh shows the server's key: answer yes only if it's the one in the table above.

Without the script, the same by hand:
```
ssh-keygen -t ed25519 -f ~/.ssh/hacoap-server -C "<this PC> for hacoap"
```
Then add this to `~/.ssh/config`:
```
Host hacoap
  HostName 10.243.120.130
  User hacoap
  IdentityFile ~/.ssh/hacoap-server
  IdentitiesOnly yes

Host hacoap-lan
  HostName 192.168.50.178
  User hacoap
  IdentityFile ~/.ssh/hacoap-server
  IdentitiesOnly yes
```
Then add the line of `~/.ssh/hacoap-server.pub` to the server's `~/.ssh/authorized_keys` (step 3).

### Using it
- **A shell on the server:** `ssh hacoap` (or `ssh hacoap-lan` at home).
- **The app's page:** run `ssh -N -L 8710:127.0.0.1:8710 hacoap` and leave it running (it holds the tunnel open, so it doesn't return until Ctrl+C), then open `http://localhost:8710` on the same computer. If the app runs on that computer too, it already has port 8710: use another, such as `-L 8711:127.0.0.1:8710` and `http://localhost:8711`. Through the tunnel, the page counts as the server itself, so there's no sign-in. You can also allow other devices (Settings → **Other devices**, with ZeroTier ticked) and open `http://10.243.120.130:8710` with the password.
- **VS Code:** install the **Remote - SSH** extension. Then, from the command palette (F1):
  1. Run **Remote-SSH: Connect to Host…** and choose `hacoap`.
  2. Open the folder `/home/hacoap/ha-coap-server`.

  The first connection takes a minute, while VS Code installs its server part there. To open the app's page from VS Code: in the **Ports** panel, forward port 8710, then open `http://localhost:8710`.

### Changing the code on the server
The server's checkout is on the `fleet-manager` branch, and commits as Yann.
1. **Once, let the server push to GitHub:** in a terminal on the server, run:
   ```
   gh auth login
   gh auth setup-git
   ```
   Choose GitHub.com, HTTPS, and log in with a web browser: it shows a code to enter at github.com/login/device.
2. **Apply a change:**
   - Python code: restart the app with `sudo systemctl restart hacoap-manager`. Its log is `journalctl -u hacoap-manager -f`.
   - The page (HTML, JS, CSS): reload the page.
3. **Commit and push when you're done.** Pull on your other PCs before editing there, so there's one version of the code. Updates of the server's code stop while it has changes that aren't committed or pushed, so nothing there is overwritten.

### Removing a PC
1. Delete its line from `~/.ssh/authorized_keys` on the server. Each line ends with the PC's name, such as `talho@YANN-MACHINE for hacoap`.
2. Remove the PC from the network's **Members** in ZeroTier Central.

### When it doesn't connect
- **It waits, then times out:**
  - Check that the PC is on the ZeroTier network and authorized: `zerotier-cli listnetworks` should show `OK` and a `10.243.x.x` address.
  - At home, try `ssh hacoap-lan`.
- **`Permission denied (publickey)`:**
  - The PC's key isn't on the server yet (step 3), or
  - ssh isn't using it: check `IdentityFile` in `~/.ssh/config`.
- **`REMOTE HOST IDENTIFICATION HAS CHANGED`:**
  - Expected if the server was reinstalled. Otherwise, something is in the way.
  - Compare the key it shows with the one in the table above. If it matches, run `ssh-keygen -R 10.243.120.130` and connect again.

## Security
- The server listens on 127.0.0.1: other computers on the network can't open it, unless you allow other devices (Settings → **Other devices**, off by default). Then it also listens on this computer's address in the networks chosen, and a device there must sign in with the password; turning that on, the networks, the password and stopping the app only change from the computer itself.
- Other websites open in the same browser can't use it either. The server only answers requests addressed to 127.0.0.1 or localhost (or, for another device, to this computer's address in a chosen network), which blocks DNS rebinding. Every change must carry an `X-HACoap` header, which a page from another site can't add, and a signed-in device's cookie is never sent by another site (`SameSite=Strict`).
- On the computer itself there is no login: anyone using this computer's account (or an SSH tunnel to it) can use it.
- The app only contacts the internet if you turn on **Check GitHub for app updates** (or click **Check now**): one request to GitHub's public releases API. And on the **Border router** tab, with a border router in Docker here: opening the tab asks Docker Hub's public list of the image's builds (at most every 6 hours, or at **check now**), and **Update** downloads the newest one. It contacts your Home Assistant only when you click **Check** or **Import history**.
- The Home Assistant token gives full access to your Home Assistant: it stays in its own file (`ha-token`), never in backups, problem reports or the page. Remove it by saving an empty token, and revoke it in Home Assistant if this PC is lost.
- Pictures (floor plan, plant photos) must be PNG, JPEG or WebP, checked from their content, never SVG, which can carry scripts.
- The devices' mcumgr has no authentication (see the main README's Security section). What protects the boards is the signing key: they only boot images signed with it.

## Trying it without a board
The quickest: Settings → **Try the demo** (above). For tests, or to point the app itself at simulated boards:

The simulated device answers like a real one: mcumgr over UDP, CoAP, and MCUboot's slots, including reverting an image that isn't confirmed.
```
python -m hacoap_manager.simdevice          # mcumgr on 127.0.0.1:1337, CoAP on 127.0.0.1:5683
```
It also announces itself over mDNS like a real board, so **Find devices** finds it (as `ha-coap-1a2b3c4d` at `127.0.0.1`; `--no-mdns` turns that off), or add it by address `127.0.0.1`. Discovery only accepts a loopback address from the simulator, which marks its announcement as simulated. To try an update, add any `app_update.bin`: the simulator accepts unsigned images too. `--border-router api` adds a simulated border router for the Network page.

A whole fleet: `python -m hacoap_manager.simdevice --count 9 --border-router api` simulates 9 devices at 127.0.0.1 to 127.0.0.9 (up to 200 work). With `--count 24`, 24 devices at 127.0.0.1 to 127.0.0.24, each with its own readings and battery, every fifth running an older image (v0.9.0). The border router places them all on the map, spread over five routers. Windows and Linux answer on every 127.0.0.x address. macOS needs the extra addresses added first: `for i in $(seq 2 24); do sudo ifconfig lo0 alias 127.0.0.$i up; done`.

## Development

| Path | What |
|---|---|
| `hacoap_manager/app.py` | The web server: API, live events (WebSocket), the page |
| `hacoap_manager/inventory.py` | Discovery, adding devices, refreshing their status (and their restarts, from `diag`), the boards' own settings |
| `hacoap_manager/updates.py` | Update jobs: upload, test, reset, check, confirm |
| `hacoap_manager/mcumgr.py` | mcumgr over UDP or USB serial, through [smpclient](https://github.com/intercreate/smpclient) |
| `hacoap_manager/coap.py` | A small CoAP client for `info`, `data`, `ping` and `log` |
| `hacoap_manager/discovery.py` | mDNS/DNS-SD (zeroconf) |
| `hacoap_manager/mcuboot.py` | Reads an image's version and hash |
| `hacoap_manager/builds.py`, `kconfig.py` | Build profiles (from `application/Kconfig`), checks, the build runner |
| `hacoap_manager/fleet.py` | The dashboard: battery forecasts, release status, plants that need water, weak links |
| `hacoap_manager/alerts.py` | Alerts: raised, cleared, sent to the page |
| `hacoap_manager/signing.py` | Who signed an image: your key, the development key, another one |
| `hacoap_manager/pictures.py` | Plant photos and the floor plan picture: checks and storage |
| `hacoap_manager/report.py` | The problem report, and the recent log it includes |
| `hacoap_manager/appupdate.py` | The check for a newer app release on GitHub |
| `hacoap_manager/doctor.py` | Check my connection: border router, mDNS, the route, each board's speed |
| `hacoap_manager/homeassistant.py` | Importing the boards' history from Home Assistant, and keeping its token |
| `hacoap_manager/autostart.py` | Starting with the computer (Run key, LaunchAgent, XDG autostart) |
| `hacoap_manager/housekeeping.py` | The data folder's size, and deleting old data |
| `hacoap_manager/summary.py` | The weekly summary |
| `hacoap_manager/feed.py` | The activity feed: updates, alerts, parent changes, pump runs, photos and builds, newest first |
| `hacoap_manager/demo.py` | The demo: simulated boards following a plant model, two weeks of history, starting it from the app |
| `hacoap_manager/setup_tools.py` | The Builds tab's setup buttons (toolchain, signing key, PSKd, SWD tools), and runs SWD flashes |
| `hacoap_manager/swd.py` | Flashing a board over SWD: J-Link probes, the builds to flash, the `nrfutil device` commands |
| `hacoap_manager/console.py` | The console: a serial port, or a board's log over the air |
| `hacoap_manager/backup.py` | Backups, restore, the device list as CSV |
| `hacoap_manager/otbr.py`, `network.py` | The border router's REST API (both generations), the Network page's map and change log |
| `hacoap_manager/otctl.py` | The same map through the border router's command line (`ot-ctl` in its Docker container) |
| `hacoap_manager/borderrouter.py`, `static/js/borderrouter.js` | The Border router tab: the container (status, restart, pinned updates with a way back, log), its network's settings (kept in the backups), setting it up, adding boards over the air (commissioner), moving to another channel (pending dataset) |
| `../scripts/install-server.sh` | Prepares a Linux machine for the app and the border router (Docker, IPv6 forwarding, the service) |
| `hacoap_manager/simborder.py` | A simulated border router REST API, with a small made-up network |
| `hacoap_manager/db.py` | The SQLite database |
| `hacoap_manager/simdevice.py` | The simulated device |
| `hacoap_manager/static/` | The page: `index.html`, `style.css`, `themes.css`, and Bootstrap, fonts and icons in `vendor/`. No build step, nothing loaded from the internet |
| `hacoap_manager/static/js/` | The page's JavaScript, as ES modules: `main.js` starts it; `core.js` holds the shared state and helpers; one module per tab or feature (`dashboard`, `devices`, `device`, `network` (the map's shared parts and the mesh), `netframe` (the Network page around the map), `tree`, `floorplan`, `updates`, `images`, `builds`, `console`, `settings`, `board` (a board's health and its own settings), `timeline` (a board's timeline), `graphs` (the Charts tab), `motion` (the animations), `pages` for the wall and summary, `mode` (simple or advanced) and `simple` (the simple view), `palette` for Ctrl+K, `live` for live events and the status bar, `themes`, `charts`, `tabs`). Each module imports what it uses and wires its own part of the page as it loads |
| `tests/` | Tests against the simulated device, and every tab opened in a headless browser (Chrome, Chromium or Edge, when installed) |

```
pip install -r requirements-dev.txt
python -m pytest            # the tests
python build_app.py         # the packaged app, in dist/
dist/hacoap-manager --self-test
```
CI runs the tests and builds the packaged app on Windows, macOS and Linux (job `fleet-manager`).

**Making a release:**
1. Set the new version in `hacoap_manager/__init__.py` (`__version__`), and describe the changes under a `## <version>` heading at the top of `CHANGELOG.md`.
2. Commit, then tag and push: `git tag manager-v<version>` and `git push origin manager-v<version>`.
3. The **Fleet manager release** workflow tests and packages the app for Windows, macOS, Linux and Linux on ARM, checks that the tag matches the version, and publishes a GitHub release with the zips and the changelog section.

The same workflow can be run by hand from the Actions tab: it then only builds the packages, without a release.

**Not covered by the tests yet:** USB serial (there's no simulated serial port), flashing over SWD (nrfutil is replaced by stand-ins), real Thread timing, and a real border router's REST API (the simulated one follows ot-br-posix's published API and source). They need the hardware. Builds are tested with a stand-in for the build script (CI has no nRF toolchain for the app's tests); a real build through the app was checked on Windows.
