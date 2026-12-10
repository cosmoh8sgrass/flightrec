#!/usr/bin/env bash
set -euo pipefail

# Fetches pinned upstream foxglove/mcap and applies the QNX OS 8.0 patch.
# Upstream: https://github.com/foxglove/mcap

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
UPSTREAM_URL="https://github.com/foxglove/mcap.git"
UPSTREAM_COMMIT="9207fbdd4630e3c0681c52ab8a223187a9084ce5"
DEST_DIR="${1:-${REPO_ROOT}/third_party/mcap}"
PATCH_FILE="${REPO_ROOT}/ports/mcap/patches/0001-qnx8-aarch64-crc32.patch"

mkdir -p "$(dirname "${DEST_DIR}")"

if [ ! -d "${DEST_DIR}/.git" ]; then
  echo "[fetch_mcap] Cloning ${UPSTREAM_URL} into ${DEST_DIR}..."
  git clone --no-checkout --filter=blob:none "${UPSTREAM_URL}" "${DEST_DIR}"
  git -C "${DEST_DIR}" checkout "${UPSTREAM_COMMIT}"
else
  echo "[fetch_mcap] Resetting existing checkout at ${DEST_DIR} to ${UPSTREAM_COMMIT}..."
  git -C "${DEST_DIR}" checkout -- .
  git -C "${DEST_DIR}" checkout "${UPSTREAM_COMMIT}"
fi

echo "[fetch_mcap] Applying QNX 8.0 patch: ${PATCH_FILE}"
git -C "${DEST_DIR}" apply --check "${PATCH_FILE}"
git -C "${DEST_DIR}" apply "${PATCH_FILE}"

echo "[fetch_mcap] Ready! Patched foxglove/mcap headers at ${DEST_DIR}/cpp/mcap/include/mcap"
