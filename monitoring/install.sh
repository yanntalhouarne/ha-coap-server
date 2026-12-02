#!/bin/bash
# Prometheus and Grafana on the server, beside the fleet manager (sudo bash monitoring/install.sh).
# Runs again safely: it replaces the containers, keeps their data and Grafana's password.
#
#   Prometheus  127.0.0.1:9090 only. Reads the fleet manager's /metrics every minute, keeps 3 years.
#   Grafana     127.0.0.1:3000 only, served by the fleet manager under /grafana/ (its Grafana menu
#               item), signed in as the app's user (Grafana's auth proxy, trusted from 127.0.0.1 only).
#               Its data source and dashboards come from this repository (monitoring/grafana).
#   Backups     nightly at 03:30, Prometheus's history and Grafana's data to the TrueNAS share
#               (monitoring/backup-metrics.sh), before TrueNAS copies it to Google Drive at 04:00.
set -euo pipefail

PROMETHEUS_IMAGE="prom/prometheus:v3.4.1"
GRAFANA_IMAGE="grafana/grafana-oss:12.0.2"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA=/var/lib/hacoap-monitoring
PASSWORD_FILE="$DATA/grafana-admin-password"

[ "$(id -u)" = 0 ] || { echo "Run it with sudo: sudo bash $0"; exit 1; }
command -v docker >/dev/null || { echo "Docker isn't installed (scripts/install-server.sh installs it)"; exit 1; }

mkdir -p "$DATA/prometheus" "$DATA/grafana"
chown 65534:65534 "$DATA/prometheus"   # Prometheus runs as nobody
chown 472:0 "$DATA/grafana"            # Grafana runs as its user, 472
chmod 755 "$DATA"
if [ ! -s "$PASSWORD_FILE" ]; then
  printf '%s' "$(head -c 18 /dev/urandom | base64 | tr -d '/+=\n')" > "$PASSWORD_FILE"   # no newline in it
  NEW_PASSWORD=1
fi
chown 472:0 "$PASSWORD_FILE"
chmod 400 "$PASSWORD_FILE"

echo "== images"
docker pull -q "$PROMETHEUS_IMAGE"
docker pull -q "$GRAFANA_IMAGE"

echo "== Prometheus"
docker rm -f hacoap-prometheus >/dev/null 2>&1 || true
docker run -d --name hacoap-prometheus --restart unless-stopped --network host \
  -v "$HERE/prometheus.yml:/etc/prometheus/prometheus.yml:ro" \
  -v "$DATA/prometheus:/prometheus" \
  "$PROMETHEUS_IMAGE" \
  --config.file=/etc/prometheus/prometheus.yml \
  --storage.tsdb.path=/prometheus \
  --storage.tsdb.retention.time=3y \
  --storage.tsdb.retention.size=8GB \
  --web.listen-address=127.0.0.1:9090 \
  --web.enable-admin-api \
  --web.enable-lifecycle >/dev/null

echo "== Grafana"
docker rm -f hacoap-grafana >/dev/null 2>&1 || true
docker run -d --name hacoap-grafana --restart unless-stopped --network host \
  -v "$DATA/grafana:/var/lib/grafana" \
  -v "$PASSWORD_FILE:/run/secrets/grafana-admin-password:ro" \
  -v "$HERE/grafana/provisioning:/etc/grafana/provisioning:ro" \
  -v "$HERE/grafana/dashboards:/etc/grafana/dashboards:ro" \
  -e GF_SERVER_HTTP_ADDR=127.0.0.1 \
  -e GF_SERVER_HTTP_PORT=3000 \
  -e GF_SERVER_DOMAIN=localhost \
  -e GF_SERVER_ROOT_URL=http://localhost:3000/grafana/ \
  -e GF_SERVER_SERVE_FROM_SUB_PATH=true \
  -e GF_AUTH_PROXY_ENABLED=true \
  -e GF_AUTH_PROXY_HEADER_NAME=X-WEBAUTH-USER \
  -e GF_AUTH_PROXY_HEADER_PROPERTY=username \
  -e GF_AUTH_PROXY_AUTO_SIGN_UP=false \
  -e GF_AUTH_PROXY_WHITELIST=127.0.0.1 \
  -e GF_AUTH_DISABLE_SIGNOUT_MENU=true \
  -e GF_LIVE_MAX_CONNECTIONS=0 \
  -e GF_SECURITY_ALLOW_EMBEDDING=true \
  -e GF_SECURITY_ADMIN_USER=admin \
  -e GF_SECURITY_ADMIN_PASSWORD__FILE=/run/secrets/grafana-admin-password \
  -e GF_USERS_ALLOW_SIGN_UP=false \
  -e GF_AUTH_ANONYMOUS_ENABLED=false \
  -e GF_ANALYTICS_REPORTING_ENABLED=false \
  -e GF_ANALYTICS_CHECK_FOR_UPDATES=false \
  -e GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES=false \
  -e GF_NEWS_NEWS_FEED_ENABLED=false \
  -e GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=/etc/grafana/dashboards/hacoap-fleet.json \
  "$GRAFANA_IMAGE" >/dev/null

echo "== the nightly backup"
command -v sqlite3 >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -y -q sqlite3 >/dev/null
install -m 755 "$HERE/backup-metrics.sh" /usr/local/sbin/hacoap-metrics-backup
cat > /etc/systemd/system/hacoap-metrics-backup.service <<'UNIT'
[Unit]
Description=Back up Prometheus's history and Grafana's data to the TrueNAS share
After=network-online.target remote-fs.target docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/hacoap-metrics-backup
Nice=10
UNIT
cat > /etc/systemd/system/hacoap-metrics-backup.timer <<'UNIT'
[Unit]
Description=Back up Prometheus and Grafana every night, before TrueNAS copies the share to Google Drive

[Timer]
OnCalendar=*-*-* 03:30:00
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now hacoap-metrics-backup.timer >/dev/null

echo "== waiting for them"
for i in $(seq 1 60); do curl -fs http://127.0.0.1:9090/-/ready >/dev/null && break; sleep 1; done
curl -fs http://127.0.0.1:9090/-/ready >/dev/null && echo "Prometheus: ready" || echo "Prometheus: NOT ready (docker logs hacoap-prometheus)"
for i in $(seq 1 90); do curl -fs http://127.0.0.1:3000/grafana/api/health >/dev/null && break; sleep 1; done
curl -fs http://127.0.0.1:3000/grafana/api/health >/dev/null && echo "Grafana: ready" || echo "Grafana: NOT ready (docker logs hacoap-grafana)"

echo
echo "Grafana: in the fleet manager, its grafana menu item (http://<this server>:8710/grafana/)"
echo "Its admin user, for when the fleet manager is down (an SSH tunnel to port 3000, then /grafana/): admin"
if [ "${NEW_PASSWORD:-0}" = 1 ]; then
  echo "Its password, made now (keep it in your password manager): $(cat "$PASSWORD_FILE")"
else
  echo "Its password is in $PASSWORD_FILE (sudo cat it)"
fi
