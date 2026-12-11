# Foxglove MCAP — QNX OS 8.0 Port (`ports/mcap`)

Official-format `qnx-ports/build-files` recipe, CMake & pkg-config packaging, on-target CRC32 inspector (`qnx_mcap_info`), and validation suite for **[foxglove/mcap](https://github.com/foxglove/mcap)** (C++17 library).

- **Upstream Repository:** `https://github.com/foxglove/mcap`
- **Pinned Upstream Commit:** `9207fbdd4630e3c0681c52ab8a223187a9084ce5` (library version `2.2.0`)
- **Target OS:** QNX Software Development Platform (SDP) **8.0** (`x86_64` and `aarch64le`)
- **Toolchain:** `q++` (`gcc_ntox86_64`, `gcc_ntoaarch64le`, C++17 / `libc++`)

## What This Port Delivers

1. **Zero-Patch Upstream Compatibility + Hardware CRC32 on QNX 8.0:**
   - Upstream `foxglove/mcap` (`cpp/mcap/include/mcap/*.hpp`) compiles cleanly under QNX SDP 8.0 `q++` (`-std=c++17 -D_QNX_SOURCE`) with **no invasive source patches required**.
   - On `x86_64`, upstream's runtime PCLMULQDQ CRC32 dispatch works out of the box.
   - On `aarch64le`, SDP 8.0's `<aarch64/syspage.h>` does not expose a `CRC32` CPU feature flag; instead, this port enables `-march=armv8-a+crc` by default on QNX `aarch64le` (`MCAP_ARM64_CRC32=ON`, opt-out via `-DMCAP_ARM64_CRC32=OFF` if you want to keep your own `-march`/`-mcpu` or target baseline ARMv8.0 cores), which activates upstream's compile-time `__ARM_FEATURE_CRC32` hardware `__crc32d` path cleanly.
2. **First-Class `qnx-ports/build-files` Packaging:**
   - Standard `Makefile`, `common.mk`, `qnx.nto.toolchain.cmake`, `nto-x86_64-o/Makefile`, and `nto-aarch64-le/Makefile`.
   - Exports relocatable `mcap::mcap` CMake targets (`mcapConfig.cmake`, `mcapTargets.cmake`) and `mcap.pc` pkg-config metadata.
   - Automatically detects `liblz4` and `libzstd` in `$INSTALL_ROOT/$CPUVARDIR/usr/local` or `$QNX_TARGET/$CPUVARDIR/usr/local`, falling back cleanly to `MCAP_COMPRESSION_NO_LZ4` / `MCAP_COMPRESSION_NO_ZSTD` when absent.
3. **On-Target Tooling & Upstream Unit Test Verification:**
   - `qnx_mcap_info`: native QNX 8.0 MCAP inspector & real IEEE CRC32 chunk verifier (`--verify-crc`).
   - `mcap_qnx_tests`: QNX syspage diagnostics, CRC32 SIMD/HW equivalence, None/LZ4/Zstd roundtrips, crash-truncated recovery, and throughput/ratio benchmarks.
   - `mcap_upstream_unit_tests`: builds upstream `foxglove/mcap`'s own Catch2 test suite (`cpp/test/unit_tests.cpp` — 28 test cases / 1,668 assertions on Linux CI; up to 27 non-Linux cases on QNX since the `/dev/full` test is `#if defined(__linux__)`).

## Building for QNX SDP 8.0 (Linux / WSL2 Host)

### 1. Fetch Pinned Upstream `foxglove/mcap` (+ Catch2 for upstream unit tests)
```bash
./scripts/fetch_mcap.sh
```

### 2. Build & Install via the Official `qnx-ports` Recursive Make Recipe (`x86_64` & `aarch64le`)
```bash
source ~/qnx800/qnxsdp-env.sh

# Stage into a local sysroot without mutating $QNX_TARGET:
make -C ports/mcap install USE_INSTALL_ROOT=true INSTALL_ROOT_nto=/tmp/qnx-mcap-stage JLEVEL=$(nproc)

# Or install directly into $QNX_TARGET:
make -C ports/mcap install JLEVEL=$(nproc)
```

> **Note:** QNX's `qmacros.mk` derives `PROJECT_ROOT` with `$(dir)`, which breaks on paths containing spaces (common on WSL2, e.g. `/mnt/c/Users/First Last/...`). `common.mk` re-resolves `PROJECT_ROOT` with the shell and quotes every path it passes to CMake, so the recipe also builds from such a checkout.

### 3. Build with Full LZ4 + Zstd Compression Enabled
If `liblz4` and `libzstd` are already installed in `$QNX_TARGET/$CPUVARDIR/usr/local` (or `$INSTALL_ROOT/$CPUVARDIR/usr/local`), `make -C ports/mcap install` auto-detects and enables both. To cross-compile static `liblz4` 1.10.0 + `libzstd` 1.5.6 + `qnx-mcap` + `/dev/flightrec` in one step:
```bash
./scripts/build_qnx_compression.sh all
```

### 4. Run Tests on QNX 8.0 Target (QEMU `x86_64` or `aarch64le`)
```bash
scp -P 2222 /tmp/qnx-mcap-stage/x86_64/usr/local/bin/mcap_qnx_tests \
            /tmp/qnx-mcap-stage/x86_64/usr/local/bin/mcap_upstream_unit_tests \
            /tmp/qnx-mcap-stage/x86_64/usr/local/bin/qnx_mcap_info \
            root@127.0.0.1:/tmp/
ssh -p 2222 root@127.0.0.1 '/tmp/mcap_qnx_tests && /tmp/mcap_upstream_unit_tests --reporter compact'
```
