#!/usr/bin/env bash
# Deploy mailclient to erp.cyberheld.at. Runs on the server as the frappe user.
#
# Usage: deploy.sh [--dry-run] <40-hex commit sha>
#
# Mirrors cyberheld-case-management's battle-tested deploy safeguards:
# - Shared flock on logs/deploy.lock (coordinates with case_management & cyberheld_case_management)
# - Deploy state file logs/deploy-mailclient.state (refuses while dirty)
# - Preflight checks (clean tree, main branch, developer_mode=0, maintenance_mode=0, 0 doc locks, disk space)
# - Automatic DB backup before any change
# - Refuses unexpected pyproject.toml dependency changes (deploy manually with env snapshot)
# - Clear-cache + migrate (with 5-min DocumentLockedError retry), conditional frontend build,
#   workers-before-web supervisor restart, health checks, 30s Error Log watch, and automatic rollback.
set -euo pipefail

LIVE_BENCH=/home/frappe/frappe-bench-v16
LIVE_SITE=erp.cyberheld.at
LIVE_BACKUP_DIR=/mnt/HC_Volume_103740802/frappe-backups
BENCH_DIR=${BENCH_DIR:-$LIVE_BENCH}
SITE=${SITE:-$LIVE_SITE}
BACKUP_DIR=${BACKUP_DIR:-$LIVE_BACKUP_DIR}
HEALTH_URL=https://$SITE/login
APP_URL=https://$SITE/mailclient
FAVICON_URL=https://$SITE/assets/mailclient/frontend/favicon.svg
SETTLE_SECONDS=${SETTLE_SECONDS:-30}
MIN_FREE_GB_DATA=10
MIN_FREE_GB_ROOT=2
APP=mailclient
REMOTE=origin
BRANCH=${BRANCH:-main}
APP_DIR=$BENCH_DIR/apps/$APP
STATE_FILE=logs/deploy-$APP.state
RESTART_CMD=(sudo -n /usr/bin/supervisorctl restart frappe-bench-v16-workers: frappe-bench-v16-web:)

DRY_RUN=0
if [[ ${1:-} == --dry-run ]]; then
	DRY_RUN=1
	shift
fi
TARGET=${1:-}

log() { printf '%s [deploy %s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$APP" "$*"; }
die() {
	log "ERROR: $*"
	exit 1
}
run() {
	log "+ $*"
	((DRY_RUN)) || "$@"
}
bench_site() { run bench --site "$SITE" "$@"; }

rollback() {
	local failed=
	log "deploy failed (exit $1): rolling back code to $PREV"
	run git -C "$APP_DIR" reset --hard "$PREV" || failed+=" reset"
	migrate || failed+=" migrate"
	if assets_changed; then
		run mkdir -p "$APP_DIR/node_modules" || true
		run bench build --app "$APP" || failed+=" build"
	fi
	restart || failed+=" restart"
	site_up || failed+=" login"
	controllers_load || failed+=" controllers"
	[[ -n $failed ]] || rm -f "$STATE_FILE" || failed=" state-removal"
	if [[ -n $failed ]]; then
		log "ROLLBACK FAILED at$failed. $STATE_FILE stays and every deploy refuses until repaired."
		return 1
	fi
	log "rollback done, site is up on $PREV"
}

on_exit() {
	local rc=$?
	set +e
	if ((rc != 0 && CODE_CHANGED && !DRY_RUN)); then
		rollback "$rc" || rc=3
	fi
	if ((rc != 0)) && [[ -n $BACKUP_FILE ]]; then
		log "FAILED. The database was NOT restored. Backup: $BACKUP_FILE"
	fi
	exec >&- 2>&-
	wait "$TEE_PID"
	exit "$rc"
}

[[ $# -eq 1 && ${#TARGET} -eq 40 && $TARGET != *[!0123456789abcdef]* ]] || {
	echo "usage: $0 [--dry-run] <40-hex commit sha>" >&2
	exit 2
}
((DRY_RUN)) || [[ $BENCH_DIR == "$LIVE_BENCH" && $SITE == "$LIVE_SITE" && $BACKUP_DIR == "$LIVE_BACKUP_DIR" && $BRANCH == main ]] || {
	echo "a real run deploys only main to the live site; set BENCH_DIR, SITE, BRANCH or BACKUP_DIR only with --dry-run" >&2
	exit 2
}

cd "$BENCH_DIR"
mkdir -p logs
LOG_FILE=logs/deploy.log
((DRY_RUN)) && LOG_FILE=/dev/null
trap '' HUP PIPE
trap 'exit 143' TERM INT
exec </dev/null > >(tee -p -a "$LOG_FILE") 2>&1
TEE_PID=$!
CODE_CHANGED=0
BACKUP_FILE=
trap on_exit EXIT

# --- lock (shared with case_management & cyberheld_case_management deploys) ---
exec 9>logs/deploy.lock
flock -n 9 || die "another deploy is running (logs/deploy.lock)"
log "deploy $TARGET to $SITE (dry-run=$DRY_RUN)"

# --- preflight --------------------------------------------------------------
if [[ -e $STATE_FILE ]]; then
	log "ERROR: $STATE_FILE exists: a previous deploy did not prove healthy. Repair the site, then remove the file."
	exit 3
fi

free_gb() { df -Pk "$1" | awk 'NR == 2 { print int($4 / 1048576) }'; }
config_value() {
	python3 - "$1" "sites/common_site_config.json" "sites/$SITE/site_config.json" <<'EOF'
import json, sys
key, *files = sys.argv[1:]
value = 0
for f in files:
    try:
        value = json.load(open(f)).get(key, value)
    except FileNotFoundError:
        pass
print(int(value or 0))
EOF
}

document_locks() {
	python3 - "sites/$SITE/locks" <<'EOF'
import os, sys, time
try:
    entries = list(os.scandir(sys.argv[1]))
except FileNotFoundError:
    entries = []
hex_digits = set("0123456789abcdef")
ages = []
for entry in entries:
    if len(entry.name) == 61 and entry.name.endswith(".lock") and set(entry.name[:56]) <= hex_digits:
        try:
            ages.append(time.time() - entry.stat().st_mtime)
        except FileNotFoundError:
            pass
live = [age for age in ages if age <= 3 * 60 * 60]
print(len(live), int(max(live, default=0) // 60))
EOF
}

command -v bench >/dev/null || die "bench not found in PATH"
[[ -d sites/$SITE ]] || die "site $SITE not found in $BENCH_DIR"
[[ $(git -C "$APP_DIR" symbolic-ref --short -q HEAD) == "$BRANCH" ]] ||
	die "$APP_DIR is not on branch $BRANCH"
[[ -z $(git -C "$APP_DIR" status --porcelain) ]] ||
	die "$APP_DIR has local changes (git status); refusing to deploy"
[[ $(config_value developer_mode) == 0 ]] || die "developer_mode is on"
[[ $(config_value maintenance_mode) == 0 ]] || die "maintenance_mode is on"
held=$(document_locks)
read -r locks oldest <<<"$held"
((locks == 0)) || die "$locks document locks in sites/$SITE/locks, oldest $oldest min old"
(($(free_gb "$BACKUP_DIR") >= MIN_FREE_GB_DATA)) || die "less than ${MIN_FREE_GB_DATA} GB free in $BACKUP_DIR"
(($(free_gb "$BENCH_DIR") >= MIN_FREE_GB_ROOT)) || die "less than ${MIN_FREE_GB_ROOT} GB free in $BENCH_DIR"
log "preflight ok"

# --- validate target --------------------------------------------------------
git -C "$APP_DIR" fetch --quiet "$REMOTE" "$BRANCH"
git -C "$APP_DIR" cat-file -e "$TARGET^{commit}" 2>/dev/null || die "$TARGET is not a known commit"
git -C "$APP_DIR" merge-base --is-ancestor "$TARGET" "$REMOTE/$BRANCH" ||
	die "$TARGET is not on $REMOTE/$BRANCH"
PREV=$(git -C "$APP_DIR" rev-parse HEAD)
git -C "$APP_DIR" merge-base --is-ancestor "$PREV" "$REMOTE/$BRANCH" ||
	die "current HEAD $PREV is not on $REMOTE/$BRANCH (local commits?)"
if [[ $TARGET == "$PREV" ]]; then
	log "target is the current HEAD: redeploy"
elif git -C "$APP_DIR" merge-base --is-ancestor "$TARGET" "$PREV"; then
	log "SKIPPED: current HEAD $PREV already contains $TARGET (newer deploy finished first)"
	exit 0
elif ! git -C "$APP_DIR" merge-base --is-ancestor "$PREV" "$TARGET"; then
	die "$TARGET is not a fast-forward of the current HEAD $PREV"
fi
git -C "$APP_DIR" diff --quiet "$PREV" "$TARGET" -- pyproject.toml ||
	die "pyproject.toml differs between $PREV and $TARGET; deploy Python dependency changes by hand"
log "previous HEAD $PREV"

# --- backup (database only) -------------------------------------------------
bench_site backup --backup-path "$BACKUP_DIR"
if ((!DRY_RUN)); then
	BACKUP_FILE=$(python3 -c 'import glob, os, sys; files = glob.glob(sys.argv[1]); print(max(files, key=os.path.getmtime) if files else "")' "$BACKUP_DIR/*-${SITE//./_}-database.sql.gz")
fi
log "database backup: ${BACKUP_FILE:-<dry-run>}"

# --- helpers ----------------------------------------------------------------
restart() { run "${RESTART_CMD[@]}"; }

site_up() {
	((DRY_RUN)) && return 0
	local code i
	for i in $(seq 30); do
		code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "$HEALTH_URL" || true)
		[[ $code == 200 ]] && return 0
		log "health check attempt $i: HTTP $code"
		sleep 2
	done
	return 1
}

mailclient_http_up() {
	((DRY_RUN)) && return 0
	local app_code fav_code
	app_code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "$APP_URL" || true)
	fav_code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "$FAVICON_URL" || true)
	log "mailclient endpoints: /mailclient=$app_code favicon=$fav_code"
	[[ ($app_code == 200 || $app_code == 301 || $app_code == 302) && $fav_code == 200 ]]
}

list_length() {
	python3 -c '
import json, sys
names = json.load(sys.stdin)
if not isinstance(names, list):
    sys.exit(1)
print(len(names))' 2>/dev/null
}

assets_changed() {
	! git -C "$APP_DIR" diff --quiet "$PREV" "$TARGET" -- frontend "$APP/public"
}

frontend_deps_changed() {
	! git -C "$APP_DIR" diff --quiet "$PREV" "$TARGET" -- frontend/package.json
}

migrate() {
	local out waited=0
	bench_site clear-cache || return 1
	out=$(bench_site migrate 2>&1 | tee /dev/stderr) && return 0
	[[ $out == *DocumentLockedError* ]] || return 1
	log "migrate failed with DocumentLockedError; waiting up to 5 min for locks to release"
	until [[ $(document_locks) == "0 "* ]]; do
		((waited < 300)) || {
			log "document locks still live after 5 min"
			return 1
		}
		sleep 10
		waited=$((waited + 10))
	done
	bench_site clear-cache && bench_site migrate
}

controllers_load() {
	local python=$PWD/env/bin/python
	(cd sites && "$python" - "$SITE" "$APP" <<'EOF'
import json
import sys
from pathlib import Path

import frappe
from frappe.model.document import get_controller

site, app = sys.argv[1:3]
shipped = [
    json.loads(path.read_text())["name"]
    for path in sorted(Path("..", "apps", app, app).glob("*/doctype/*/*.json"))
    if path.stem == path.parent.name
]
frappe.init(site)
frappe.connect()
try:
    failed = []
    for doctype in shipped:
        try:
            get_controller(doctype)
        except Exception:
            failed.append(doctype)
finally:
    frappe.destroy()
print(
    f"controllers: {len(shipped) - len(failed)} of {len(shipped)} DocTypes load"
    + "".join(f"; {doctype} does not load" for doctype in failed)
)
sys.exit(1 if failed or not shipped else 0)
EOF
	)
}

# --- update code ------------------------------------------------------------
if ((!DRY_RUN)); then
	printf 'deploy %s from %s\n' "$TARGET" "$PREV" >"$STATE_FILE" || die "cannot write $STATE_FILE"
fi
CODE_CHANGED=1
run git -C "$APP_DIR" merge --ff-only "$TARGET"

# --- migrate, build, restart ------------------------------------------------
migrate
if assets_changed; then
	if frontend_deps_changed; then
		run npm --prefix "$APP_DIR/frontend" install --no-audit --no-fund --no-package-lock
	fi
	run mkdir -p "$APP_DIR/node_modules"
	run bench build --app "$APP"
else
	log "frontend/ and mailclient/public/ unchanged: skip build"
fi

SINCE=$( ((DRY_RUN)) || bench --site "$SITE" execute frappe.utils.now | tail -n1)
restart

# --- health check -----------------------------------------------------------
site_up || die "$HEALTH_URL does not return 200"
mailclient_http_up || die "$APP_URL or $FAVICON_URL failed health check"
controllers_load || die "a DocType of $APP failed to load its controller"
log "site is up; watching Error Log for ${SETTLE_SECONDS}s since ${SINCE:-<dry-run>}"
((DRY_RUN)) || sleep "$SETTLE_SECONDS"
if ((!DRY_RUN)); then
	errors=$(bench --site "$SITE" execute frappe.get_all --kwargs "$(
		printf '{"doctype": "Error Log", "pluck": "name", "filters": [["creation", ">=", "%s"], ["error", "like", "%%apps/%s/%%"]]}' "$SINCE" "$APP"
	)")
	if [[ -n $errors ]]; then
		count=$(list_length <<<"$errors") || die "unexpected Error Log query output"
		die "$count new Error Log entries from $APP since $SINCE"
	fi
fi

CODE_CHANGED=0
rm -f "$STATE_FILE" || {
	log "ERROR: $SITE runs $TARGET and passed health check, but $STATE_FILE could not be removed"
	exit 3
}
log "SUCCESS: $SITE runs $TARGET (previous $PREV, backup ${BACKUP_FILE:-<dry-run>})"
