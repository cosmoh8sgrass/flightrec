# Upstream PR Drafts

## 1. Upstream PR to `foxglove/mcap` (`https://github.com/foxglove/mcap`)

**Title:** `cpp: support QNX Neutrino RTOS 8.0 AArch64 syspage CRC32 detection`

**Summary:**
Adds native QNX Neutrino RTOS 8.0 AArch64 runtime hardware CRC32 detection to `cpp/mcap/include/mcap/crc32.hpp`:

- On QNX AArch64 targets (`__QNX__` / `__QNXNTO__`), includes `<sys/syspage.h>` and checks `SYSPAGE_ENTRY(cpuinfo)->flags & AARCH64_CPU_FLAG_CRC32` when exposed by the SDP headers (and continues to honor compile-time `-march=armv8.1-a` / `__ARM_FEATURE_CRC32`).

**Patch file:** `ports/mcap/patches/0001-qnx8-aarch64-crc32.patch` (verified via `git apply --check` against commit `9207fbdd4630e3c0681c52ab8a223187a9084ce5`).

---

## 2. Upstream PR to `qnx-ports/build-files` (`https://github.com/qnx-ports/build-files`)

**Title:** `ports: add foxglove/mcap C++17 robotics & AV flight-recording library for QNX SDP 8.0`

**Summary:**
Adds `ports/mcap/` following the official `qnx-ports/build-files` recursive Make + CMake cross-compilation layout:
- `ports/mcap/Makefile`, `common.mk`, `qnx.nto.toolchain.cmake`, `nto-x86_64-o/Makefile`, `nto-aarch64-le/Makefile`
- Exports `mcap::mcap` CMake config (`mcapConfig.cmake`, version `2.2.0`) and `mcap.pc` pkg-config metadata
- Automatically links `qnx-ports` `liblz4` and `libzstd` when present in `$QNX_TARGET/$CPUVARDIR/usr/local`, falling back cleanly to uncompressed chunks otherwise
- Includes `mcap_qnx_tests` validating IEEE CRC32, chunked roundtrips, metadata/attachments, crash-truncated recovery, and write throughput.
