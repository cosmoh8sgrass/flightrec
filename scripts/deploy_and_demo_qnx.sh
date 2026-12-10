#!/usr/bin/env bash
set -euo pipefail

# Deploys built QNX 8.0 x86_64 binaries into a running QNX 8.0 QEMU VM,
# executes the mcap_qnx_tests suite + /dev/flightrec multi-process crash demo,
# retrieves the QNX-generated .mcap recordings, and runs AI Post-Mortem locally.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Running resmgr_attach("/dev/flightrec") requires root (or `on -T flightrec_t`
# after pushing flightrec.secpol with secpolpush). Default to root on QSTI/QEMU.
QNX_USER="${QNX_USER:-root}"
QNX_HOST_IP="${QNX_HOST_IP:-127.0.0.1}"
QNX_SSH_PORT="${QNX_SSH_PORT:-2222}"
FLIGHTREC_COMPRESSION="${FLIGHTREC_COMPRESSION:-none}"
FLIGHTREC_POSTTRIGGER_MS="${FLIGHTREC_POSTTRIGGER_MS:-1800}"
BUILD_DIR="${BUILD_DIR:-${REPO_ROOT}/build-qnx-x86_64}"
LOCAL_OUT="${LOCAL_OUT:-${REPO_ROOT}/recordings/qnx8-run}"

SSH_OPTS=(-p "${QNX_SSH_PORT}" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)
SCP_OPTS=(-P "${QNX_SSH_PORT}" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)

if [ ! -f "${BUILD_DIR}/flightrec_daemon" ]; then
  echo "ERROR: QNX binaries not found in ${BUILD_DIR}. Run ./scripts/build_qnx.sh x86_64 first."
  exit 1
fi

mkdir -p "${LOCAL_OUT}"

echo "=== 1/4 Deploying QNX 8.0 binaries to ${QNX_USER}@${QNX_HOST_IP}:${QNX_SSH_PORT} ==="
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" "mkdir -p /tmp/qnx_mcap /tmp/qnx_recordings"
scp "${SCP_OPTS[@]}" \
  "${BUILD_DIR}/mcap_qnx_tests" \
  "${BUILD_DIR}/qnx_mcap_info" \
  "${BUILD_DIR}/flightrec_daemon" \
  "${BUILD_DIR}/flightrec_ctl" \
  "${BUILD_DIR}/veh_ctrl" \
  "${BUILD_DIR}/perception_sim" \
  "${BUILD_DIR}/ai_planner" \
  "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_mcap/"

echo "=== 2/4 Running mcap_qnx_tests natively on QNX OS 8.0 ==="
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" "uname -a && /tmp/qnx_mcap/mcap_qnx_tests"

echo "=== 3/4 Running /dev/flightrec crash-isolation demo on QNX OS 8.0 (compression=${FLIGHTREC_COMPRESSION}) ==="
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" "
set -e
rm -f /tmp/qnx_recordings/*.mcap
/tmp/qnx_mcap/flightrec_daemon --out-dir /tmp/qnx_recordings --device /dev/flightrec --compression ${FLIGHTREC_COMPRESSION} --posttrigger-ms ${FLIGHTREC_POSTTRIGGER_MS} --live-port 9876 > /tmp/qnx_recordings/daemon.log 2>&1 &
DPID=\$!
sleep 1
ls -la /dev/flightrec
/tmp/qnx_mcap/veh_ctrl --duration-ms 6800 > /tmp/qnx_recordings/veh.log 2>&1 &
VPID=\$!
/tmp/qnx_mcap/perception_sim --duration-ms 6800 > /tmp/qnx_recordings/perc.log 2>&1 &
PPID_S=\$!
/tmp/qnx_mcap/ai_planner --fault-mode sequence --fault-after-ms 1500 --duration-ms 5500 > /tmp/qnx_recordings/ai.log 2>&1 &
AIPID=\$!
wait \$AIPID || echo \"[QNX] ai_planner crashed as expected (status=\$?)\"
wait \$VPID \$PPID_S
echo '=== cat /dev/flightrec ==='
cat /dev/flightrec
echo '=== flightrec_ctl status ==='
/tmp/qnx_mcap/flightrec_ctl status
kill -INT \$DPID
wait \$DPID || true
cat /tmp/qnx_recordings/daemon.log
ls -lh /tmp/qnx_recordings/*.mcap
LIVE_QNX_MCAP=\$(ls -t /tmp/qnx_recordings/flightrec_live_*.mcap | head -n 1)
/tmp/qnx_mcap/qnx_mcap_info --verify-crc \"\$LIVE_QNX_MCAP\"
"

echo "=== 4/4 Pulling QNX-generated .mcap files & running AI Post-Mortem ==="
scp "${SCP_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_recordings/*.mcap" "${LOCAL_OUT}/"
LIVE_MCAP="$(ls -t "${LOCAL_OUT}"/flightrec_live_*.mcap | head -n 1)"
python3 "${REPO_ROOT}/host/ai_postmortem.py" "${LIVE_MCAP}" \
  --json-out "${LOCAL_OUT}/report.json" \
  --md-out "${LOCAL_OUT}/report.md"

echo "[deploy_and_demo_qnx] DONE! Open ${LIVE_MCAP} in Foxglove Studio or view ${LOCAL_OUT}/report.md"
