#!/usr/bin/env bash
set -euo pipefail

# Launches a QNX 8.0 x86_64 Quick Start Target Image (QSTI) or mkqnximage VM in QEMU
# on Linux / WSL2 with KVM acceleration (when available) and user-mode port forwarding:
#   - Host 2222 -> QNX 22   (SSH / SCP)
#   - Host 9876 -> QNX 9876 (/dev/flightrec live Foxglove mirror TCP stream)
#
# Usage:
#   ./scripts/run_qemu_qnx.sh [/path/to/mkqnximage-dir]   (default: ~/qnx-qemu)

QEMU_DIR="${1:-${HOME}/qnx-qemu}"
DISK_IMG="${QEMU_DIR}/output/disk-qemu.vmdk"
KERNEL_IFS="${QEMU_DIR}/output/ifs.bin"

if [ ! -f "${DISK_IMG}" ] || [ ! -f "${KERNEL_IFS}" ]; then
  echo "ERROR: Expected QNX 8.0 QEMU image files:"
  echo "  ${DISK_IMG}"
  echo "  ${KERNEL_IFS}"
  echo ""
  echo "Generate one with QNX SDP 8.0:"
  echo "  source ~/qnx800/qnxsdp-env.sh"
  echo "  mkdir -p ~/qnx-qemu && cd ~/qnx-qemu"
  echo "  mkqnximage --type=qemu --arch=x86_64 --ssh-ident=\$HOME/.ssh/id_ed25519.pub --build"
  echo "(--ssh-ident installs your public key for root, which the deploy/verify scripts log in as.)"
  exit 1
fi
if ! command -v qemu-system-x86_64 >/dev/null 2>&1; then
  echo "ERROR: qemu-system-x86_64 not found. Install with: sudo apt install -y qemu-system-x86"
  exit 1
fi

KVM_ARGS=()
if [ -r /dev/kvm ] && [ -w /dev/kvm ]; then
  echo "[run_qemu_qnx] KVM available (/dev/kvm) -> hardware-accelerated QNX 8.0!"
  # Detect Intel (39) vs AMD (40) host-phys-bits-limit per official QNX WSL codelab
  PHYS_BITS=39
  if grep -qi "AuthenticAMD" /proc/cpuinfo 2>/dev/null; then
    PHYS_BITS=40
  fi
  KVM_ARGS=(--enable-kvm -cpu "host,host-phys-bits-limit=${PHYS_BITS}")
else
  echo "[run_qemu_qnx] /dev/kvm not accessible; using software emulation (add user to kvm group for KVM)."
  KVM_ARGS=(-cpu qemu64)
fi

exec qemu-system-x86_64 \
  "${KVM_ARGS[@]}" \
  -smp 4 \
  -m 4G \
  -drive "file=${DISK_IMG},if=ide,id=drv0" \
  -kernel "${KERNEL_IFS}" \
  -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22,hostfwd=tcp:127.0.0.1:9876-:9876,hostfwd=udp:127.0.0.1:15555-:15555" \
  -device virtio-net-pci,netdev=net0,mac=52:54:00:91:01:ea \
  -object rng-random,filename=/dev/urandom,id=rng0 \
  -device virtio-rng-pci,rng=rng0 \
  -nographic \
  -serial mon:stdio
