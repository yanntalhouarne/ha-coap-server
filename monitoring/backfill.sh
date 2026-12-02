#!/bin/bash
# Imports the fleet manager's history into Prometheus, once (sudo bash monitoring/backfill.sh):
# backfill.py writes it as OpenMetrics, promtool makes it Prometheus blocks, they go into its data,
# and Prometheus restarts to read them. Grafana then shows the charts from the fleet manager's first
# readings. A second run is refused (the history would be there twice): delete the marker to force it.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA=/var/lib/hacoap-monitoring/prometheus
DB="${DB:-/home/hacoap/.local/share/hacoap-manager/manager.db}"
MARKER="$DATA/.backfilled"

[ "$(id -u)" = 0 ] || { echo "Run it with sudo: sudo bash $0"; exit 1; }
if [ -e "$MARKER" ]; then
  echo "Already imported ($(cat "$MARKER")). To import again, delete $MARKER first"
  exit 1
fi

echo "== the history, from the fleet manager's database"
python3 "$HERE/backfill.py" --db "$DB" --out "$DATA/backfill.om"
chmod 644 "$DATA/backfill.om"

echo "== as Prometheus blocks"
docker exec hacoap-prometheus rm -rf /prometheus/backfill-blocks
docker exec hacoap-prometheus promtool tsdb create-blocks-from openmetrics --max-block-duration=24h \
  /prometheus/backfill.om /prometheus/backfill-blocks | tail -3
for block in "$DATA"/backfill-blocks/*/; do
  mv "$block" "$DATA/"
done
rm -rf "$DATA/backfill-blocks" "$DATA/backfill.om"

echo "== Prometheus reads them"
docker restart hacoap-prometheus >/dev/null
for i in $(seq 1 60); do curl -fs http://127.0.0.1:9090/-/ready >/dev/null && break; sleep 1; done
date -Is > "$MARKER"
echo "Done: Grafana's charts go back to the fleet manager's first readings"
