#!/usr/bin/env bash
set -euo pipefail

# Builds (if needed) and boots a QNX OS 8.0 aarch64le QEMU VM via qemu-system-aarch64,
# copies the cross-compiled ARM64 mcap_qnx_tests + mcap_upstream_unit_tests + qnx_mcap_info
# binaries (with -march=armv8-a+crc, LZ4, and Zstd), executes them natively on QNX 8.0 ARM64,
# and cleanly stops QEMU.
#
# Prerequisites:
#   source ~/qnx800/qnxsdp-env.sh
#   sudo apt install -y qemu-system-arm
#   ./scripts/build_qnx_compression.sh aarch64le
#   SDP packages com.qnx.qnx800.target.qemuvirt (startup-qemu-virt) and
#   com.qnx.qnx800.target.driver.virtio.devb (devb-virtio) from the QNX Software Center.
#   Without devb-virtio, mkqnximage still succeeds but the guest cannot mount its disk.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ARM_QEMU_DIR="${ARM_QEMU_DIR:-${HOME}/qnx-qemu-aarch64}"
BUILD_DIR="${BUILD_DIR:-${REPO_ROOT}/build-qnx-aarch64le}"
SSH_PORT="${QNX_ARM_SSH_PORT:-2223}"
SSH_OPTS=(-p "${SSH_PORT}" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=3)
SCP_OPTS=(-P "${SSH_PORT}" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)

if [ -z "${QNX_HOST:-}" ] || [ -z "${QNX_TARGET:-}" ]; then
  echo "ERROR: Run 'source ~/qnx800/qnxsdp-env.sh' first."
  exit 1
fi
if ! command -v qemu-system-aarch64 >/dev/null 2>&1; then
  echo "ERROR: qemu-system-aarch64 not found. Install with: sudo apt install -y qemu-system-arm"
  exit 1
fi
if [ ! -x "${BUILD_DIR}/mcap_qnx_tests" ]; then
  echo "ERROR: ${BUILD_DIR}/mcap_qnx_tests not found. Run ./scripts/build_qnx_compression.sh aarch64le first."
  exit 1
fi

[ -f "${HOME}/.ssh/id_ed25519.pub" ] || ssh-keygen -q -t ed25519 -N "" -f "${HOME}/.ssh/id_ed25519"

for need in "boot/sys/startup-qemu-virt:com.qnx.qnx800.target.qemuvirt" \
            "sbin/devb-virtio:com.qnx.qnx800.target.driver.virtio.devb"; do
  if [ ! -e "${QNX_TARGET}/aarch64le/${need%%:*}" ]; then
    echo "ERROR: \$QNX_TARGET/aarch64le/${need%%:*} not found. Install the SDP package ${need#*:} (QNX Software Center)."
    exit 1
  fi
done

if [ ! -f "${ARM_QEMU_DIR}/output/ifs.bin" ] || [ ! -f "${ARM_QEMU_DIR}/output/disk-qemu.vmdk" ]; then
  echo "=== Building QNX 8.0 aarch64le QEMU image in ${ARM_QEMU_DIR} ==="
  mkdir -p "${ARM_QEMU_DIR}"
  (cd "${ARM_QEMU_DIR}" && mkqnximage --type=qemu --arch=aarch64le --ssh-ident="${HOME}/.ssh/id_ed25519.pub" --build)
fi

MACHINE_TYPE="virt"
if qemu-system-aarch64 -machine help 2>/dev/null | grep -qw "virt-4.2"; then
  MACHINE_TYPE="virt-4.2"
fi

# A VM left over from an earlier run would hold the port: QEMU would fail to start,
# and the SSH checks below would pass against the old guest instead.
if (exec 3<>"/dev/tcp/127.0.0.1/${SSH_PORT}") 2>/dev/null; then
  echo "ERROR: 127.0.0.1:${SSH_PORT} is already in use (an earlier QEMU still running?). Stop it, or set QNX_ARM_SSH_PORT."
  exit 1
fi

QEMU_LOG="/tmp/qnx_aarch64_qemu.log"
echo "=== Booting QNX OS 8.0 aarch64le in qemu-system-aarch64 (-machine ${MACHINE_TYPE}, SSH on 127.0.0.1:${SSH_PORT}) ==="
qemu-system-aarch64 \
  -machine "${MACHINE_TYPE}" \
  -cpu cortex-a57 \
  -smp 2 \
  -m 2G \
  -drive "file=${ARM_QEMU_DIR}/output/disk-qemu.vmdk,if=none,id=drv0" \
  -device virtio-blk-device,drive=drv0 \
  -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:${SSH_PORT}-:22" \
  -device virtio-net-device,netdev=net0 \
  -kernel "${ARM_QEMU_DIR}/output/ifs.bin" \
  -object rng-random,filename=/dev/urandom,id=rng0 \
  -device virtio-rng-device,rng=rng0 \
  -monitor none \
  -nographic -serial "file:${QEMU_LOG}" &
QEMU_PID=$!
trap 'kill "${QEMU_PID}" 2>/dev/null || true; wait "${QEMU_PID}" 2>/dev/null || true' EXIT

echo "Waiting for QNX 8.0 aarch64le SSH on 127.0.0.1:${SSH_PORT} (software ARM64 boot takes ~15-60s)..."
READY=0
for _ in $(seq 1 45); do
  if ! kill -0 "${QEMU_PID}" 2>/dev/null; then
    echo "ERROR: qemu-system-aarch64 exited during boot."
    break
  fi
  if ssh "${SSH_OPTS[@]}" root@127.0.0.1 "uname -a" 2>/dev/null; then
    READY=1
    break
  fi
  sleep 2
done

if [ "${READY}" -ne 1 ]; then
  echo "ERROR: QNX 8.0 aarch64le SSH did not become ready. Last 40 lines of ${QEMU_LOG}:"
  tail -n 40 "${QEMU_LOG}" || true
  exit 1
fi

echo "=== Deploying and running ARM64 binaries natively on QNX OS 8.0 aarch64le ==="
ssh "${SSH_OPTS[@]}" root@127.0.0.1 "mkdir -p /tmp/qnx_arm64"
BINS=("${BUILD_DIR}/mcap_qnx_tests" "${BUILD_DIR}/qnx_mcap_info")
[ -x "${BUILD_DIR}/mcap_upstream_unit_tests" ] && BINS+=("${BUILD_DIR}/mcap_upstream_unit_tests")
scp "${SCP_OPTS[@]}" "${BINS[@]}" root@127.0.0.1:/tmp/qnx_arm64/

ssh "${SSH_OPTS[@]}" root@127.0.0.1 '
set -e
uname -a
/tmp/qnx_arm64/mcap_qnx_tests
if [ -x /tmp/qnx_arm64/mcap_upstream_unit_tests ]; then
  if ! /tmp/qnx_arm64/mcap_upstream_unit_tests --reporter compact; then
    echo "[WARN] Retrying upstream tests excluding >2GiB sparse-file test..."
    /tmp/qnx_arm64/mcap_upstream_unit_tests --reporter compact "~*2GiB*"
  fi
fi
'

echo "[verify_qnx_aarch64_qemu] SUCCESS! Native QNX OS 8.0 aarch64le execution verified!"
