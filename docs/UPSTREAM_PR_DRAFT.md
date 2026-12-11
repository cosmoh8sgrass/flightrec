# Upstream PR Drafts

## 1. Upstream PR to `qnx-ports/build-files` (`https://github.com/qnx-ports/build-files`)

**Title:** `ports: add foxglove/mcap C++17 robotics & AV flight-recording library for QNX SDP 8.0`

**Summary:**
Adds `ports/mcap/` following the official `qnx-ports/build-files` recursive Make + CMake cross-compilation layout for **[foxglove/mcap](https://github.com/foxglove/mcap)** (pinned commit `9207fbdd4630e3c0681c52ab8a223187a9084ce5`, library v2.2.0):

- Standard `ports/mcap/Makefile`, `common.mk`, `qnx.nto.toolchain.cmake`, `nto-x86_64-o/Makefile`, and `nto-aarch64-le/Makefile`.
- Upstream `foxglove/mcap` compiles cleanly on QNX SDP 8.0 (`q++ -std=c++17 -D_QNX_SOURCE`) with zero source patches required.
- Exports relocatable `mcap::mcap` CMake targets (`mcapConfig.cmake`, `mcapTargets.cmake`) and `mcap.pc` pkg-config metadata.
- Automatically detects `liblz4` and `libzstd` in `$INSTALL_ROOT/$CPUVARDIR/usr/local` or `$QNX_TARGET/$CPUVARDIR/usr/local`, falling back cleanly to `MCAP_COMPRESSION_NO_LZ4` / `MCAP_COMPRESSION_NO_ZSTD` when absent.
- Enables opt-out `-march=armv8-a+crc` (`MCAP_ARM64_CRC32=ON`) on `aarch64le` to activate upstream's `__ARM_FEATURE_CRC32` hardware CRC32 path (since SDP 8.0 `<aarch64/syspage.h>` does not expose a runtime `CRC32` flag).
- Ships `qnx_mcap_info` (native on-target MCAP inspector & real IEEE CRC32 chunk verifier), `mcap_qnx_tests` (8/8 validation + LZ4/Zstd benchmarks), and optional `mcap_upstream_unit_tests` (building upstream's own `cpp/test/unit_tests.cpp` Catch2 suite — 28 cases / 1,668 assertions on Linux CI, up to 27 non-Linux cases on QNX).

**Verified on:** QNX SDP 8.0. `make -C ports/mcap install` and `uninstall` for `x86_64` and `aarch64le` (LZ4 + Zstd auto-detected, no staging paths in the exported CMake targets, builds from paths containing spaces). Native execution on QNX OS 8.0 `x86_64` in QEMU/KVM and on `aarch64le` in `qemu-system-aarch64` (hardware CRC32 enabled): `mcap_qnx_tests` 8/8 on both; upstream `unit_tests.cpp` 26 of 27 non-Linux cases on both, the 27th needing a >2 GiB sparse file the QEMU guest disk cannot hold.

---

## 2. Upstream PR to `qnx/codelabs` (`https://github.com/qnx/codelabs`)

**Title:** `codelabs: add QNX 8.0 ASan, UBSan, _PULSE_CODE_DISCONNECT & Foxglove MCAP tutorial`

**Summary:**
Adds `codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md` (plus `buggy_sensor.cpp`, `Makefile`, and verified QNX 8.0 screenshots in `img/`), validated with `qnx/codelabs`'s `lib/codelab-meta.js` (0 warnings):

- Documents the real QNX SDP 8.0 target requirements for AddressSanitizer & UBSan (`com.qnx.qnx800.target.tools.cpp`, explicit `-lasan -lubsan`, launching with `on -ad` because QNX ASan refuses ASLR, and resolving frames with `ntox86_64-addr2line`).
- Covers two runtime-free alternatives available in every SDP 8.0: `-fsanitize-undefined-trap-on-error` and QNX's `librcheck`.
- Connects an ASan-instrumented process (`ai_planner_asan`) directly to a native QNX 8.0 `/dev/flightrec` resource manager so a real heap-buffer-overflow triggers `_PULSE_CODE_DISCONNECT` → `io_funcs.close_ocb` and seals an LZ4-compressed, CRC32-verified `.mcap` black-box recording viewable in 3D.
