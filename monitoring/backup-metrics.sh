#!/bin/bash
# hacoap-metrics-backup: Prometheus's history (a snapshot) and Grafana's own data (its users and
# settings: the dashboards are in the repository), as one archive in the TrueNAS share the fleet
# manager copies its backups to, the last KEEP kept. TrueNAS's Cloud Sync task copies that share's
# folders to Google Drive, this one ('metrics') included. Run nightly by monitoring/install.sh's timer.
set -euo pipefail
umask 077   # the archive holds Grafana's password hash

SHARE="${SHARE:-/mnt/nas/hacoap-backups}"
DEST="$SHARE/metrics"
DATA="${DATA:-/var/lib/hacoap-monitoring}"
KEEP="${KEEP:-7}"
PROMETHEUS="${PROMETHEUS:-http://127.0.0.1:9090}"

log() { echo "hacoap-metrics-backup: $*"; }

# The share, not this machine's disk
if ! mountpoint -q "$SHARE"; then
  log "$SHARE isn't mounted (is TrueNAS up?): nothing written"
  exit 1
fi
mkdir -p "$DEST"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# Prometheus's snapshot: hard links to its data at this moment, in its data folder
name="$(curl -fsS -X POST "$PROMETHEUS/api/v1/admin/tsdb/snapshot" |
        python3 -c 'import json, sys; print(json.load(sys.stdin)["data"]["name"])')"
[ -n "$name" ] || { log "Prometheus gave no snapshot"; exit 1; }
snapshot="$DATA/prometheus/snapshots/$name"
trap 'rm -rf "$WORK" "$snapshot"' EXIT

# Grafana's database, copied consistently when sqlite3 is there
if [ -f "$DATA/grafana/grafana.db" ]; then
  if command -v sqlite3 >/dev/null; then
    sqlite3 "$DATA/grafana/grafana.db" ".backup '$WORK/grafana.db'"
  else
    cp "$DATA/grafana/grafana.db" "$WORK/grafana.db"
  fi
fi

stamp="$(date +%Y%m%d-%H%M%S)"
archive="$DEST/monitoring-$stamp.tar.gz"
tar -czf "$archive.part" -C "$DATA/prometheus/snapshots" "$name" -C "$WORK" $( [ -f "$WORK/grafana.db" ] && echo grafana.db )
mv "$archive.part" "$archive"   # whole, or not there
log "wrote $archive ($(du -h "$archive" | cut -f1))"

ls -1 "$DEST"/monitoring-*.tar.gz 2>/dev/null | sort | head -n -"$KEEP" | while read -r old; do
  rm -f "$old" && log "removed $(basename "$old")"
done
