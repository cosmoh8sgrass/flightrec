# Foxglove MCAP — QNX OS 8.0 Port (`ports/mcap`)

Official-format `qnx-ports` build recipe, QNX 8.0 portability patches, CMake/pkg-config packaging, and validation suite for **[foxglove/mcap](https://github.com/foxglove/mcap)** (C++17 library).

- **Upstream Repository:** `https://github.com/foxglove/mcap`
- **Pinned Upstream Commit:** `9207fbdd4630e3c0681c52ab8a223187a9084ce5`
- **Target OS:** QNX Software Development Platform (SDP) **8.0** (`x86_64` QEMU & `aarch64le` Raspberry Pi 5 / ARM64)
- **Toolchain:** `q++` (`gcc_ntox86_64`, `gcc_ntoaarch64le`, C++17 / `libc++`)

## What the QNX 8.0 Patch Fixes (`patches/0001-qnx8-aarch64-crc32.patch`)

1. **AArch64 Hardware CRC32 Syspage Integration (`cpp/mcap/include/mcap/crc32.hpp`):** Upstream `cpuSupportsArmCrc()` only checked Linux `getauxval(AT_HWCAP)` and macOS, falling back to software CRC32 on QNX ARM64 targets. Our patch includes `<sys/syspage.h>` and checks `SYSPAGE_ENTRY(cpuinfo)->flags & AARCH64_CPU_FLAG_CRC32` when `AARCH64_CPU_FLAG_CRC32` is exposed by the target SDP headers, while preserving compile-time activation via `-march=armv8.1-a` (`__ARM_FEATURE_CRC32`) on boards such as Raspberry Pi 5.
2. **First-Class QNX Build & Packaging:** Exports `mcap::mcap` CMake targets (`mcapConfig.cmake`, version `2.2.0` matching upstream `MCAP_LIBRARY_VERSION`) and `mcap.pc` pkg-config metadata, with automatic detection of `qnx-ports` `liblz4` and `libzstd` in `$QNX_TARGET/$CPUVARDIR/usr/local` (falling back cleanly to zero-dependency `MCAP_COMPRESSION_NO_LZ4` / `MCAP_COMPRESSION_NO_ZSTD` if not installed).

## Building for QNX SDP 8.0 (Ubuntu / WSL2 Linux Host)

### 1. Fetch & Patch Upstream `foxglove/mcap`
```bash
./scripts/fetch_mcap.sh
```

### 2. (Optional) Build Compression Dependencies via `qnx-ports/build-files`
If you want LZ4 and Zstd chunk compression enabled on QNX 8.0:
```bash
source ~/qnx800/qnxsdp-env.sh
git clone https://github.com/qnx-ports/build-files.git ~/qnx-ports-build-files
git clone https://github.com/lz4/lz4.git ~/lz4
git clone https://github.com/facebook/zstd.git ~/zstd
QNX_PROJECT_ROOT=~/lz4  make -C ~/qnx-ports-build-files/ports/lz4  install JLEVEL=$(nproc)
QNX_PROJECT_ROOT=~/zstd make -C ~/qnx-ports-build-files/ports/zstd install JLEVEL=$(nproc)
```
*(If skipped, `ports/mcap` automatically detects their absence and builds header-only with uncompressed chunks.)*

### 3. Build & Install `ports/mcap` for QNX 8.0 (`x86_64` and `aarch64le`)
```bash
source ~/qnx800/qnxsdp-env.sh
make -C ports/mcap install JLEVEL=$(nproc)
```
Or stage into a custom directory without modifying `$QNX_TARGET`:
```bash
make -C ports/mcap install USE_INSTALL_ROOT=true INSTALL_ROOT_nto=/tmp/qnx-staging JLEVEL=$(nproc)
```

### 4. Run Tests on QNX 8.0 Target (QEMU `x86_64` or Raspberry Pi 5 `aarch64le`)
```bash
scp -P 2222 $QNX_TARGET/x86_64/usr/local/bin/mcap_qnx_tests qnxuser@127.0.0.1:/tmp/
ssh -p 2222 qnxuser@127.0.0.1 /tmp/mcap_qnx_tests
```
