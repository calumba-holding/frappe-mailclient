#!/usr/bin/env bash
# SSH forced command for the GitHub deploy key of frappe-mailclient.
# Install outside the repo (root-owned):
#   install -o root -g root -m 0755 scripts/deploy-wrapper.sh /usr/local/sbin/frappe-mailclient-deploy
# authorized_keys of the frappe user:
#   restrict,command="/usr/local/sbin/frappe-mailclient-deploy" ssh-ed25519 AAAA... github-deploy-frappe-mailclient
#
# Accepts only a 40-hex commit SHA on origin/main, copies scripts/deploy.sh from that commit
# to a temp file, and runs the copy.
set -euo pipefail
trap '' HUP PIPE
exec </dev/null

APP_DIR=/home/frappe/frappe-bench-v16/apps/mailclient
REF=origin/main

sha=${SSH_ORIGINAL_COMMAND-${1-}}
if [[ ${#sha} -ne 40 || $sha == *[!0123456789abcdef]* ]]; then
	echo "usage: <40-hex commit sha>" >&2
	exit 2
fi
[[ $(id -un) == frappe ]] || {
	echo "must run as frappe" >&2
	exit 2
}

git -C "$APP_DIR" fetch --quiet origin main
git -C "$APP_DIR" merge-base --is-ancestor "$sha" "$REF" 2>/dev/null || {
	echo "$sha is not on $REF" >&2
	exit 1
}

script=$(mktemp)
trap 'rm -f "$script"' EXIT
git -C "$APP_DIR" show "$sha:scripts/deploy.sh" >"$script"
rc=0
bash "$script" "$sha" || rc=$?
exit "$rc"
