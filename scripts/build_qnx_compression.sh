#!/usr/bin/env bash
set -euo pipefail

# Cross-compiles static liblz4 + libzstd for QNX SDP 8.0 (x86_64 or aarch64le)
# into a clean local staging sysroot, then builds qnx-mcap + /dev/flightrec
# WITH FULL LZ4 & ZSTD CHUNK COMPRESSION ENABLED!
#
# Usage:
#   source ~/qnx800/qnxsdp-env.sh
#   ./scripts/build_qnx_compression.sh x86_64      # or aarch64le | all

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ARCH="${1:-x86_64}"
THIRD_PARTY="${THIRD_PARTY:-${REPO_ROOT}/third_party}"
MCAP_DIR="${MCAP_DIR:-${THIRD_PARTY}/mcap}"

if [ -z "${QNX_HOST:-}" ] || [ -z "${QNX_TARGET:-}" ]; then
  echo "ERROR: QNX_HOST and QNX_TARGET must be set. Run: source ~/qnx800/qnxsdp-env.sh"
  exit 1
fi

mkdir -p "${THIRD_PARTY}"
bash "${REPO_ROOT}/scripts/fetch_mcap.sh" "${MCAP_DIR}"

if [ ! -d "${THIRD_PARTY}/lz4/.git" ]; then
  echo "=== Cloning upstream lz4 (v1.10.0) ==="
  git clone --depth 1 --branch v1.10.0 https://github.com/lz4/lz4.git "${THIRD_PARTY}/lz4"
fi

if [ ! -d "${THIRD_PARTY}/zstd/.git" ]; then
  echo "=== Cloning upstream zstd (v1.5.6) ==="
  git clone --depth 1 --branch v1.5.6 https://github.com/facebook/zstd.git "${THIRD_PARTY}/zstd"
fi

build_compressed_arch() {
  local target_arch="$1"
  local stage_dir="${REPO_ROOT}/build-qnx-stage-${target_arch}"
  local build_dir="${REPO_ROOT}/build-qnx-${target_arch}"
  mkdir -p "${stage_dir}"

  echo "=== [1/3] Cross-compiling liblz4 for QNX 8.0 (${target_arch}) ==="
  cmake -S "${THIRD_PARTY}/lz4/build/cmake" -B "${stage_dir}/build-lz4" \
    -DCMAKE_TOOLCHAIN_FILE="${REPO_ROOT}/ports/mcap/qnx.nto.toolchain.cmake" \
    -DQNX_ARCH="${target_arch}" \
    -DCMAKE_BUILD_TYPE=Release \
    -DBUILD_SHARED_LIBS=OFF \
    -DBUILD_STATIC_LIBS=ON \
    -DLZ4_BUILD_CLI=OFF \
    -DLZ4_BUILD_LEGACY_LZ4C=OFF \
    -DCMAKE_INSTALL_PREFIX="${stage_dir}"
  cmake --build "${stage_dir}/build-lz4" -j"$(nproc)"
  cmake --install "${stage_dir}/build-lz4"

  echo "=== [2/3] Cross-compiling libzstd for QNX 8.0 (${target_arch}) ==="
  cmake -S "${THIRD_PARTY}/zstd/build/cmake" -B "${stage_dir}/build-zstd" \
    -DCMAKE_TOOLCHAIN_FILE="${REPO_ROOT}/ports/mcap/qnx.nto.toolchain.cmake" \
    -DQNX_ARCH="${target_arch}" \
    -DCMAKE_ASM_FLAGS="-Vgcc_nto${target_arch}" \
    -DCMAKE_BUILD_TYPE=Release \
    -DZSTD_BUILD_PROGRAMS=OFF \
    -DZSTD_BUILD_SHARED=OFF \
    -DZSTD_BUILD_STATIC=ON \
    -DZSTD_BUILD_TESTS=OFF \
    -DZSTD_MULTITHREAD_SUPPORT=OFF \
    -DCMAKE_INSTALL_PREFIX="${stage_dir}"
  cmake --build "${stage_dir}/build-zstd" -j"$(nproc)"
  cmake --install "${stage_dir}/build-zstd"

  echo "=== [3/3] Cross-compiling qnx-mcap + /dev/flightrec WITH LZ4 & ZSTD (${target_arch}) ==="
  rm -rf "${build_dir}"
  cmake -S "${REPO_ROOT}" -B "${build_dir}" \
    -DCMAKE_TOOLCHAIN_FILE="${REPO_ROOT}/ports/mcap/qnx.nto.toolchain.cmake" \
    -DQNX_ARCH="${target_arch}" \
    -DCMAKE_FIND_ROOT_PATH="${stage_dir};${QNX_TARGET};${QNX_TARGET}/${target_arch}" \
    -DLZ4_INCLUDE_DIR="${stage_dir}/include" \
    -DLZ4_LIBRARY="${stage_dir}/lib/liblz4.a" \
    -DZSTD_INCLUDE_DIR="${stage_dir}/include" \
    -DZSTD_LIBRARY="${stage_dir}/lib/libzstd.a" \
    -DMCAP_UPSTREAM_DIR="${MCAP_DIR}" \
    -DMCAP_ENABLE_LZ4=ON \
    -DMCAP_ENABLE_ZSTD=ON \
    -DCMAKE_BUILD_TYPE=Release
  cmake --build "${build_dir}" -j"$(nproc)"

  if command -v secpolcompile >/dev/null 2>&1; then
    secpolcompile -o "${build_dir}/secpol.bin" "${REPO_ROOT}/flightrec/qnx/flightrec.secpol"
  fi

  echo "[build_qnx_compression] Built QNX 8.0 (${target_arch}) binaries with LZ4+Zstd in ${build_dir}:"
  ls -lh "${build_dir}"/mcap_qnx_tests "${build_dir}"/mcap_upstream_unit_tests "${build_dir}"/qnx_mcap_info "${build_dir}"/flightrec_* "${build_dir}"/veh_ctrl "${build_dir}"/perception_sim "${build_dir}"/ai_planner "${build_dir}"/cpu_load "${build_dir}"/secpol_verify 2>/dev/null || true
}

if [ "${ARCH}" = "all" ]; then
  build_compressed_arch "x86_64"
  build_compressed_arch "aarch64le"
else
  build_compressed_arch "${ARCH}"
fi
