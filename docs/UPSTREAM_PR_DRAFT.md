# Upstream PR Drafts

## 1. Upstream PR to `qnx-ports/build-files` (`https://github.com/qnx-ports/build-files`)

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

**Testing (fill in before opening the PR):**

- Done on QNX 8.0 earlier, with LZ4/Zstd built as static libraries by this repository's scripts: `make -C ports/mcap install` and `uninstall` for `x86_64` and `aarch64le`; `mcap_qnx_tests` 8/8 on QNX 8.0 `x86_64` (QEMU/KVM) and `aarch64le` (`qemu-system-aarch64`); upstream `unit_tests.cpp` 26 of 27 non-Linux cases on both, the 27th needing a >2 GiB sparse file the QEMU disk cannot hold.
- Done on a Linux host: `ports/mcap/tests/test_dep_layouts.sh` passes for the build-files and static layouts in both install modes (it failed for build-files zstd in a staging area before the `common.mk` fix).
- Not done yet: the build with LZ4/Zstd from `ports/lz4` and `ports/zstd` on a real SDP, and running those binaries with the shared libraries on a target. Run `./scripts/verify_qnx_buildfiles_layout.sh` with QNX SDP 8.0 sourced and the `x86_64` QEMU target up, and paste its result here.

---

## 2. Upstream PR to `qnx/codelabs` (`https://github.com/qnx/codelabs`)

**Title:** `codelabs: add QNX 8.0 ASan, UBSan, _PULSE_CODE_DISCONNECT & Foxglove MCAP tutorial`

**Summary:**
Adds `codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md` (plus `buggy_sensor.cpp`, `Makefile`, and verified QNX 8.0 screenshots in `img/`), validated with `qnx/codelabs`'s `lib/codelab-meta.js` (0 warnings):

- Documents the real QNX SDP 8.0 target requirements for AddressSanitizer & UBSan (`com.qnx.qnx800.target.tools.cpp`, explicit `-lasan -lubsan`, launching with `on -ad` because QNX ASan refuses ASLR, and resolving frames with `ntox86_64-addr2line`).
- Covers two runtime-free alternatives available in every SDP 8.0: `-fsanitize-undefined-trap-on-error` and QNX's `librcheck`.
- Connects an ASan-instrumented process (`ai_planner_asan`) directly to a native QNX 8.0 `/dev/flightrec` resource manager so a real heap-buffer-overflow triggers `_PULSE_CODE_DISCONNECT` → `io_funcs.close_ocb` and seals an LZ4-compressed, CRC32-verified `.mcap` black-box recording viewable in 3D.
