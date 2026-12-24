#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CACHE_DIR="${ROOT_DIR}/.cache"
JAR_PATH="${CACHE_DIR}/tla2tools.jar"
EXPECTED_SHA256="9b36e67cd0e1200c7c9cb7cb33ee3b23ace9df55d15e90a9a939f04a5a771ea1"
TLA_VERSION="v1.8.0"
TLA_URL="https://github.com/tlaplus/tlaplus/releases/download/${TLA_VERSION}/tla2tools.jar"

mkdir -p "${CACHE_DIR}"

if [ -f "${JAR_PATH}" ]; then
  ACTUAL_SHA256="$(shasum -a 256 "${JAR_PATH}" | awk '{print $1}')"
  if [ "${ACTUAL_SHA256}" = "${EXPECTED_SHA256}" ]; then
    echo "${JAR_PATH}"
    exit 0
  fi
fi

download="$(mktemp "${JAR_PATH}.XXXXXX")"
trap 'rm -f "$download"' EXIT
curl -fsSL --retry 2 -o "$download" "${TLA_URL}"
ACTUAL_SHA256="$(shasum -a 256 "$download" | awk '{print $1}')"
if [ "${ACTUAL_SHA256}" != "${EXPECTED_SHA256}" ]; then
  echo "Error: tla2tools.jar SHA256 mismatch (${ACTUAL_SHA256} != ${EXPECTED_SHA256})." >&2
  exit 1
fi
mv "$download" "$JAR_PATH"
echo "${JAR_PATH}"
