#!/usr/bin/env bash
set -euo pipefail

# Runs the qnx-mcap + /dev/flightrec + AI Post-Mortem demo on Linux / WSL2, with the
# same processes and checks as the QNX 8.0 flow, over a UNIX-socket transport.
# It builds with the Makefile (not CMake) and uses the SIGSEGV planner; CI runs the
# CMake build, the ASan planner and the upstream tests.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

MCAP_DIR="${MCAP_DIR:-${REPO_ROOT}/third_party/mcap}"
BUILD_DIR="${BUILD_DIR:-${REPO_ROOT}/build-local}"
OUT_DIR="${OUT_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/flightrec_demo.XXXXXX")}"
# make runs with -C "${REPO_ROOT}" and the tests from the repo root, so relative
# paths given by the caller would point somewhere else there.
abspath() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "${PWD}" "$1" ;; esac; }
MCAP_DIR="$(abspath "${MCAP_DIR}")"
BUILD_DIR="$(abspath "${BUILD_DIR}")"
OUT_DIR="$(abspath "${OUT_DIR}")"
FLIGHTREC_COMPRESSION="${FLIGHTREC_COMPRESSION:-none}"
POSTTRIGGER_MS="${POSTTRIGGER_MS:-0}"
# A per-run socket, so two demos on one machine don't unlink each other's transport.
SOCK="${OUT_DIR}/flightrec.sock"

case "${OUT_DIR}" in
  ""|"/"|"${HOME}"|"${REPO_ROOT}") echo "Refusing to use OUT_DIR='${OUT_DIR}'" >&2; exit 1 ;;
esac

# The Makefile builds without codecs unless told where they are. Find them, or fail
# here instead of silently recording uncompressed files labelled "${FLIGHTREC_COMPRESSION}".
if [ "${FLIGHTREC_COMPRESSION}" != "none" ] && [ -z "${MCAP_COMP_FLAGS:-}" ]; then
  if pkg-config --exists liblz4 libzstd 2>/dev/null; then
    MCAP_COMP_FLAGS="$(pkg-config --cflags liblz4 libzstd)"
    MCAP_COMP_LIBS="$(pkg-config --libs liblz4 libzstd)"
  else
    echo "FLIGHTREC_COMPRESSION=${FLIGHTREC_COMPRESSION} needs LZ4/Zstd: install liblz4-dev libzstd-dev," >&2
    echo "or set MCAP_COMP_FLAGS / MCAP_COMP_LIBS for the Makefile." >&2
    exit 1
  fi
fi

DPID=""
cleanup() {
  if [ -n "${DPID}" ] && kill -0 "${DPID}" 2>/dev/null; then
    kill -INT "${DPID}" 2>/dev/null || true
  fi
}
trap cleanup EXIT

echo "=== 1/5 Fetching pinned upstream foxglove/mcap & Catch2 ==="
bash "${REPO_ROOT}/scripts/fetch_mcap.sh" "${MCAP_DIR}"

echo "=== 2/5 Building qnx-mcap tests + /dev/flightrec stack ==="
MAKE_EXTRA=()
[ -n "${MCAP_COMP_FLAGS:-}" ] && MAKE_EXTRA+=("MCAP_COMP_FLAGS=${MCAP_COMP_FLAGS}")
[ -n "${MCAP_COMP_LIBS:-}" ] && MAKE_EXTRA+=("MCAP_COMP_LIBS=${MCAP_COMP_LIBS}")
make -C "${REPO_ROOT}" MCAP_DIR="${MCAP_DIR}" BUILD_DIR="${BUILD_DIR}" "${MAKE_EXTRA[@]}" -j"$(nproc)" all

echo "=== 3/5 Running C++ MCAP port validation & throughput tests ==="
"${BUILD_DIR}/mcap_qnx_tests"

echo "=== 4/5 Running live multi-process AI runaway + crash demo (compression=${FLIGHTREC_COMPRESSION}, posttrigger=${POSTTRIGGER_MS}ms) ==="
mkdir -p "${OUT_DIR}"
rm -f "${OUT_DIR}"/*.mcap "${OUT_DIR}"/*.log

"${BUILD_DIR}/flightrec_daemon" --out-dir "${OUT_DIR}" --device "${SOCK}" \
  --compression "${FLIGHTREC_COMPRESSION}" --posttrigger-ms "${POSTTRIGGER_MS}" --live-port 0 \
  > "${OUT_DIR}/daemon.log" 2>&1 &
DPID=$!
for _ in $(seq 50); do [ -S "${SOCK}" ] && break; sleep 0.1; done
[ -S "${SOCK}" ] || { cat "${OUT_DIR}/daemon.log"; echo "flightrec_daemon did not create ${SOCK}" >&2; exit 1; }

"${BUILD_DIR}/veh_ctrl" --device "${SOCK}" --duration-ms 6600 > "${OUT_DIR}/veh_ctrl.log" 2>&1 &
VPID=$!
"${BUILD_DIR}/perception_sim" --device "${SOCK}" --duration-ms 6600 > "${OUT_DIR}/perception.log" 2>&1 &
PPID_SIM=$!
"${BUILD_DIR}/ai_planner" --device "${SOCK}" --fault-mode sequence --fault-after-ms 1500 --duration-ms 5000 \
  > "${OUT_DIR}/ai_planner.log" 2>&1 &
AIPID=$!

set +e
wait "${AIPID}"; AI_RC=$?
# `wait A B` only reports B, so a crashed safety controller would go unnoticed.
wait "${VPID}"; VEH_RC=$?
wait "${PPID_SIM}"; PERC_RC=$?
set -e
echo "[demo] ai_planner exit status ${AI_RC} (expected 139: killed by SIGSEGV)"
if [ "${AI_RC}" -le 128 ]; then
  echo "ai_planner was supposed to die from a signal, but exited normally" >&2; exit 1
fi
if [ "${VEH_RC}" -ne 0 ] || [ "${PERC_RC}" -ne 0 ]; then
  echo "veh_ctrl (${VEH_RC}) or perception_sim (${PERC_RC}) failed; the crash must not spread" >&2
  cat "${OUT_DIR}/veh_ctrl.log" "${OUT_DIR}/perception.log" >&2; exit 1
fi

"${BUILD_DIR}/flightrec_ctl" --device "${SOCK}" status

kill -INT "${DPID}"
wait "${DPID}"
DPID=""

echo "--- Daemon log ---"
cat "${OUT_DIR}/daemon.log"
grep -q "CRASH DETECTED" "${OUT_DIR}/daemon.log" || { echo "Daemon did not detect the crash" >&2; exit 1; }
if grep -q "recording is incomplete" "${OUT_DIR}/daemon.log"; then
  echo "The daemon could not write its recordings (see the ERROR line above)" >&2; exit 1
fi
echo "--- Generated MCAP files ---"
ls -lh "${OUT_DIR}"/*.mcap
CRASH_MCAP="$(ls "${OUT_DIR}"/incident_*_crash_ai_planner.mcap 2>/dev/null | head -n 1)"
[ -n "${CRASH_MCAP}" ] || { echo "No crash snapshot was sealed" >&2; exit 1; }

echo "--- Native qnx_mcap_info CRC verification ---"
LIVE_MCAP="$(ls -t "${OUT_DIR}"/flightrec_live_*.mcap | head -n 1)"
"${BUILD_DIR}/qnx_mcap_info" --verify-crc "${LIVE_MCAP}"
"${BUILD_DIR}/qnx_mcap_info" --verify-crc "${CRASH_MCAP}"

echo "=== 5/5 Running Python MCAP/WebSocket tests, daemon & qnx_mcap_info tests, AI Post-Mortem ==="
(cd "${REPO_ROOT}" && FLIGHTREC_TEST_DIR="${OUT_DIR}" python3 -m unittest -v host.tests.test_mcap_and_analyzer)
(cd "${REPO_ROOT}" && FLIGHTREC_BUILD_DIR="${BUILD_DIR}" python3 -m unittest -v \
  flightrec/tests/test_posix_daemon.py flightrec/tests/test_qnx_mcap_info.py)

python3 "${REPO_ROOT}/host/ai_postmortem.py" "${LIVE_MCAP}" --no-llm --strict \
  --json-out "${OUT_DIR}/report.json" \
  --md-out "${OUT_DIR}/report.md" > /dev/null

echo ""
echo "[demo] SUCCESS! Verdict: $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["verdict"])' "${OUT_DIR}/report.json")"
echo "  - ${OUT_DIR}/report.json"
echo "  - ${OUT_DIR}/report.md"
echo "  - Open the dashboard: python3 host/foxglove_bridge.py --replay ${LIVE_MCAP} --report-json ${OUT_DIR}/report.json"
