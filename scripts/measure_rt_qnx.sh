#!/usr/bin/env bash
set -euo pipefail

# Runs scripts/measure_rt.sh on a QNX 8.0 target (QEMU VM or board) and copies the
# summary back, so the QNX numbers sit next to the Linux ones in docs/RT_MEASUREMENT.md.
# Same connection settings as deploy_and_demo_qnx.sh.
#
#   ./scripts/build_qnx.sh x86_64
#   ./scripts/measure_rt_qnx.sh             # QNX_HOST_IP / QNX_SSH_PORT / QNX_USER as there

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
QNX_USER="${QNX_USER:-root}"
QNX_HOST_IP="${QNX_HOST_IP:-127.0.0.1}"
QNX_SSH_PORT="${QNX_SSH_PORT:-2222}"
BUILD_DIR="${BUILD_DIR:-${REPO_ROOT}/build-qnx-x86_64}"
LOCAL_OUT="${LOCAL_OUT:-${REPO_ROOT}/recordings/qnx8-rt}"
RUN_SECONDS="${RUN_SECONDS:-10}"

COMMON_SSH_OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR
                 -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
SSH_OPTS=(-p "${QNX_SSH_PORT}" "${COMMON_SSH_OPTS[@]}")
SCP_OPTS=(-P "${QNX_SSH_PORT}" "${COMMON_SSH_OPTS[@]}")

for b in flightrec_daemon flightrec_ctl veh_ctrl ai_planner cpu_load qnx_mcap_info; do
  if [ ! -f "${BUILD_DIR}/${b}" ]; then
    echo "ERROR: ${BUILD_DIR}/${b} not found. Run ./scripts/build_qnx.sh x86_64 first."
    exit 1
  fi
done
mkdir -p "${LOCAL_OUT}"

ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" "mkdir -p /tmp/qnx_mcap"
scp "${SCP_OPTS[@]}" \
  "${BUILD_DIR}/flightrec_daemon" "${BUILD_DIR}/flightrec_ctl" "${BUILD_DIR}/veh_ctrl" \
  "${BUILD_DIR}/ai_planner" "${BUILD_DIR}/cpu_load" "${BUILD_DIR}/qnx_mcap_info" "${SCRIPT_DIR}/measure_rt.sh" \
  "${SCRIPT_DIR}/check_reconnect.sh" "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_mcap/"
# The recorder-restart check comes first: it is quick and fails loudly.
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" \
  "uname -a; sh /tmp/qnx_mcap/check_reconnect.sh --bin /tmp/qnx_mcap --out /tmp/qnx_rc"
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" \
  "sh /tmp/qnx_mcap/measure_rt.sh --bin /tmp/qnx_mcap --out /tmp/qnx_rt --seconds ${RUN_SECONDS}"
for s in baseline flood load flood+load; do
  mkdir -p "${LOCAL_OUT}/${s}"
  scp "${SCP_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_rt/${s}/*.log" "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_rt/${s}/status.txt" \
    "${LOCAL_OUT}/${s}/" || true
done
scp "${SCP_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_rt/summary.md" "${LOCAL_OUT}/summary.md"
# The QEMU image's /tmp is a 64 MB partition; ~10 MB of recordings left here made the next
# verify_qnx_phase4.sh run out of space. Everything needed is copied back by now.
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" "rm -rf /tmp/qnx_rt /tmp/qnx_rc"
echo
echo "QNX summary saved to ${LOCAL_OUT}/summary.md; paste its table into docs/RT_MEASUREMENT.md."
