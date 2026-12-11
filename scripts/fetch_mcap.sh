#!/usr/bin/env bash
set -euo pipefail

# Fetches pinned upstream foxglove/mcap (plus optional single-header Catch2 v2.13.10
# for building upstream's own cpp/test/unit_tests.cpp suite).
# Upstream: https://github.com/foxglove/mcap

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
UPSTREAM_URL="https://github.com/foxglove/mcap.git"
UPSTREAM_COMMIT="9207fbdd4630e3c0681c52ab8a223187a9084ce5"
DEST_DIR="${1:-${REPO_ROOT}/third_party/mcap}"
FETCH_CATCH2="${FETCH_CATCH2:-1}"
CATCH2_URL="https://github.com/catchorg/Catch2/releases/download/v2.13.10/catch.hpp"
CATCH2_SHA256="3725c0f0a75f376a5005dde31ead0feb8f7da7507644c201b814443de8355170"
CATCH2_DEST="$(dirname "${DEST_DIR}")/catch2/include/catch2/catch.hpp"

mkdir -p "$(dirname "${DEST_DIR}")"

if [ ! -d "${DEST_DIR}/.git" ]; then
  echo "[fetch_mcap] Cloning ${UPSTREAM_URL} into ${DEST_DIR}..."
  git clone --no-checkout --filter=blob:none "${UPSTREAM_URL}" "${DEST_DIR}"
  git -C "${DEST_DIR}" checkout "${UPSTREAM_COMMIT}"
else
  # MCAP_DIR may point at someone's own mcap checkout: never throw away their edits.
  if [ -n "$(git -C "${DEST_DIR}" status --porcelain --untracked-files=no)" ]; then
    echo "[fetch_mcap] ERROR: ${DEST_DIR} has local changes. Commit or stash them, or delete the" >&2
    echo "             directory, then re-run. The port builds the pinned upstream sources unpatched." >&2
    exit 1
  fi
  # When the pin moves forward, an older clone does not have the new commit yet.
  if ! git -C "${DEST_DIR}" cat-file -e "${UPSTREAM_COMMIT}^{commit}" 2>/dev/null; then
    echo "[fetch_mcap] Fetching ${UPSTREAM_COMMIT} into the existing checkout..."
    git -C "${DEST_DIR}" fetch --filter=blob:none origin "${UPSTREAM_COMMIT}"
  fi
  echo "[fetch_mcap] Checking out ${UPSTREAM_COMMIT} in ${DEST_DIR}..."
  git -C "${DEST_DIR}" checkout -q "${UPSTREAM_COMMIT}"
fi

if [ "${FETCH_CATCH2}" = "1" ] && [ ! -f "${CATCH2_DEST}" ]; then
  if command -v curl >/dev/null 2>&1; then
    echo "[fetch_mcap] Fetching optional Catch2 v2.13.10 single-header for upstream unit_tests.cpp..."
    mkdir -p "$(dirname "${CATCH2_DEST}")"
    TMP_CATCH="${CATCH2_DEST}.tmp.$$"
    if curl -fsSL "${CATCH2_URL}" -o "${TMP_CATCH}"; then
      # The header is compiled into a test binary, so it is installed only once verified.
      if command -v sha256sum >/dev/null 2>&1; then
        GOT_SHA="$(sha256sum "${TMP_CATCH}" | awk '{print $1}')"
      elif command -v shasum >/dev/null 2>&1; then
        GOT_SHA="$(shasum -a 256 "${TMP_CATCH}" | awk '{print $1}')"
      else
        GOT_SHA="(no sha256sum or shasum to check it)"
      fi
      if [ "${GOT_SHA}" != "${CATCH2_SHA256}" ]; then
        echo "[fetch_mcap] WARN: Catch2 SHA-256 not verified: ${GOT_SHA}; skipping optional upstream unit tests."
        rm -f "${TMP_CATCH}"
      else
        mv "${TMP_CATCH}" "${CATCH2_DEST}"
      fi
    else
      echo "[fetch_mcap] WARN: Could not download optional Catch2 header; upstream unit_tests target will be skipped."
      rm -f "${TMP_CATCH}"
    fi
  else
    echo "[fetch_mcap] WARN: curl not found; skipping optional Catch2 download for upstream unit_tests."
  fi
fi

echo "[fetch_mcap] Ready! Pinned upstream foxglove/mcap@${UPSTREAM_COMMIT:0:8} at ${DEST_DIR}/cpp/mcap/include/mcap (zero source patches required for QNX SDP 8.0)."
