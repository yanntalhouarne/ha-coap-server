# Monitoring: Prometheus and Grafana

Charts of the fleet over months: the plants, the batteries, the network and the boards' radios.

- **The fleet manager** gives its numbers at `/metrics` (`manager/hacoap_manager/metrics.py`):
  - each board's soil, air, battery, link and radio counters
  - its parent changes, restarts and last ping
  - the open alerts

  Read on the server itself, or by a signed-in device.
- **Prometheus** reads them every minute and keeps 3 years (8 GB at most, far more than the fleet
  needs). It listens on the server only (127.0.0.1:9090).
- **Grafana** charts them: the **ha-coap fleet** dashboard, its home page. It listens on the server
  only (127.0.0.1:3000). The fleet manager serves it under `/grafana/`: its **grafana** menu item,
  and a **grafana** button on each board's page, which shows that board only. It's signed in as you
  already: whoever may use the app (this computer, a signed-in device) may use Grafana, through the
  app. Dashboard links can't. Grafana trusts the app's word only from 127.0.0.1 (its auth proxy).

## Installing (on the server)

```bash
cd ~/ha-coap-server
sudo bash monitoring/install.sh
```

It runs both as Docker containers (`hacoap-prometheus`, `hacoap-grafana`) on the host's network,
restarting with the server. It keeps their data in `/var/lib/hacoap-monitoring`, and installs the
nightly backup.

The first time, it prints Grafana's admin password: keep it in your password manager. It's also in
`/var/lib/hacoap-monitoring/grafana-admin-password`. You need it only when the fleet manager is down:
an SSH tunnel to the server's port 3000, then `http://localhost:3000/grafana/`. Running the script again replaces the
containers and keeps the data and the password, for example after changing an image version in
it.

## The history from before Prometheus

`sudo bash monitoring/backfill.sh`, once after installing, imports the fleet manager's history
into Prometheus (`backfill.py` reads its database, `promtool` makes Prometheus blocks of it). The
charts then go back to the fleet manager's first readings:
- soil, air humidity, temperature and battery
- USB power
- each board's link margin as its router hears it
- the pings, the restarts and the router changes

Each reading is repeated every 4 minutes until the next one, as Prometheus would have read it. The
board's own signal and the radio counters start with Prometheus, because the fleet manager keeps
only their latest values. A second run is refused, so nothing is imported twice.

## The dashboard

`grafana/dashboards/hacoap-fleet.json` is made by `make_dashboard.py`: change the script, run
`python monitoring/make_dashboard.py`, and commit both. Grafana reads the dashboards folder every
minute, so a deploy (`git pull` on the server) updates it. It shows:

- **At a glance:** boards online, boards not answering, plants that need water, open alerts, the
  lowest battery, router changes in the last 24 hours.
- **The plants:** soil moisture, temperature and air humidity.
- **The batteries:** level, voltage and days left.
- **The network:** how well each board hears its parent and its parent hears it, router changes
  per day, and the round trip.
- **The radios** (firmware of Dec 1 and newer): frames sent again, lost, and not sent because the
  channel was busy.
- **The boards:** restarts per day, and each board's firmware.

The **Board** menu at the top picks which boards the charts show.

## Backups

`backup-metrics.sh`, installed as `/usr/local/sbin/hacoap-metrics-backup`, runs every night at
03:30 (`hacoap-metrics-backup.timer`):

- it takes a Prometheus snapshot and copies Grafana's database
- it writes both as `monitoring-<date>.tar.gz` into `/mnt/nas/hacoap-backups/metrics`, the TrueNAS
  share the fleet manager copies its own backups to, keeping the last 7
- TrueNAS's Cloud Sync task copies that share to Google Drive at 04:00, this folder included

The dashboards themselves are in this repository, not in the backups.

**Restoring:**

1. Stop Prometheus: `docker stop hacoap-prometheus`.
2. Unpack the archive's snapshot folder in place of `/var/lib/hacoap-monitoring/prometheus`, owned
   by `65534:65534`.
3. Put `grafana.db` in `/var/lib/hacoap-monitoring/grafana`, owned by `472`.
4. Run `install.sh` again.

Most of the history is also in the fleet manager's own database, already backed up: readings, link
samples, round trips, router changes and restarts. What Prometheus adds is the minute-by-minute
view and the radio counters over time.
