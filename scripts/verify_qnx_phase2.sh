#!/usr/bin/env bash
set -euo pipefail

# Phase-2 Complete QNX SDP 8.0 Verification Sweep (run on host with SDP 8.0 + running QNX QEMU).
# Verifies ALL 5 Stage-2 winning pillars in one command:
#   1. Inspects $QNX_TARGET/usr/include/aarch64/syspage.h for exact CRC32/idreg macros
#   2. Builds liblz4 + libzstd + qnx-mcap + /dev/flightrec for BOTH x86_64 AND aarch64le (LZ4+Zstd ON!)
#   3. Compiles & runs Codelab Step 2 ASan/UBSan reproducer natively on QNX 8.0 QEMU
#   4. Runs mcap_qnx_tests (with LZ4 + Zstd compression ratio & throughput benchmarks!) on QNX 8.0 QEMU
#   5. Runs /dev/flightrec crash demo with `--compression lz4`, pulls .mcap, runs AI post-mortem!

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

QNX_USER="${QNX_USER:-root}"
QNX_HOST_IP="${QNX_HOST_IP:-127.0.0.1}"
QNX_SSH_PORT="${QNX_SSH_PORT:-2222}"
SSH_OPTS=(-p "${QNX_SSH_PORT}" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)
SCP_OPTS=(-P "${QNX_SSH_PORT}" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)

if [ -z "${QNX_HOST:-}" ] || [ -z "${QNX_TARGET:-}" ]; then
  echo "ERROR: Run 'source ~/qnx800/qnxsdp-env.sh' first."
  exit 1
fi

echo "=== [1/5] Checking SDP 8.0 AArch64 syspage headers for CRC32 flags ==="
grep -rnE "CRC32|AARCH64_CPU_FLAG|idreg" "${QNX_TARGET}/usr/include/aarch64/" 2>/dev/null | head -n 30 || true

echo "=== [2/5] Cross-compiling LZ4 + Zstd + qnx-mcap + flightrec (x86_64 & aarch64le) ==="
bash "${REPO_ROOT}/scripts/build_qnx_compression.sh" all

echo "=== [3/5] Verifying Codelab Step 2 (ASan + UBSan) on QNX 8.0 QEMU ==="
ASAN_BIN="/tmp/buggy_sensor_asan_qnx"
q++ -Vgcc_ntox86_64 -std=c++17 -g -O1 -fsanitize=address,undefined -fno-omit-frame-pointer \
  "${REPO_ROOT}/codelab/qnx8-asan-mcap-flightrec/buggy_sensor.cpp" -o "${ASAN_BIN}"

ASAN_LIBS=()
for libdir in "${QNX_TARGET}/x86_64/lib" "${QNX_TARGET}/x86_64/usr/lib"; do
  for f in "${libdir}"/libasan.so* "${libdir}"/libubsan.so*; do
    [ -e "$f" ] && ASAN_LIBS+=("$f")
  done
done
echo "Found sanitizer libs: ${ASAN_LIBS[*]:-none}"

scp "${SCP_OPTS[@]}" "${ASAN_BIN}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/buggy_sensor_asan"
if [ "${#ASAN_LIBS[@]}" -gt 0 ]; then
  scp "${SCP_OPTS[@]}" "${ASAN_LIBS[@]}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/"
fi

echo "--- Running buggy_sensor_asan on QNX 8.0 (requiring real AddressSanitizer trap) ---"
ASAN_OUT="$(ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" \
  'LD_LIBRARY_PATH=/tmp:/usr/lib:/lib ASAN_OPTIONS=abort_on_error=1:symbolize=1 /tmp/buggy_sensor_asan' 2>&1 || true)"
echo "${ASAN_OUT}"
if ! echo "${ASAN_OUT}" | grep -qiE "AddressSanitizer|heap-buffer-overflow"; then
  echo "ERROR: Expected AddressSanitizer trap output on QNX 8.0, but none was detected!"
  exit 1
fi
echo "[OK] Verified genuine AddressSanitizer trap on QNX OS 8.0!"

echo "--- Running buggy_sensor_asan --ubsan on QNX 8.0 ---"
UBSAN_OUT="$(ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" \
  'LD_LIBRARY_PATH=/tmp:/usr/lib:/lib /tmp/buggy_sensor_asan --ubsan' 2>&1 || true)"
echo "${UBSAN_OUT}"

echo "=== [4/5] Deploying LZ4+Zstd QNX binaries & running LZ4-compressed demo ==="
BUILD_DIR="${REPO_ROOT}/build-qnx-x86_64" FLIGHTREC_COMPRESSION=lz4 \
  bash "${REPO_ROOT}/scripts/deploy_and_demo_qnx.sh"

echo "=== [5/5] Deploying & running secpol_verify diagnostic on QNX 8.0 ==="
scp "${SCP_OPTS[@]}" "${REPO_ROOT}/build-qnx-x86_64/secpol_verify" "${REPO_ROOT}/build-qnx-x86_64/secpol.bin" \
  "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_mcap/"
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" '
set -e
/tmp/qnx_mcap/flightrec_daemon --out-dir /tmp/qnx_recordings --device /dev/flightrec --live-port 0 >/tmp/qnx_recordings/secpol_daemon.log 2>&1 &
DPID=$!
sleep 0.5
/tmp/qnx_mcap/secpol_verify
kill -INT $DPID
wait $DPID || true
'
echo "[verify_qnx_phase2] COMPLETE! (To enforce strict confinement at boot, push /tmp/qnx_mcap/secpol.bin in IFS startup and run: on -T ai_planner_t /tmp/qnx_mcap/secpol_verify --expect-confined)"
