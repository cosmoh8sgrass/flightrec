#!/usr/bin/env bash
set -euo pipefail

# Cross-compiles qnx-mcap (foxglove/mcap QNX 8.0 port) + /dev/flightrec binaries
# for QNX SDP 8.0 (x86_64 for QEMU and/or aarch64le for Raspberry Pi 5).
#
# Prerequisites:
#   source ~/qnx800/qnxsdp-env.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ARCH="${1:-x86_64}"   # x86_64 | aarch64le | all
MCAP_DIR="${MCAP_DIR:-${REPO_ROOT}/third_party/mcap}"

if [ -z "${QNX_HOST:-}" ] || [ -z "${QNX_TARGET:-}" ]; then
  echo "ERROR: QNX_HOST and QNX_TARGET are not set."
  echo "Run: source ~/qnx800/qnxsdp-env.sh"
  exit 1
fi

bash "${REPO_ROOT}/scripts/fetch_mcap.sh" "${MCAP_DIR}"

build_arch() {
  local target_arch="$1"
  local build_dir="${REPO_ROOT}/build-qnx-${target_arch}"
  echo "=== Building qnx-mcap + /dev/flightrec for QNX 8.0 (${target_arch}) ==="

  if command -v cmake >/dev/null 2>&1; then
    cmake -S "${REPO_ROOT}" -B "${build_dir}" \
      -DCMAKE_TOOLCHAIN_FILE="${REPO_ROOT}/ports/mcap/qnx.nto.toolchain.cmake" \
      -DQNX_ARCH="${target_arch}" \
      -DMCAP_UPSTREAM_DIR="${MCAP_DIR}" \
      -DCMAKE_BUILD_TYPE=Release
    cmake --build "${build_dir}" -j"$(nproc)"
  else
    make -C "${REPO_ROOT}" QNX=1 ARCH="${target_arch}" \
      MCAP_DIR="${MCAP_DIR}" BUILD_DIR="${build_dir}" -j"$(nproc)" all
  fi

  if command -v secpolcompile >/dev/null 2>&1; then
    echo "=== Compiling QNX 8.0 security policy (flightrec.secpol) ==="
    secpolcompile -o "${build_dir}/secpol.bin" "${REPO_ROOT}/flightrec/qnx/flightrec.secpol"
  fi

  echo "[build_qnx] Built QNX 8.0 (${target_arch}) binaries in ${build_dir}:"
  ls -lh "${build_dir}"/flightrec_* "${build_dir}"/veh_ctrl "${build_dir}"/perception_sim "${build_dir}"/ai_planner "${build_dir}"/cpu_load "${build_dir}"/mcap_qnx_tests "${build_dir}"/mcap_upstream_unit_tests "${build_dir}"/qnx_mcap_info "${build_dir}"/secpol_verify 2>/dev/null || true
}

if [ "${ARCH}" = "all" ]; then
  build_arch "x86_64"
  build_arch "aarch64le"
else
  build_arch "${ARCH}"
fi
