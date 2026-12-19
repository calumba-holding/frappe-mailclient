#!/usr/bin/env bash
set -euo pipefail

BENCH_DIR="/home/frappe/frappe-bench"
SITE_NAME="${FRAPPE_SITE_NAME:-mailclient.localhost}"
cd "${BENCH_DIR}"

if [ ! -f "sites/common_site_config.json" ] || [ "$(cat sites/common_site_config.json)" = "{}" ]; then
  cat > sites/common_site_config.json <<'EOF'
{
  "db_host": "db",
  "db_port": 3306,
  "redis_cache": "redis://redis-cache:6379",
  "redis_queue": "redis://redis-queue:6379",
  "redis_socketio": "redis://redis-queue:6379",
  "socketio_port": 9000,
  "developer_mode": 1,
  "serve_default_site": true,
  "default_site": "mailclient.localhost"
}
EOF
fi

cat > sites/apps.txt <<'EOF'
frappe
mailclient
EOF

SITE_PKGS="$(/home/frappe/frappe-bench/env/bin/python -c 'import site; print(site.getsitepackages()[0])')"
echo "/home/frappe/frappe-bench/apps/mailclient" > "${SITE_PKGS}/mailclient.pth"
/home/frappe/frappe-bench/env/bin/python -c "import mailclient"

if [ ! -d "sites/${SITE_NAME}" ]; then
  bench new-site "${SITE_NAME}" \
    --mariadb-root-password admin \
    --admin-password admin \
    --db-host db \
    --db-root-username root \
    --no-mariadb-socket \
    --install-app mailclient
else
  bench --site "${SITE_NAME}" migrate
fi

mkdir -p sites/assets
for item in /home/frappe/frappe-bench/assets/*; do
  base="$(basename "$item")"
  if [ ! -e "sites/assets/${base}" ]; then
    ln -sfn "$item" "sites/assets/${base}"
  fi
done
mkdir -p sites/assets/mailclient
rm -rf sites/assets/mailclient/frontend
ln -sfn /home/frappe/frappe-bench/apps/mailclient/mailclient/public/frontend sites/assets/mailclient/frontend

# Socket.IO runs in a separate container and has a dedicated browser port in this stack.
bench set-config -g webserver_host backend
bench set-config -g -p webserver_port 8000
export MAILCLIENT_SOCKETIO_URL="${MAILCLIENT_SOCKETIO_URL:-http://${SITE_NAME}:19000/${SITE_NAME}}"

exec bench serve --port 8000 --noreload
