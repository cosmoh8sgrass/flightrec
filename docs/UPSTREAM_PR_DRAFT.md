# Upstream PRs

Both were opened on Dec 14, 2026. This file keeps the text they were opened with and the steps used.

## 1. Upstream PR to `qnx-ports/build-files` (`https://github.com/qnx-ports/build-files`)

**Opened:** https://github.com/qnx-ports/build-files/pull/383

**Title:** `mcap: add port for the foxglove/mcap C++ library (QNX 8.0)`

The title must contain `mcap`: the workflow's `if:` guard only runs on pull requests whose title does, like the other ports' workflows.

**What goes in the PR:**

- `ports/mcap/` from this repository, unchanged: `Makefile`, `common.mk`, `qnx.nto.toolchain.cmake`, `nto-x86_64-o/Makefile`, `nto-aarch64-le/Makefile`, `CMakeLists.txt`, `mcap.pc.in`, `mcapConfig.cmake.in`, `README.md`, `tests/` and `tools/`.
- `.github/workflows/mcap.yml`, copied from `docs/upstream/build-files/.github/workflows/mcap.yml`. It follows `lz4.yml` and `zstd.yml`: it checks out lz4 `v1.10.0`, zstd at the same commit `zstd.yml` uses (`794ea1b0`, tag `v1.5.6`) and mcap at `9207fbdd`, then builds `ports/lz4`, `ports/zstd` and `ports/mcap` with QNX 8.0 and checks that `mcap.pc` links `-llz4 -lzstd` for both architectures. The matrix is QNX 8.0 only, because the port has not been built or run on 7.1.

**Copy and commit steps** (from a checkout of this repository, with a fork of `qnx-ports/build-files`):

```bash
QNX_MCAP_REPO="$(pwd)"
git clone https://github.com/<your-github-user>/build-files.git /tmp/build-files-pr
cd /tmp/build-files-pr
git remote add upstream https://github.com/qnx-ports/build-files.git
git fetch upstream main
git checkout -b add-mcap-port upstream/main

rsync -a --exclude='nto-*/build' "${QNX_MCAP_REPO}/ports/mcap/" ports/mcap/
cp "${QNX_MCAP_REPO}/docs/upstream/build-files/.github/workflows/mcap.yml" .github/workflows/mcap.yml

git status --short          # expect only ports/mcap/ and .github/workflows/mcap.yml
git add ports/mcap .github/workflows/mcap.yml
git commit -m "mcap: add port for the foxglove/mcap C++ library"
git push -u origin add-mcap-port
# Then open the PR from <your-github-user>:add-mcap-port to qnx-ports/build-files:main.
```

**Summary (PR description):**

Adds `ports/mcap` for the C++ library of [foxglove/mcap](https://github.com/foxglove/mcap) (commit `9207fbdd4630e3c0681c52ab8a223187a9084ce5`, library version 2.2.0), built for QNX 8.0 `x86_64` and `aarch64le`.

- Upstream mcap builds with `q++ -std=c++17 -D_QNX_SOURCE` without source patches. The library is header-only; the port installs the headers, a relocatable CMake package (`mcap::mcap`) and `mcap.pc`.
- LZ4 and Zstd compression come from the existing `ports/lz4` and `ports/zstd`; build those first. The port finds them in `$QNX_TARGET` or in a `USE_INSTALL_ROOT` staging area. zstd's port installs its headers to `<install-root>/usr/local/include` (no architecture folder), so `common.mk` adds `$(INSTALL_ROOT)` to `CMAKE_FIND_ROOT_PATH`. When a library is missing the CMake log says so and mcap is built without that codec.
- On `aarch64le` the port adds `-march=armv8-a+crc` so upstream uses the ARMv8 CRC32 instructions; `MCAP_ARM64_CRC32=OFF` turns this off.
- Installs two test programs, `mcap_qnx_tests` and `qnx_mcap_info`, and optionally upstream's `cpp/test/unit_tests.cpp` as `mcap_upstream_unit_tests` when the Catch2 v2 header is placed next to the mcap clone (the `ports/Catch2` port is v3, which upstream mcap's tests do not use). The lz4 and zstd ports build shared libraries, so the README copies `liblz4.so.1` and `libzstd.so.1` to the target with the tests.
- `ports/mcap/tests/test_dep_layouts.sh` checks on a Linux host without an SDP that the port finds LZ4 and Zstd when they come from `ports/lz4` and `ports/zstd`, with and without a staging area.

**Testing:**

- With this repository's `ports/lz4` and `ports/zstd` (Dec 11, 2026, QNX SDP 8.0, `./scripts/verify_qnx_buildfiles_layout.sh` against build-files `main`, lz4 `v1.10.0`, zstd `v1.5.6`): `ports/lz4`, `ports/zstd` and `ports/mcap` install into one `USE_INSTALL_ROOT` staging area for `x86_64` and `aarch64le`. The mcap CMake log shows `LZ4 compression ENABLED (<stage>/<arch>/usr/local/lib/liblz4.so)` and `Zstd compression ENABLED (<stage>/<arch>/usr/local/lib/libzstd.so)` for both architectures, plus `QNX ARMv8 hardware CRC32 ENABLED` on `aarch64le`; `mcap.pc` has `Libs: -L${libdir} -llz4 -lzstd`; no staging path in `mcapTargets.cmake`; `mcap_qnx_tests` has `NEEDED liblz4.so.1` and `libzstd.so.1`. As expected, zstd's port put `zstd.h` and `zstd_errors.h` in `<stage>/usr/local/include` (no architecture folder) and its libraries in `<stage>/x86_64/usr/local/lib` and `<stage>/aarch64le/usr/local/lib`; lz4 put both under `<stage>/<arch>/usr/local`.
- On QNX OS 8.0 `x86_64` (QEMU/KVM), with `liblz4.so.1` and `libzstd.so.1` from those ports next to the binaries: `mcap_qnx_tests` 8/8 (`LZ4 : enabled`, `Zstd : enabled`; LZ4 8.11×, Zstd 12.11×); upstream `unit_tests.cpp` 26 of 27 non-Linux cases, 1,658 assertions.
- On QNX OS 8.0 `aarch64le` (`qemu-system-aarch64`, Cortex-A57), the same way: `HW CRC32 : ARMv8 FEAT_CRC32 enabled`, `mcap_qnx_tests` 8/8 (LZ4 8.11×, Zstd 12.11×); upstream `unit_tests.cpp` 26 of 27, 1,658 assertions.
- Earlier, with LZ4/Zstd built as static libraries by this repository's scripts: `make -C ports/mcap install` and `uninstall` for `x86_64` and `aarch64le`; `mcap_qnx_tests` 8/8 on QNX 8.0 `x86_64` (QEMU/KVM) and `aarch64le` (`qemu-system-aarch64`); upstream `unit_tests.cpp` 26 of 27 on both.
- The 27th upstream case writes a 2 GiB sparse file through `tmpfile()`. On the `mkqnximage` QEMU image `/tmp` is a 64 MB qnx6 partition, where the flush fails with `ENOSPC`; with `/tmp` pointed at `/dev/shmem` all 27 pass (1,666 assertions). This is a limit of the test image, not of the port.
- On a Linux host: `ports/mcap/tests/test_dep_layouts.sh` passes for the build-files and static layouts in both install modes (it failed for build-files zstd in a staging area before the `common.mk` fix).

---

## 2. Upstream PR to `qnx/codelabs` (`https://github.com/qnx/codelabs`)

**Opened:** https://github.com/qnx/codelabs/pull/156

**Title:** `codelabs: add QNX 8.0 ASan, UBSan, _PULSE_CODE_DISCONNECT & Foxglove MCAP tutorial`

**Summary:**
Adds `markdown/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md` and its three QNX 8.0 screenshots beside it, which is how `qnx/codelabs` lays out a codelab (only the `markdown` folder is touched; image links lose their `img/` prefix). `buggy_sensor.cpp` and its `Makefile` stay in this repository, which the codelab clones in its first step. The metadata passes `qnx/codelabs`'s `lib/codelab-meta.js` with 0 warnings; the page was not rendered with `claat`.

- Documents the real QNX SDP 8.0 target requirements for AddressSanitizer & UBSan (`com.qnx.qnx800.target.tools.cpp`, explicit `-lasan -lubsan`, launching with `on -ad` because QNX ASan refuses ASLR, and resolving frames with `ntox86_64-addr2line`).
- Covers two runtime-free alternatives available in every SDP 8.0: `-fsanitize-undefined-trap-on-error` and QNX's `librcheck`.
- Connects an ASan-instrumented process (`ai_planner_asan`) directly to a native QNX 8.0 `/dev/flightrec` resource manager so a real heap-buffer-overflow triggers `_PULSE_CODE_DISCONNECT` → `io_funcs.close_ocb` and seals an LZ4-compressed, CRC32-verified `.mcap` black-box recording viewable in 3D.
