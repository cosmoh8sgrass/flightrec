#!/usr/bin/env bash
set -euo pipefail

# Phase-2 QNX SDP 8.0 Verification Sweep (run on host with SDP 8.0 + running QNX QEMU).
# Verifies all 5 QNX target pillars in one command:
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
# The QEMU guest gets a fresh host key on every boot, so host-key checks are off.
# Timeouts make a dead or hung VM fail in seconds instead of hanging the run.
COMMON_SSH_OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR
                 -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
SSH_OPTS=(-p "${QNX_SSH_PORT}" "${COMMON_SSH_OPTS[@]}")
SCP_OPTS=(-P "${QNX_SSH_PORT}" "${COMMON_SSH_OPTS[@]}")

if [ -z "${QNX_HOST:-}" ] || [ -z "${QNX_TARGET:-}" ]; then
  echo "ERROR: Run 'source ~/qnx800/qnxsdp-env.sh' first."
  exit 1
fi

echo "=== [1/5] Checking SDP 8.0 AArch64 syspage headers for CRC32 flags ==="
grep -rnE "CRC32|AARCH64_CPU_FLAG|idreg" "${QNX_TARGET}/usr/include/aarch64/" 2>/dev/null | head -n 30 || true

echo "=== [2/5] Cross-compiling LZ4 + Zstd + qnx-mcap + flightrec (x86_64 & aarch64le) ==="
bash "${REPO_ROOT}/scripts/build_qnx_compression.sh" all

echo "=== [3/5] Verifying Codelab Step 2 (ASan + UBSan) on QNX 8.0 QEMU ==="
BUGGY_SRC="${REPO_ROOT}/codelab/qnx8-asan-mcap-flightrec/buggy_sensor.cpp"

# The ASan/UBSan runtimes (libasan.so.8, libubsan.so.1) ship in the SDP package
# com.qnx.qnx800.target.tools.cpp (12.2.0.01008 or later). Notes from the verified run:
#   - qcc/q++ do not add the runtimes for -fsanitize; link them explicitly (-lasan -lubsan).
#   - The QNX ASan runtime refuses to start with ASLR on: launch the binary with `on -ad`.
# Without the runtime, fall back to the two checks that need none: UBSan in trap mode and
# QNX's own librcheck heap checker.
ASAN_RT=("${QNX_TARGET}/x86_64/lib/libasan.so.8" "${QNX_TARGET}/x86_64/lib/libubsan.so.1")
ASAN_BIN="/tmp/buggy_sensor_asan_qnx"
ASAN_OK=0
if [ -e "${ASAN_RT[0]}" ] && [ -e "${ASAN_RT[1]}" ]; then
  echo "Found sanitizer runtime: ${ASAN_RT[*]}"
  if q++ -Vgcc_ntox86_64 -std=c++17 -g -O1 -fsanitize=address,undefined -fno-omit-frame-pointer \
       "${BUGGY_SRC}" -o "${ASAN_BIN}" -lasan -lubsan; then
    ASAN_OK=1
  else
    echo "WARN: ASan link failed; falling back to UBSan trap mode + librcheck."
  fi
else
  echo "No libasan.so.8/libubsan.so.1 in \$QNX_TARGET/x86_64/lib (install com.qnx.qnx800.target.tools.cpp)."
fi

if [ "${ASAN_OK}" -eq 1 ]; then
  scp "${SCP_OPTS[@]}" "${ASAN_BIN}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/buggy_sensor_asan"
  scp "${SCP_OPTS[@]}" "${ASAN_RT[@]}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/"

  echo "--- Running buggy_sensor_asan on QNX 8.0 (ASLR off via 'on -ad') ---"
  ASAN_OUT="$(ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" '
cd /tmp; export LD_LIBRARY_PATH=/tmp:/usr/lib:/lib
on -ad ./buggy_sensor_asan; echo "asan_status=$?"
on -ad ./buggy_sensor_asan SHORT; echo "asan_control_status=$?"
on -ad ./buggy_sensor_asan --ubsan; echo "ubsan_status=$?"
' 2>&1 || true)"
  echo "${ASAN_OUT}"
  if grep -q "ERROR: AddressSanitizer: heap-buffer-overflow" <<<"${ASAN_OUT}" \
     && grep -q "asan_control_status=0" <<<"${ASAN_OUT}" \
     && grep -q "runtime error: signed integer overflow" <<<"${ASAN_OUT}"; then
    echo "[OK] AddressSanitizer (heap-buffer-overflow) and UBSan (signed overflow) verified on QNX OS 8.0"
  else
    echo "ERROR: expected an ASan heap-buffer-overflow report, a clean control run and a UBSan report"
    exit 1
  fi
else
  echo "No libasan/libubsan in \$QNX_TARGET: verifying UBSan trap mode and librcheck instead."
  q++ -Vgcc_ntox86_64 -std=c++17 -g -O1 -fsanitize=undefined -fsanitize-undefined-trap-on-error \
    "${BUGGY_SRC}" -o /tmp/buggy_sensor_ubsan_qnx
  q++ -Vgcc_ntox86_64 -std=c++17 -g -O0 "${BUGGY_SRC}" -o /tmp/buggy_sensor_qnx
  scp "${SCP_OPTS[@]}" /tmp/buggy_sensor_ubsan_qnx "${QNX_USER}@${QNX_HOST_IP}:/tmp/buggy_sensor_ubsan"
  scp "${SCP_OPTS[@]}" /tmp/buggy_sensor_qnx "${QNX_USER}@${QNX_HOST_IP}:/tmp/buggy_sensor"
  scp "${SCP_OPTS[@]}" "${QNX_TARGET}/x86_64/usr/lib/librcheck.so.1" "${QNX_USER}@${QNX_HOST_IP}:/tmp/"
  MEM_OUT="$(ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" '
cd /tmp; ln -sf librcheck.so.1 librcheck.so; export LD_LIBRARY_PATH=/tmp
./buggy_sensor_ubsan --ubsan; echo "ubsan_trap_status=$?"
LD_PRELOAD=librcheck.so MALLOC_FILLAREA=1 MALLOC_CKACCESS=1 MALLOC_ACTION=1 ./buggy_sensor SHORT; echo "rcheck_control_status=$?"
LD_PRELOAD=librcheck.so MALLOC_FILLAREA=1 MALLOC_CKACCESS=1 MALLOC_ACTION=1 ./buggy_sensor; echo "rcheck_overflow_status=$?"
' 2>&1 || true)"
  echo "${MEM_OUT}"
  if grep -q "ubsan_trap_status=132" <<<"${MEM_OUT}" \
     && grep -q "rcheck_control_status=0" <<<"${MEM_OUT}" \
     && grep -q "rcheck_overflow_status=134" <<<"${MEM_OUT}"; then
    echo "[OK] UBSan trap (SIGILL on signed overflow) and librcheck (abort on heap overflow) verified on QNX OS 8.0"
  else
    echo "ERROR: expected ubsan_trap_status=132, rcheck_control_status=0, rcheck_overflow_status=134"
    exit 1
  fi
fi

echo "=== [4/5] Deploying LZ4+Zstd QNX binaries & running LZ4-compressed demo ==="
BUILD_DIR="${REPO_ROOT}/build-qnx-x86_64" FLIGHTREC_COMPRESSION=lz4 \
  bash "${REPO_ROOT}/scripts/deploy_and_demo_qnx.sh"

echo "=== [5/5] Deploying & running secpol_verify diagnostic on QNX 8.0 ==="
# build_qnx.sh only makes secpol.bin when secpolcompile is on PATH.
SECPOL_FILES=("${REPO_ROOT}/build-qnx-x86_64/secpol_verify")
if [ -f "${REPO_ROOT}/build-qnx-x86_64/secpol.bin" ]; then
  SECPOL_FILES+=("${REPO_ROOT}/build-qnx-x86_64/secpol.bin")
else
  echo "[verify_qnx_phase2] No secpol.bin (secpolcompile not found); running secpol_verify without it."
fi
scp "${SCP_OPTS[@]}" "${SECPOL_FILES[@]}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_mcap/"
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" '
set -e
/tmp/qnx_mcap/flightrec_daemon --out-dir /tmp/qnx_recordings --device /dev/flightrec --live-port 0 >/tmp/qnx_recordings/secpol_daemon.log 2>&1 &
DPID=$!
i=0
while [ ! -e /dev/flightrec ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i+1)); done
/tmp/qnx_mcap/secpol_verify
kill -INT $DPID
wait $DPID || true
'
echo "[verify_qnx_phase2] COMPLETE! (To enforce strict confinement at boot, push /tmp/qnx_mcap/secpol.bin in IFS startup and run: on -T ai_planner_t /tmp/qnx_mcap/secpol_verify --expect-confined)"
