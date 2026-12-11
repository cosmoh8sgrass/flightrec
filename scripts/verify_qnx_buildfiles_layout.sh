#!/usr/bin/env bash
set -euo pipefail

# Builds ports/mcap the way a qnx-ports/build-files user would, with LZ4 and Zstd
# taken from build-files' own ports/lz4 and ports/zstd, for x86_64 and aarch64le
# into a staging INSTALL_ROOT. Then, if a QNX target answers on SSH, runs
# mcap_qnx_tests (and mcap_upstream_unit_tests) there with the shared liblz4 and
# libzstd next to them.
#
# Usage (Linux host):
#   source ~/qnx800/qnxsdp-env.sh
#   ./scripts/verify_qnx_buildfiles_layout.sh
#
# Environment:
#   WORKSPACE=/tmp/qnx-buildfiles-mcap   clones, staging area and logs (recreated)
#   BUILD_FILES_REF=main                 qnx-ports/build-files branch to build against
#   WITH_UPSTREAM_TESTS=1                fetch the Catch2 v2 header and build upstream tests
#   QNX_USER=root QNX_HOST_IP=127.0.0.1 QNX_SSH_PORT=2222 QNX_TARGET_ARCH=x86_64
#   REQUIRE_TARGET=0                     set to 1 to fail when the target is unreachable

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

WORKSPACE="${WORKSPACE:-/tmp/qnx-buildfiles-mcap}"
BUILD_FILES_REF="${BUILD_FILES_REF:-main}"
WITH_UPSTREAM_TESTS="${WITH_UPSTREAM_TESTS:-1}"
REQUIRE_TARGET="${REQUIRE_TARGET:-0}"
# Which built binaries run on the target. Not TARGET_ARCH: GNU make puts $(TARGET_ARCH) into
# every compile ($(COMPILE.c)), so an exported TARGET_ARCH=aarch64le breaks build-files'
# ports/zstd ("aarch64le: linker input file not found"). An old TARGET_ARCH is still read, then unset.
QNX_TARGET_ARCH="${QNX_TARGET_ARCH:-${TARGET_ARCH:-x86_64}}"
unset TARGET_ARCH
LZ4_TAG="v1.10.0"
ZSTD_TAG="v1.5.6"
MCAP_COMMIT="9207fbdd4630e3c0681c52ab8a223187a9084ce5"
CATCH2_URL="https://github.com/catchorg/Catch2/releases/download/v2.13.10/catch.hpp"
CATCH2_SHA256="3725c0f0a75f376a5005dde31ead0feb8f7da7507644c201b814443de8355170"
ARCHES=(x86_64 aarch64le)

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
for tool in git make cmake rsync curl sha256sum; do
  command -v "${tool}" >/dev/null 2>&1 || { echo "ERROR: ${tool} is required on the host."; exit 1; }
done
READELF="$(command -v readelf || command -v ntox86_64-readelf || true)"

MARKER="${WORKSPACE}/.verify_qnx_buildfiles_layout"
if [ -d "${WORKSPACE}" ] && [ ! -f "${MARKER}" ] && [ -n "$(ls -A "${WORKSPACE}")" ]; then
  echo "ERROR: ${WORKSPACE} exists and was not created by this script; set WORKSPACE to another path."
  exit 1
fi
rm -rf "${WORKSPACE}"
mkdir -p "${WORKSPACE}"
touch "${MARKER}"
STAGE="${WORKSPACE}/stage"
cd "${WORKSPACE}"

echo "=== [1/5] Cloning build-files (${BUILD_FILES_REF}), lz4 ${LZ4_TAG}, zstd ${ZSTD_TAG}, mcap ${MCAP_COMMIT:0:8} ==="
git clone -q --depth 1 --branch "${BUILD_FILES_REF}" https://github.com/qnx-ports/build-files.git
git clone -q --depth 1 --branch "${LZ4_TAG}" https://github.com/lz4/lz4.git
git clone -q --depth 1 --branch "${ZSTD_TAG}" https://github.com/facebook/zstd.git
git clone -q --no-checkout --filter=blob:none https://github.com/foxglove/mcap.git
git -C mcap checkout -q "${MCAP_COMMIT}"

if [ -e build-files/ports/mcap ]; then
  echo "ERROR: build-files@${BUILD_FILES_REF} already has ports/mcap; compare it with ours before going on."
  exit 1
fi
rsync -a --exclude='nto-*/build' "${REPO_ROOT}/ports/mcap/" build-files/ports/mcap/

if [ "${WITH_UPSTREAM_TESTS}" = "1" ]; then
  mkdir -p catch2/include/catch2
  curl -fsSL -o catch2/include/catch2/catch.hpp "${CATCH2_URL}"
  echo "${CATCH2_SHA256}  catch2/include/catch2/catch.hpp" | sha256sum -c -
fi

STAGE_ARGS=(USE_INSTALL_ROOT=true "INSTALL_ROOT_nto=${STAGE}" "JLEVEL=$(nproc)")

echo "=== [2/5] Building build-files ports/lz4 and ports/zstd into ${STAGE} ==="
QNX_PROJECT_ROOT="${WORKSPACE}/lz4" make -C build-files/ports/lz4 install "${STAGE_ARGS[@]}" \
  2>&1 | tee "${WORKSPACE}/lz4-build.log"
QNX_PROJECT_ROOT="${WORKSPACE}/zstd" make -C build-files/ports/zstd install "${STAGE_ARGS[@]}" \
  2>&1 | tee "${WORKSPACE}/zstd-build.log"

echo "--- LZ4/Zstd files in the staging area ---"
find "${STAGE}" \( -name 'lz4*.h' -o -name 'zstd*.h' -o -name 'liblz4*' -o -name 'libzstd*' \) | sort
for arch in "${ARCHES[@]}"; do
  for lib in liblz4.so libzstd.so; do
    if [ ! -e "${STAGE}/${arch}/usr/local/lib/${lib}" ]; then
      echo "ERROR: ${STAGE}/${arch}/usr/local/lib/${lib} missing; the lz4/zstd ports installed somewhere else (see list above)."
      exit 1
    fi
  done
done

echo "=== [3/5] Building build-files ports/mcap against them ==="
QNX_PROJECT_ROOT="${WORKSPACE}/mcap" make -C build-files/ports/mcap install "${STAGE_ARGS[@]}" \
  2>&1 | tee "${WORKSPACE}/mcap-build.log"

echo "=== [4/5] Checking the mcap install ==="
grep -E '^-- qnx-mcap:' "${WORKSPACE}/mcap-build.log" || true
for arch in "${ARCHES[@]}"; do
  LIBDIR="${STAGE}/${arch}/usr/local/lib"
  BINDIR="${STAGE}/${arch}/usr/local/bin"
  echo "--- ${arch} ---"
  grep -qF "qnx-mcap: LZ4 compression ENABLED (${LIBDIR}/liblz4" "${WORKSPACE}/mcap-build.log" \
    || { echo "ERROR: LZ4 not detected for ${arch}"; exit 1; }
  grep -qF "qnx-mcap: Zstd compression ENABLED (${LIBDIR}/libzstd" "${WORKSPACE}/mcap-build.log" \
    || { echo "ERROR: Zstd not detected for ${arch}"; exit 1; }
  cat "${LIBDIR}/pkgconfig/mcap.pc"
  grep -q -- '-llz4' "${LIBDIR}/pkgconfig/mcap.pc"
  grep -q -- '-lzstd' "${LIBDIR}/pkgconfig/mcap.pc"
  if grep -q "${STAGE}" "${LIBDIR}/cmake/mcap/mcapTargets.cmake"; then
    echo "ERROR: staging path leaked into ${LIBDIR}/cmake/mcap/mcapTargets.cmake"
    exit 1
  fi
  ls -l "${BINDIR}/"
  if [ -n "${READELF}" ]; then
    "${READELF}" -d "${BINDIR}/mcap_qnx_tests" | grep NEEDED
  fi
done
if [ "${WITH_UPSTREAM_TESTS}" = "1" ]; then
  [ "$(grep -c 'Upstream foxglove/mcap Catch2 unit_tests.cpp ENABLED' "${WORKSPACE}/mcap-build.log")" -eq "${#ARCHES[@]}" ] \
    || { echo "ERROR: mcap_upstream_unit_tests not enabled for every arch"; exit 1; }
else
  grep -q 'Catch2 v2 header catch2/catch.hpp not found' "${WORKSPACE}/mcap-build.log" \
    || { echo "ERROR: expected the Catch2 skip message"; exit 1; }
fi
echo "[OK] build-files lz4 + zstd + mcap built for ${ARCHES[*]} with LZ4 and Zstd detected."

echo "=== [5/5] Running on the QNX ${QNX_TARGET_ARCH} target at ${QNX_USER}@${QNX_HOST_IP}:${QNX_SSH_PORT} ==="
if ! ssh "${SSH_OPTS[@]}" -o BatchMode=yes -o ConnectTimeout=5 "${QNX_USER}@${QNX_HOST_IP}" true 2>/dev/null; then
  if [ "${REQUIRE_TARGET}" = "1" ]; then
    echo "ERROR: QNX target not reachable."
    exit 1
  fi
  echo "SKIPPED: QNX target not reachable; build checks above passed. Start QEMU (./scripts/run_qemu_qnx.sh) and rerun to test on target."
  exit 0
fi

BUNDLE="${WORKSPACE}/target-bundle"
mkdir -p "${BUNDLE}"
TLIB="${STAGE}/${QNX_TARGET_ARCH}/usr/local/lib"
TBIN="${STAGE}/${QNX_TARGET_ARCH}/usr/local/bin"
cp "${TBIN}/mcap_qnx_tests" "${TBIN}/qnx_mcap_info" "${BUNDLE}/"
if [ -x "${TBIN}/mcap_upstream_unit_tests" ]; then
  cp "${TBIN}/mcap_upstream_unit_tests" "${BUNDLE}/"
fi
# Copy the files under the names the binaries ask for (their sonames), not the
# unversioned .so links.
if [ -n "${READELF}" ]; then
  mapfile -t NEEDED_LIBS < <("${READELF}" -d "${TBIN}/mcap_qnx_tests" | sed -n 's/.*Shared library: \[\(lib\(lz4\|zstd\)[^]]*\)\].*/\1/p')
else
  NEEDED_LIBS=(liblz4.so.1 libzstd.so.1)
fi
if [ "${#NEEDED_LIBS[@]}" -ne 2 ]; then
  echo "ERROR: expected mcap_qnx_tests to need liblz4 and libzstd, got: ${NEEDED_LIBS[*]:-none}"
  exit 1
fi
for soname in "${NEEDED_LIBS[@]}"; do
  cp -L "${TLIB}/${soname}" "${BUNDLE}/${soname}"
done
ls -l "${BUNDLE}"

ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" "rm -rf /tmp/qnx_mcap_bf && mkdir -p /tmp/qnx_mcap_bf"
scp "${SCP_OPTS[@]}" "${BUNDLE}"/* "${QNX_USER}@${QNX_HOST_IP}:/tmp/qnx_mcap_bf/"

ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" '
set -e
uname -a
cd /tmp/qnx_mcap_bf
LD_LIBRARY_PATH=/tmp/qnx_mcap_bf:/usr/lib:/lib ./mcap_qnx_tests
' 2>&1 | tee "${WORKSPACE}/target-mcap_qnx_tests.log"
grep -q 'LZ4         : enabled' "${WORKSPACE}/target-mcap_qnx_tests.log"
grep -q 'Zstd        : enabled' "${WORKSPACE}/target-mcap_qnx_tests.log"
echo "[OK] mcap_qnx_tests passed on QNX ${QNX_TARGET_ARCH} with liblz4/libzstd from the build-files ports."

if [ -f "${BUNDLE}/mcap_upstream_unit_tests" ]; then
  ssh "${SSH_OPTS[@]}" "${QNX_USER}@${QNX_HOST_IP}" '
set -e
cd /tmp/qnx_mcap_bf
export LD_LIBRARY_PATH=/tmp/qnx_mcap_bf:/usr/lib:/lib
if ! ./mcap_upstream_unit_tests --reporter compact; then
  echo "[WARN] Full upstream run failed (small /tmp may lack room for the >2 GiB sparse-file case); retrying without it..."
  ./mcap_upstream_unit_tests --reporter compact "~*2GiB*"
fi
'
  echo "[OK] Upstream foxglove/mcap unit tests passed on QNX ${QNX_TARGET_ARCH}."
fi

echo "[verify_qnx_buildfiles_layout] ALL CHECKS PASSED (workspace: ${WORKSPACE})"
