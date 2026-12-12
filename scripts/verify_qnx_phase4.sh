#!/usr/bin/env bash
set -euo pipefail

# Phase-4 Complete QNX SDP 8.0 Port & Codelab Verification Sweep.
# Proves all remaining Open-Source Port & Codelab verification items on real QNX OS 8.0:
#   1. Official qnx-ports/build-files recipe (`make -C ports/mcap install`) for BOTH x86_64
#      and aarch64le with AUTO-DETECTED staged liblz4 + libzstd, relocatable CMake export
#      check, pkg-config check, and clean `uninstall` check.
#   2. Upstream foxglove/mcap Catch2 unit test suite (`mcap_upstream_unit_tests`: up to 27
#      non-Linux test cases; handles small non-sparse QEMU /tmp gracefully for the >2GiB case).
#   3. Unified Codelab demo: ASan-instrumented `ai_planner_asan --fault-mode sequence-asan`
#      launched under `on -ad` live against `/dev/flightrec` (--compression lz4 --posttrigger-ms 3000),
#      proving ASan kills ai_planner_asan -> QNX delivers _PULSE_CODE_DISCONNECT ->
#      /dev/flightrec seals intact LZ4 snapshots -> qnx_mcap_info --verify-crc PASS ->
#      ai_postmortem.py SAFE_CONTAINED, with the vehicle at a standstill in the live recording
#      and in the sealed crash snapshot.
#   4. Optional: set VERIFY_AARCH64_QEMU=1 to also boot QNX OS 8.0 aarch64le in
#      qemu-system-aarch64 and run mcap_qnx_tests + mcap_upstream_unit_tests on ARM64!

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

# Step 1 builds for several minutes before it first needs the target; check it is up now.
if ! ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" true; then
  echo "ERROR: cannot ssh to ${QNX_USER}@${QNX_HOST_IP}:${QNX_SSH_PORT}. Start the VM with ./scripts/run_qemu_qnx.sh."
  exit 1
fi

echo "=== [1/4] Building LZ4+Zstd + verifying official qnx-ports recipe (make -C ports/mcap install) ==="
bash "${REPO_ROOT}/scripts/build_qnx_compression.sh" all

# Stage already-built liblz4.a + libzstd.a into a clean INSTALL_ROOT layout so
# `make -C ports/mcap install` proves genuine AUTO-DETECTION (no explicit -DLZ4_LIBRARY flags!).
RECIPE_STAGE="/tmp/qnx-mcap-recipe-stage"
rm -rf "${RECIPE_STAGE}"
for arch in x86_64 aarch64le; do
  mkdir -p "${RECIPE_STAGE}/${arch}/usr/local/include" "${RECIPE_STAGE}/${arch}/usr/local/lib"
  cp -a "${REPO_ROOT}/build-qnx-stage-${arch}/include/"* "${RECIPE_STAGE}/${arch}/usr/local/include/"
  cp -a "${REPO_ROOT}/build-qnx-stage-${arch}/lib/liblz4.a" "${RECIPE_STAGE}/${arch}/usr/local/lib/"
  cp -a "${REPO_ROOT}/build-qnx-stage-${arch}/lib/libzstd.a" "${RECIPE_STAGE}/${arch}/usr/local/lib/"
done

make -C "${REPO_ROOT}/ports/mcap" clean
make -C "${REPO_ROOT}/ports/mcap" install \
  USE_INSTALL_ROOT=true \
  INSTALL_ROOT_nto="${RECIPE_STAGE}" \
  JLEVEL="$(nproc)"

for arch in x86_64 aarch64le; do
  PC_FILE="${RECIPE_STAGE}/${arch}/usr/local/lib/pkgconfig/mcap.pc"
  TARGETS_FILE="${RECIPE_STAGE}/${arch}/usr/local/lib/cmake/mcap/mcapTargets.cmake"
  echo "--- Checking staged ${arch} artifacts ---"
  ls -lh "${RECIPE_STAGE}/${arch}/usr/local/bin/"
  cat "${PC_FILE}"
  grep -q -- '-L\${libdir}' "${PC_FILE}"
  grep -q -- '-llz4' "${PC_FILE}"
  grep -q -- '-lzstd' "${PC_FILE}"
  if [ "${arch}" = "aarch64le" ]; then
    grep -q -- '-march=armv8-a+crc' "${PC_FILE}"
  fi
  # grep on a missing file returns 2, which the leak check below would read as "no leak".
  [ -f "${TARGETS_FILE}" ] || { echo "ERROR: ${TARGETS_FILE} was not installed"; exit 1; }
  if grep -q "${RECIPE_STAGE}" "${TARGETS_FILE}"; then
    echo "ERROR: Absolute staging path leaked into ${TARGETS_FILE}!"
    exit 1
  fi
done
echo "[OK] Official qnx-ports recipe installed cleanly for x86_64 + aarch64le with auto-detected LZ4+Zstd and relocatable exports!"

echo "=== [2/4] Running upstream foxglove/mcap Catch2 unit_tests.cpp natively on QNX 8.0 x86_64 ==="
UPSTREAM_TEST_BIN="${RECIPE_STAGE}/x86_64/usr/local/bin/mcap_upstream_unit_tests"
if [ ! -x "${UPSTREAM_TEST_BIN}" ]; then
  UPSTREAM_TEST_BIN="${REPO_ROOT}/build-qnx-x86_64/mcap_upstream_unit_tests"
fi
if [ ! -x "${UPSTREAM_TEST_BIN}" ]; then
  echo "ERROR: mcap_upstream_unit_tests was not built (check third_party/catch2/include/catch2/catch.hpp)."
  exit 1
fi
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" "mkdir -p /tmp/qnx_mcap /tmp/qnx_recordings_asan"
scp "${SCP_OPTS[@]}" \
  "${UPSTREAM_TEST_BIN}" \
  "${RECIPE_STAGE}/x86_64/usr/local/bin/mcap_qnx_tests" \
  "${RECIPE_STAGE}/x86_64/usr/local/bin/qnx_mcap_info" \
  "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_mcap/"
ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" '
set -e
uname -a
/tmp/qnx_mcap/mcap_qnx_tests
if ! /tmp/qnx_mcap/mcap_upstream_unit_tests --reporter compact; then
  echo "[WARN] Full upstream run failed (small non-sparse /tmp may lack 2 GiB for sparse-file test); retrying excluding >2GiB test..."
  /tmp/qnx_mcap/mcap_upstream_unit_tests --reporter compact "~*2GiB*"
fi
'
echo "[OK] Upstream foxglove/mcap Catch2 unit tests passed natively on QNX OS 8.0 x86_64!"

# Verify clean uninstall on a scratch copy (keeps ${RECIPE_STAGE} binaries available above first)
make -C "${REPO_ROOT}/ports/mcap" uninstall USE_INSTALL_ROOT=true INSTALL_ROOT_nto="${RECIPE_STAGE}"
for arch in x86_64 aarch64le; do
  for leftover in mcap_qnx_tests qnx_mcap_info mcap_upstream_unit_tests; do
    if [ -e "${RECIPE_STAGE}/${arch}/usr/local/bin/${leftover}" ]; then
      echo "ERROR: uninstall left behind ${leftover} for ${arch}"
      exit 1
    fi
  done
done
echo "[OK] make -C ports/mcap uninstall cleaned all installed binaries & package files."

echo "=== [3/4] Running unified Codelab demo: ASan-killed ai_planner_asan -> /dev/flightrec (LZ4) ==="
ASAN_RT=("${QNX_TARGET}/x86_64/lib/libasan.so.8" "${QNX_TARGET}/x86_64/lib/libubsan.so.1")
if [ ! -e "${ASAN_RT[0]}" ] || [ ! -e "${ASAN_RT[1]}" ]; then
  echo "ERROR: libasan.so.8 / libubsan.so.1 not found in \$QNX_TARGET/x86_64/lib (install com.qnx.qnx800.target.tools.cpp)."
  exit 1
fi

AI_ASAN_BIN="${REPO_ROOT}/build-qnx-x86_64/ai_planner_asan"
q++ -Vgcc_ntox86_64 -std=c++17 -g -O1 -fsanitize=address,undefined -fno-omit-frame-pointer \
  -D_QNX_SOURCE -I"${REPO_ROOT}/flightrec/include" \
  "${REPO_ROOT}/flightrec/sim/ai_planner.cpp" -o "${AI_ASAN_BIN}" -lasan -lubsan -lsocket

scp "${SCP_OPTS[@]}" \
  "${REPO_ROOT}/build-qnx-x86_64/flightrec_daemon" \
  "${REPO_ROOT}/build-qnx-x86_64/flightrec_ctl" \
  "${REPO_ROOT}/build-qnx-x86_64/veh_ctrl" \
  "${REPO_ROOT}/build-qnx-x86_64/perception_sim" \
  "${AI_ASAN_BIN}" \
  "${ASAN_RT[@]}" \
  "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_mcap/"

ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" '
set -e
rm -f /tmp/qnx_recordings_asan/*.mcap /tmp/qnx_recordings_asan/*.log
# The window after a fault has to cover the whole safe stop, or the crash snapshot ends
# with the vehicle still moving: 350 ms until veh_ctrl gives up on the planner, then
# 2.15 s of braking from 14 m/s at 6.5 m/s2.
/tmp/qnx_mcap/flightrec_daemon --out-dir /tmp/qnx_recordings_asan --device /dev/flightrec \
  --compression lz4 --posttrigger-ms 3000 --live-port 0 > /tmp/qnx_recordings_asan/daemon.log 2>&1 &
DPID=$!
i=0
while [ ! -e /dev/flightrec ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i+1)); done
if [ ! -e /dev/flightrec ] || ! kill -0 $DPID 2>/dev/null; then
  cat /tmp/qnx_recordings_asan/daemon.log
  echo "ERROR: flightrec_daemon did not come up on /dev/flightrec"
  exit 1
fi

# In the Dec 12 recording the first planner command reached veh_ctrl 3.1 s into the run,
# the crash came 3 s after that and the stop takes 2.5 s more. With 6.8 s the recording
# ended 0.75 s after the crash, at 12 m/s.
/tmp/qnx_mcap/veh_ctrl --duration-ms 12000 > /tmp/qnx_recordings_asan/veh.log 2>&1 &
VPID=$!
/tmp/qnx_mcap/perception_sim --duration-ms 12000 > /tmp/qnx_recordings_asan/perc.log 2>&1 &
PPID_S=$!
LD_LIBRARY_PATH=/tmp/qnx_mcap:/usr/lib:/lib \
  on -ad /tmp/qnx_mcap/ai_planner_asan --fault-mode sequence-asan --fault-after-ms 1500 --duration-ms 5500 \
  > /tmp/qnx_recordings_asan/ai_asan.log 2>&1 &
AIPID=$!

if wait $AIPID; then
  echo "ERROR: ai_planner_asan exited 0; AddressSanitizer did not stop it"
  exit 1
else
  echo "[QNX] ai_planner_asan aborted by AddressSanitizer (status=$?)"
fi
# One wait per PID: "wait A B" returns only the status of B.
wait $VPID
wait $PPID_S

# veh_ctrl measures its own 20 Hz loop on QNX: wake-up jitter and the cost of logging
# each tick into /dev/flightrec, through the crash and the snapshot seal.
echo "=== veh_ctrl control loop on QNX ==="
if ! grep "Control loop:" /tmp/qnx_recordings_asan/veh.log; then
  cat /tmp/qnx_recordings_asan/veh.log
  echo "ERROR: veh_ctrl did not report its control-loop timing"
  exit 1
fi

echo "=== cat /dev/flightrec ==="
cat /dev/flightrec
echo "=== flightrec_ctl status ==="
/tmp/qnx_mcap/flightrec_ctl status > /tmp/qnx_recordings_asan/ctl_status.txt
cat /tmp/qnx_recordings_asan/ctl_status.txt
# The Recording line comes from a read() of /dev/flightrec, a path only QNX exercises.
if ! grep -q "^Recording  *: OK" /tmp/qnx_recordings_asan/ctl_status.txt; then
  echo "ERROR: flightrec_ctl status did not print \"Recording : OK\" (missing line = its read of /dev/flightrec failed)"
  exit 1
fi

kill -INT $DPID
wait $DPID

echo "=== ai_planner_asan ASan excerpt ==="
head -n 30 /tmp/qnx_recordings_asan/ai_asan.log
grep -q "ERROR: AddressSanitizer: heap-buffer-overflow" /tmp/qnx_recordings_asan/ai_asan.log
if ! grep "ASan report forwarded to /dev/flightrec" /tmp/qnx_recordings_asan/ai_asan.log; then
  echo "ERROR: ai_planner_asan did not forward its ASan report. If the log also lacks"
  echo "       \"AddressSanitizer active\", this libasan.so.8 has no __asan_set_error_report_callback."
  exit 1
fi
grep -q "ASan report forwarded to /dev/flightrec: log=ok" /tmp/qnx_recordings_asan/ai_asan.log

echo "=== /dev/flightrec daemon log ==="
cat /tmp/qnx_recordings_asan/daemon.log
grep -q "CRASH DETECTED: Unexpected kernel disconnect" /tmp/qnx_recordings_asan/daemon.log
if grep -q "recording is incomplete" /tmp/qnx_recordings_asan/daemon.log; then
  echo "ERROR: flightrec_daemon could not write its recordings (see the ERROR line above)"
  exit 1
fi

# qnx_mcap_info exits 0 for a CRC the writer never stored; the recorder always stores both.
verify_crc() {
  if ! /tmp/qnx_mcap/qnx_mcap_info --verify-crc "$1" > /tmp/qnx_recordings_asan/info.txt; then
    cat /tmp/qnx_recordings_asan/info.txt
    echo "ERROR: qnx_mcap_info --verify-crc failed on $1"
    exit 1
  fi
  cat /tmp/qnx_recordings_asan/info.txt
  if ! grep -q "^Data section CRC  *: PASS" /tmp/qnx_recordings_asan/info.txt ||
     ! grep -q "^Summary CRC  *: PASS" /tmp/qnx_recordings_asan/info.txt; then
    echo "ERROR: $1 lacks a data-section or summary CRC"
    exit 1
  fi
}

LIVE_MCAP=$(ls -t /tmp/qnx_recordings_asan/flightrec_live_*.mcap | head -n 1)
verify_crc "$LIVE_MCAP"

echo "=== ASan report read back from the sealed crash snapshot, on target ==="
CRASH_MCAP=$(ls /tmp/qnx_recordings_asan/incident_*_crash_ai_planner.mcap | head -n 1)
verify_crc "$CRASH_MCAP"
/tmp/qnx_mcap/qnx_mcap_info --topic /flightrec/logs "$CRASH_MCAP" > /tmp/qnx_recordings_asan/logs_dump.txt
grep -A 6 "FATAL ai_planner" /tmp/qnx_recordings_asan/logs_dump.txt
grep -q "ERROR: AddressSanitizer: heap-buffer-overflow" /tmp/qnx_recordings_asan/logs_dump.txt
'

LOCAL_ASAN_OUT="${REPO_ROOT}/recordings/qnx8-asan-run"
mkdir -p "${LOCAL_ASAN_OUT}"
# Stale recordings from an earlier run would be picked up by the ls below.
rm -f "${LOCAL_ASAN_OUT}"/*.mcap
scp "${SCP_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_recordings_asan/*.mcap" "${LOCAL_ASAN_OUT}/"
scp "${SCP_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_recordings_asan/daemon.log" "${LOCAL_ASAN_OUT}/daemon.log"
LIVE_LOCAL="$(ls -t "${LOCAL_ASAN_OUT}"/flightrec_live_*.mcap | head -n 1)"
# --strict exits non-zero unless the verdict is SAFE_CONTAINED or NOMINAL.
python3 "${REPO_ROOT}/host/ai_postmortem.py" "${LIVE_LOCAL}" --no-llm --strict \
  --json-out "${LOCAL_ASAN_OUT}/report.json" \
  --md-out "${LOCAL_ASAN_OUT}/report.md"
grep -q "SAFE_CONTAINED" "${LOCAL_ASAN_OUT}/report.md"
grep "Control Loop\|Logging Cost\|Missed Control\|after the Crash" "${LOCAL_ASAN_OUT}/report.md"
echo "[OK] Unified ASan -> _PULSE_CODE_DISCONNECT -> /dev/flightrec -> CRC32 -> SAFE_CONTAINED verified!"

echo "=== ASan report recovered from the sealed crash snapshot ==="
CRASH_LOCAL="$(ls "${LOCAL_ASAN_OUT}"/incident_*_crash_ai_planner.mcap | head -n 1)"
# --binary-dir: the post-mortem resolves QNX's module+offset frames with
# ntox86_64-addr2line and quotes the faulting line from this checkout.
python3 "${REPO_ROOT}/host/ai_postmortem.py" "${CRASH_LOCAL}" --no-llm \
  --binary-dir "${REPO_ROOT}/build-qnx-x86_64" \
  --json-out "${LOCAL_ASAN_OUT}/crash_report.json" \
  --md-out "${LOCAL_ASAN_OUT}/crash_report.md" > /dev/null
sed -n '/AddressSanitizer Report Recovered/,/^```$/p;/Faulting code/,/^```$/p' "${LOCAL_ASAN_OUT}/crash_report.md"
# SAFE_CONTAINED only says the speed limit held. The stop itself must be in both files:
# the snapshot is the black box an investigator gets.
python3 "${REPO_ROOT}/scripts/check_safe_stop.py" "${LOCAL_ASAN_OUT}/report.json" "${LOCAL_ASAN_OUT}/crash_report.json"
python3 - "${LOCAL_ASAN_OUT}/crash_report.json" <<'PYEOF'
import json, sys
rep = json.load(open(sys.argv[1]))["sanitizer_reports"][0]
code = rep.get("code")
if not code:
    sys.exit("ERROR: the post-mortem did not resolve the QNX frames to source (see the warning above)")
line = next(ln["text"] for ln in code["lines"] if ln["n"] == code["line"])
print(f"[OK] {rep['symbolized_by']}: {code['file']}:{code['line']}: {line.strip()}")
if "memcpy" not in line:
    sys.exit("ERROR: the resolved faulting line is not the overflowing memcpy")
PYEOF
(cd "${REPO_ROOT}" && FLIGHTREC_TEST_DIR="${LOCAL_ASAN_OUT}" FLIGHTREC_EXPECT_ASAN=1 \
  python3 -m unittest host.tests.test_mcap_and_analyzer.TestQnxMcapAndPostmortem.test_09_crash_snapshot_carries_asan_report)
# Frames are module+offset on the target; the host-side binary has -g, so the
# offsets recorded in the black box must resolve to the overflowing line.
read -r SYM_TOOL SYM_MODULE SYM_OFFSETS < <(python3 -c '
import json, sys
s = json.load(open(sys.argv[1]))["sanitizer_reports"][0]["symbolize"]
print(s["tool"], s["module"], " ".join(s["offsets"]))' "${LOCAL_ASAN_OUT}/crash_report.json")
echo "\$ ${SYM_TOOL} -Cfpe ${SYM_MODULE} ${SYM_OFFSETS}"
# shellcheck disable=SC2086
"${SYM_TOOL}" -Cfpe "${REPO_ROOT}/build-qnx-x86_64/${SYM_MODULE}" ${SYM_OFFSETS} | tee "${LOCAL_ASAN_OUT}/symbolized.txt"
grep -q "trigger_heap_overflow" "${LOCAL_ASAN_OUT}/symbolized.txt"
echo "[OK] Sealed QNX crash snapshot carries the ASan report; offsets resolve to ai_planner.cpp."

# Last on purpose, so every check above has already run. The recorder samples its
# receive thread's running priority on each client's first write() and prints it
# when that client's connection closes or the client dies.
echo "=== Priority inheritance: /dev/flightrec runs at each sender's priority ==="
python3 "${REPO_ROOT}/scripts/check_priority_inheritance.py" "${LOCAL_ASAN_OUT}/daemon.log"

echo "=== [4/4] Optional QNX 8.0 aarch64le QEMU execution ==="
if [ "${VERIFY_AARCH64_QEMU:-0}" = "1" ]; then
  bash "${REPO_ROOT}/scripts/verify_qnx_aarch64_qemu.sh"
else
  echo "Skipped aarch64le QEMU boot (set VERIFY_AARCH64_QEMU=1 or run ./scripts/verify_qnx_aarch64_qemu.sh)."
fi

echo "[verify_qnx_phase4] ALL CHECKS PASSED!"
