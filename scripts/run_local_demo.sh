#!/usr/bin/env bash
set -euo pipefail

# Runs the complete end-to-end qnx-mcap + /dev/flightrec + AI Post-Mortem verification
# locally on Linux / WSL2 (mirrors the exact QNX 8.0 target workflow).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

MCAP_DIR="${MCAP_DIR:-${HOME}/qnx-work/third_party/mcap}"
BUILD_DIR="${BUILD_DIR:-/tmp/qnx-mcap-build}"
OUT_DIR="${OUT_DIR:-/tmp/flightrec_demo}"
FLIGHTREC_COMPRESSION="${FLIGHTREC_COMPRESSION:-none}"
POSTTRIGGER_MS="${POSTTRIGGER_MS:-0}"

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
rm -rf "${OUT_DIR}"
mkdir -p "${OUT_DIR}"

"${BUILD_DIR}/flightrec_daemon" --out-dir "${OUT_DIR}" --compression "${FLIGHTREC_COMPRESSION}" --posttrigger-ms "${POSTTRIGGER_MS}" --live-port 0 > "${OUT_DIR}/daemon.log" 2>&1 &
DPID=$!
sleep 0.4

"${BUILD_DIR}/veh_ctrl" --duration-ms 6600 > "${OUT_DIR}/veh_ctrl.log" 2>&1 &
VPID=$!
"${BUILD_DIR}/perception_sim" --duration-ms 6600 > "${OUT_DIR}/perception.log" 2>&1 &
PPID_SIM=$!
"${BUILD_DIR}/ai_planner" --fault-mode sequence --fault-after-ms 1500 --duration-ms 5000 > "${OUT_DIR}/ai_planner.log" 2>&1 &
AIPID=$!

set +e
wait "${AIPID}"
AI_RC=$?
set -e
echo "[demo] ai_planner terminated abruptly with exit code ${AI_RC} (expected 139)"

wait "${VPID}" "${PPID_SIM}"
"${BUILD_DIR}/flightrec_ctl" status

kill -INT "${DPID}"
wait "${DPID}" || true

echo "--- Daemon log ---"
cat "${OUT_DIR}/daemon.log"
echo "--- Generated MCAP files ---"
ls -lh "${OUT_DIR}"/*.mcap

echo "--- Native qnx_mcap_info CRC verification ---"
LIVE_MCAP="$(ls -t "${OUT_DIR}"/flightrec_live_*.mcap | head -n 1)"
"${BUILD_DIR}/qnx_mcap_info" --verify-crc "${LIVE_MCAP}"

echo "=== 5/5 Running Python MCAP/WebSocket tests & AI Post-Mortem ==="
FLIGHTREC_TEST_DIR="${OUT_DIR}" python3 -m unittest -v "${REPO_ROOT}/host/tests/test_mcap_and_analyzer.py"

python3 "${REPO_ROOT}/host/ai_postmortem.py" "${LIVE_MCAP}" --no-llm \
  --json-out "${OUT_DIR}/report.json" \
  --md-out "${OUT_DIR}/report.md"

echo ""
echo "[demo] SUCCESS! Reports written to:"
echo "  - ${OUT_DIR}/report.json"
echo "  - ${OUT_DIR}/report.md"
echo "  - Open live dashboard: python3 host/foxglove_bridge.py --replay ${LIVE_MCAP} --report-json ${OUT_DIR}/report.json"
