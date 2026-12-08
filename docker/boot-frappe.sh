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

if ! grep -qx "mailclient" sites/apps.txt 2>/dev/null; then
  echo "mailclient" >> sites/apps.txt
fi

/home/frappe/frappe-bench/env/bin/pip install --no-deps --no-build-isolation -e /home/frappe/frappe-bench/apps/mailclient >/dev/null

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

bench --site "${SITE_NAME}" set-config developer_mode 1
bench --site "${SITE_NAME}" set-config ignore_csrf 0

mkdir -p sites/assets/mailclient
ln -sfn /home/frappe/frappe-bench/apps/mailclient/mailclient/public sites/assets/mailclient

exec /home/frappe/frappe-bench/env/bin/gunicorn \
  --chdir=/home/frappe/frappe-bench/sites \
  --bind=0.0.0.0:8000 \
  --threads="${GUNICORN_THREADS:-4}" \
  --workers="${GUNICORN_WORKERS:-2}" \
  --worker-class=gthread \
  --worker-tmp-dir=/dev/shm \
  --timeout=120 \
  frappe.app:application
