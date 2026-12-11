#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CACHE_DIR="${ROOT_DIR}/.cache"
JAR_PATH="${CACHE_DIR}/tla2tools.jar"
EXPECTED_SHA256="f2f243b0a8207e164e7291ef14d0c1fae7be9c7ff00f3b613a72fc407ac4e22a"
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

curl -fsSL -o "${JAR_PATH}" "${TLA_URL}"
ACTUAL_SHA256="$(shasum -a 256 "${JAR_PATH}" | awk '{print $1}')"
if [ "${ACTUAL_SHA256}" != "${EXPECTED_SHA256}" ]; then
  echo "Error: tla2tools.jar SHA256 mismatch (${ACTUAL_SHA256} != ${EXPECTED_SHA256})." >&2
  exit 1
fi
echo "${JAR_PATH}"
