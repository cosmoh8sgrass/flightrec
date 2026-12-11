# `qnx-mcap` — Foxglove MCAP Port & Crash-Safe `/dev/flightrec` Black-Box Recorder for QNX OS 8.0

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![CI](https://github.com/cosmoh8sgrass/qnx/actions/workflows/ci.yml/badge.svg)](https://github.com/cosmoh8sgrass/qnx/actions/workflows/ci.yml)
[![Target](https://img.shields.io/badge/Target-QNX_SDP_8.0_(x86__64_%7C_aarch64le)-00a8e8.svg)](#building-for-qnx-sdp-80)
[![Upstream](https://img.shields.io/badge/Upstream-foxglove%2Fmcap-6f42c1.svg)](https://github.com/foxglove/mcap)

**`qnx-mcap`** brings **[Foxglove MCAP](https://github.com/foxglove/mcap)** — the industry-standard robotics and autonomous-vehicle recording container — natively to **QNX Neutrino RTOS 8.0**, packaged as a `qnx-ports/build-files`-compatible port with **LZ4 + Zstd** compression, an on-target **`qnx_mcap_info`** CRC32 verifier, a real-time crash-safe **`/dev/flightrec` Resource Manager**, live **Foxglove/Lichtblick 3D visualization**, an **AI Post-Mortem Incident Analyzer**, and a hands-on **QNX 8.0 Codelab**.

![QNX 8.0 recording in 3D: ego vehicle clamped to 14.0 m/s during untrusted AI runaway](codelab/qnx8-asan-mcap-flightrec/img/qnx8-3d-envelope-clamp.png)

![Mission Control dashboard replaying QNX 8.0 LZ4 black-box recording](codelab/qnx8-asan-mcap-flightrec/img/mission-control.png)

- **Target OS & Version:** QNX Software Development Platform (**SDP 8.0**), `x86_64` (verified in QEMU/KVM) and `aarch64le` (cross-compiled with ARMv8 CRC32; QEMU ARM64 verifiable)
- **Upstream Reference:** `https://github.com/foxglove/mcap` (pinned commit `9207fbdd4630e3c0681c52ab8a223187a9084ce5`, library v2.2.0 — zero invasive source patches required)
- **Toolchain:** `q++` / `qcc` (`gcc_ntox86_64`, `gcc_ntoaarch64le`, C++17 / `libc++`), CMake 3.16+, QNX recursive Make (`qconfig.mk` / `qtargets.mk`)

---

## Why QNX 8.0 + MCAP?

Physical AI systems run untrusted, non-deterministic AI planners alongside deterministic safety controllers. When an AI planner hallucinates an unsafe velocity command or dies abruptly (AddressSanitizer abort, `SIGSEGV`, or `kill -9`), you need:

1. **Decoupled real-time recording:** Disk I/O, `fsync()`, chunk CRC32, and LZ4/Zstd compression run in a lower-priority `SCHED_FIFO` writer thread (prio 10) behind a pre-allocated ring buffer — keeping filesystem flushes off the `/dev/flightrec` IPC handler (prio 20) and safety controller (prio 24).
2. **Microkernel-guaranteed crash detection:** QNX Neutrino delivers `_PULSE_CODE_DISCONNECT` directly into `/dev/flightrec`'s `io_funcs.close_ocb` the instant a client terminates without calling `DCMD_FLIGHTREC_UNREGISTER_CLIENT`, sealing an `fsync()`-durable `.mcap` snapshot of the rolling pre-fault and post-fault recovery window.
3. **Instant robotics/AV visualization & AI root-cause triage:** Every `.mcap` file opens straight into **Foxglove Studio / Lichtblick** (3D vehicle, `/tf`, velocity vector, plots, logs) and feeds our **AI Post-Mortem Analyzer**.

---

## Repository Layout

```text
├── ports/mcap/                   # Official qnx-ports/build-files-compatible port of foxglove/mcap
│   ├── Makefile, common.mk       # QNX recursive Make build/install recipe (x86_64 & aarch64le)
│   ├── qnx.nto.toolchain.cmake   # QNX SDP 8.0 CMake cross-compilation toolchain
│   ├── CMakeLists.txt, mcap.pc.in# Relocatable mcap::mcap CMake package & pkg-config (auto LZ4/Zstd + ARMv8 CRC32)
│   ├── tools/qnx_mcap_info.cpp   # Native QNX 8.0 MCAP inspector & real IEEE CRC32 chunk verifier
│   └── tests/mcap_qnx_tests.cpp  # CRC32, None/LZ4/Zstd roundtrips, crash recovery & ratio benchmarks
├── flightrec/                    # QNX 8.0 /dev/flightrec Black-Box Flight Recorder
│   ├── include/flightrec/        # protocol.h (__DIOT/__DIOF devctls), ring_buffer.hpp, client.hpp, Foxglove schemas
│   ├── daemon/resmgr_qnx.cpp     # Native QNX 8.0 Resource Manager (/dev/flightrec + ClockCycles() handler timing)
│   ├── daemon/mcap_sink.cpp      # DurableFileWriter (fsync), pre/post-trigger black-box window, live TCP mirror
│   ├── ctl/flightrec_ctl.cpp     # CLI utility (`status`, `watch`, `seal`, `fault`) via native devctl()
│   ├── sim/                      # Multi-process demo: veh_ctrl (Simplex + /tf + 3D), perception_sim, ai_planner (SIGSEGV & ASan modes)
│   └── qnx/                      # Reference flightrec.secpol, secpol_verify.cpp, flightrec.build
├── host/                         # Zero-dependency Python 3 host tooling
│   ├── mcap_reader_pure.py       # Pure-Python MCAP v0 reader & CRC32 verifier (LZ4/Zstd lib + CLI fallback)
│   ├── foxglove_bridge.py        # Official foxglove.websocket.v1 server + interactive HTTP API
│   ├── llm_planner.py            # Interactive Gemini/OpenAI/Anthropic -> QNX veh_ctrl UDP planner
│   ├── ai_postmortem.py          # AI Post-Mortem Incident Analyzer (JSON + Markdown + Gemini/OpenAI/Anthropic)
│   ├── foxglove_studio_layout.json # Ready-to-import 4-panel Foxglove/Lichtblick 3D + Plot + State + RosOut layout
│   ├── dashboard/index.html      # Interactive Mission Control, AI Prompt Deck & Post-Mortem Replay UI
│   └── tests/                    # Automated MCAP integrity, WebSocket, 3D schema & LLM planner tests (7/7)
├── codelab/                      # Official qnx.github.io/codelabs-format tutorial
│   └── qnx8-asan-mcap-flightrec/ # Hands-on codelab + buggy_sensor.cpp (ASan/UBSan/librcheck) + verified screenshots
├── scripts/                      # Fetch, QNX LZ4/Zstd build, QEMU launch, deploy, Phase-2/4 verification & local demo
└── docs/                         # ARCHITECTURE.md, QNX_DEPLOY_GUIDE.md, DEVPOST_SUBMISSION.md, UPSTREAM_PR_DRAFT.md
```

---

## Evidence of QNX 8.0 Usage (Reviewer Verification Map)

| QNX 8.0 Mechanism | File & Exact Symbols |
| :--- | :--- |
| **QNX Resource Manager** | `flightrec/daemon/resmgr_qnx.cpp` — `dispatch_create_channel`, `resmgr_attach("/dev/flightrec")`, `iofunc_func_init`, `iofunc_attr_init`, `IOFUNC_OCB_T`, `iofunc_funcs_t` (`flightrec_ocb_calloc`/`free`), `resmgr_msgread`, `SETIOV` |
| **Typed `devctl()` IPC** | `flightrec/include/flightrec/protocol.h` — 8 commands using `__DIOT`, `__DIOF`, `__DIOTF`, `__DION` (`DCMD_FLIGHTREC_*`) |
| **Kernel Crash Detection** | `flightrec/daemon/resmgr_qnx.cpp` — `flightrec_close_ocb` triggered by Neutrino `_PULSE_CODE_DISCONNECT` when a client dies (`ASan` abort / `SIGSEGV` / `kill -9`) without `DCMD_FLIGHTREC_UNREGISTER_CLIENT` |
| **Deterministic Watchdog Pulse** | `flightrec/daemon/resmgr_qnx.cpp` — `pulse_attach`, `message_connect`, `SIGEV_PULSE_INIT`, `timer_create(CLOCK_MONOTONIC)` (100 ms periodic pulse) |
| **Real-Time Scheduling & Syspage** | `flightrec/daemon/resmgr_qnx.cpp`, `mcap_sink.cpp`, `veh_ctrl.cpp` — `pthread_setschedparam(SCHED_FIFO)`, `ClockCycles()`, `SYSPAGE_ENTRY(qtime)->cycles_per_sec`, `_syspage_ptr->num_cpu` |
| **QNX Port Packaging & ARMv8 CRC32** | `ports/mcap/common.mk`, `ports/mcap/CMakeLists.txt`, `ports/mcap/qnx.nto.toolchain.cmake` — `qconfig.mk`/`qtargets.mk`, relocatable `mcap::mcap` export + `mcap.pc`, opt-out `-march=armv8-a+crc` enabling upstream `__ARM_FEATURE_CRC32` on `aarch64le` (SDP 8.0 `<aarch64/syspage.h>` exposes no runtime `CRC32` flag) |
| **Security Policy & Buildfile (Reference)** | `flightrec/qnx/flightrec.secpol` (verified with `secpolcompile` → `secpol.bin`), `flightrec/qnx/secpol_verify.cpp`, `flightrec/qnx/flightrec.build` (`mkifs` reference snippet) |

---

## Building for QNX SDP 8.0

### Prerequisites
- Linux host (Ubuntu 22.04/24.04, Debian, or Windows 11 WSL2) with **QNX SDP 8.0** installed via QNX Software Center (`QNX Everywhere` free non-commercial license).
- QEMU (`qemu-system-x86_64`, optionally `qemu-system-aarch64` for ARM64 verification).

### 1. Cross-Compile `ports/mcap` and `/dev/flightrec` for QNX 8.0 (with LZ4 + Zstd)
```bash
source ~/qnx800/qnxsdp-env.sh

# Build static liblz4 + libzstd + qnx-mcap + /dev/flightrec + upstream Catch2 tests
# for QNX 8.0 x86_64 (or pass `aarch64le` or `all`):
./scripts/build_qnx_compression.sh x86_64
```
To test the standalone `qnx-ports/build-files` recursive Make install recipe directly:
```bash
./scripts/fetch_mcap.sh
make -C ports/mcap install USE_INSTALL_ROOT=true INSTALL_ROOT_nto=/tmp/qnx-mcap-stage JLEVEL=$(nproc)
```

### 2. Boot QNX 8.0 in QEMU (KVM-Accelerated on WSL2 / Linux)
```bash
mkdir -p ~/qnx-qemu && cd ~/qnx-qemu
[ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519
mkqnximage --type=qemu --arch=x86_64 --ssh-ident="$HOME/.ssh/id_ed25519.pub" --build

# Launch with localhost SSH (2222), Foxglove mirror (9876), and planner UDP (15555):
./scripts/run_qemu_qnx.sh ~/qnx-qemu
```

### 3. Deploy, Run Live Crash Demo & Verify on QNX 8.0
```bash
# Automated LZ4 crash demo, on-target qnx_mcap_info --verify-crc, and AI post-mortem:
FLIGHTREC_COMPRESSION=lz4 ./scripts/deploy_and_demo_qnx.sh

# Full verification sweep (recipe install, upstream Catch2 tests, live ASan ai_planner -> /dev/flightrec, LZ4+Zstd demo):
./scripts/verify_qnx_phase4.sh
```

### 4. View in Foxglove Studio / Lichtblick 3D & Mission Control Dashboard
```bash
# Live from QNX QEMU (tcp://127.0.0.1:9876) -> Foxglove WebSocket (ws://127.0.0.1:8765):
python3 host/foxglove_bridge.py --qnx-host 127.0.0.1 --qnx-port 9876

# Or replay any sealed .mcap + serve the Mission Control dashboard (http://127.0.0.1:8080):
python3 host/foxglove_bridge.py \
  --replay "$(ls -t recordings/qnx8-run/flightrec_live_*.mcap | head -n 1)" \
  --report-json recordings/qnx8-run/report.json
```
Open **Foxglove Studio** or **[Lichtblick](https://github.com/lichtblick-suite/lichtblick)** → *Layouts → Import from file* → [`host/foxglove_studio_layout.json`](host/foxglove_studio_layout.json) → *Open Connection → Foxglove WebSocket* → `ws://127.0.0.1:8765`, or visit `http://127.0.0.1:8080`.

---

## Verification & Current Test Status

To run the full local Linux/CI verification suite in one command:
```bash
./scripts/run_local_demo.sh
```

| Component | Verified On | Notes |
| :--- | :--- | :--- |
| GitHub Actions CI (`.github/workflows/ci.yml`) | Ubuntu 24.04 (`g++ -std=c++17`) | LZ4+Zstd build, relocatable CMake/pkg-config install check, `mcap_qnx_tests` (8/8), upstream `unit_tests.cpp` (28 cases / 1,668 assertions on Linux), live ASan-killed `ai_planner_asan` + `qnx_mcap_info --verify-crc`, Python tests (7/7), codelab ASan+UBSan |
| Codelab frontmatter & schema | QNX `codelab-meta.js` | 0 warnings, `status: published` valid |
| Native QNX SDP 8.0 cross-compile (`q++` gcc 12.2.0, `resmgr_qnx.cpp`) | **QNX SDP 8.0** (`com.qnx.qnx800` 8.0.0.00141) | All 8+ binaries build cleanly with 0 errors |
| `liblz4` 1.10.0 + `libzstd` 1.5.6 + `qnx-mcap` (`./scripts/build_qnx_compression.sh all`) | **QNX SDP 8.0**, `x86_64` **and** `aarch64le` | Cross-compiled for both architectures (`aarch64le` enables `-march=armv8-a+crc` opt-out) |
| `secpolcompile flightrec.secpol` | **QNX SDP 8.0** | Compiles cleanly → `secpol.bin` |
| `mcap_qnx_tests` on target | **QNX OS 8.0 `x86_64` in QEMU/KVM** | 8/8 pass · LZ4 3,244,983 msg/s at 8.11× · Zstd 1,817,771 msg/s at 12.11× · uncompressed 288,291 msg/s (20k × 277 B) |
| `/dev/flightrec` crash-isolation demo on target (`--compression lz4`) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | `_PULSE_CODE_DISCONNECT` crash detected · 3 snapshots sealed · 674/674 msgs written, 0 ring drops · handler+enqueue latency p50 8.41 µs, p99 461.26 µs (`ClockCycles()`) |
| `qnx_mcap_info --verify-crc` on target | **QNX OS 8.0 `x86_64` in QEMU/KVM** | 11 chunks, 674 messages, 8 channels (incl. `/tf`), 0 CRC errors → PASS |
| AI post-mortem of QNX recording | Linux / WSL2 | `SAFE_CONTAINED` · lz4 10.15× · time to safe stop 2.146 s · 0 CRC errors |
| Codelab ASan + UBSan (`-fsanitize=address,undefined -lasan -lubsan`, `on -ad`) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | ASan catches 21-byte `heap-buffer-overflow` into 20-byte struct; UBSan catches signed overflow; clean control run exits 0 |
| Codelab no-runtime fallbacks (UBSan trap, QNX `librcheck`) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | Trap → `SIGILL` (exit 132) · `librcheck` aborts in `memcpy` (exit 134), control run exits 0 |
| `secpol_verify` (unconfined diagnostic run) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | Legitimate `/dev/flightrec` access allowed; denial checks report `WARN` as expected without boot-time `secpolpush` + `on -T ai_planner_t` |
| Foxglove 4-panel layout (`host/foxglove_studio_layout.json`) | Lichtblick 1.31 (file + live WebSocket) | 3D, Plot, State Transitions, and RosOut panels render the QNX recording |
| Mission Control dashboard (`http://127.0.0.1:8080`) | Chromium | Shows `SAFE_CONTAINED`, Mode Strip, AI Prompt Deck, and *Export Report (.md)* |
| `make -C ports/mcap install` / `uninstall` (`./scripts/verify_qnx_phase4.sh`) | **QNX SDP 8.0**, `x86_64` **and** `aarch64le` | Installs into a clean `INSTALL_ROOT` with LZ4 + Zstd auto-detected; `mcap.pc` carries `-L${libdir} -llz4 -lzstd` (plus `-march=armv8-a+crc` on `aarch64le`); no staging path leaks into `mcapTargets.cmake`; `uninstall` removes every installed file. Also builds from a checkout path containing spaces |
| Upstream `foxglove/mcap` Catch2 suite (`mcap_upstream_unit_tests`) on target | **QNX OS 8.0 `x86_64` in QEMU/KVM** | 26 of 27 non-Linux test cases pass (1,658 assertions). The 27th writes a sparse file past 2 GiB and fails in the QEMU guest (the file reads back as 0 bytes); the script reruns the suite without it |
| Live ASan → `/dev/flightrec` (`on -ad ai_planner_asan --fault-mode sequence-asan`) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | ASan aborts `ai_planner_asan` on a 21-byte write into a 20-byte object → `_PULSE_CODE_DISCONNECT` → 3 LZ4 snapshots sealed · 674/674 msgs, 0 ring drops · `qnx_mcap_info --verify-crc` 11 chunks, 0 errors · post-mortem `SAFE_CONTAINED`, lz4 10.05× |
| `mcap_qnx_tests` + upstream suite natively on ARM64 (`./scripts/verify_qnx_aarch64_qemu.sh`) | **QNX OS 8.0 `aarch64le` in `qemu-system-aarch64`** (`virt-4.2`, Cortex-A57, emulated) | `HW CRC32: ARMv8 FEAT_CRC32 enabled`; 8/8 `mcap_qnx_tests` incl. LZ4 8.10× and Zstd 12.11× roundtrips; upstream suite 26 of 27 (same >2 GiB sparse-file case). Throughput under full-system emulation is not meaningful |

### Native QNX OS 8.0 Run Excerpt (`./scripts/verify_qnx_phase2.sh`, Dec 10, 2026)

```text
$ uname -a
QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64

$ /tmp/qnx_mcap/mcap_qnx_tests
OS          : QNX Neutrino RTOS (8.0)
CPUs        : 4
Cycles/sec  : 3687091103
Arch        : x86_64
LZ4         : enabled
Zstd        : enabled
[PASS] CRC32 IEEE & SIMD/HW Equivalence
[PASS] Roundtrip (Uncompressed + Metadata + Attachment + CRC)
[PASS] Roundtrip (LZ4 Compressed Chunks)
[PASS] Roundtrip (Zstd Compressed Chunks)
[PASS] Crash-Truncated File Linear Recovery
  [BENCH:none] 20000 x 277B msgs in 69.3743 ms (288291 msg/s, 76.1573 MB/s, file=6332 KiB, ratio=0.854408x)
[PASS] MCAP Write Throughput Benchmark (None)
  [BENCH:lz4] 20000 x 277B msgs in 6.16336 ms (3244983 msg/s, 857.22 MB/s, file=667 KiB, ratio=8.10999x)
[PASS] MCAP Write Throughput & Ratio Benchmark (LZ4)
  [BENCH:zstd] 20000 x 277B msgs in 11.0025 ms (1817771 msg/s, 480.197 MB/s, file=446 KiB, ratio=12.1114x)
[PASS] MCAP Write Throughput & Ratio Benchmark (Zstd)
Summary: 8 passed, 0 failed.

$ flightrec_ctl status            # after the ai_planner crash sequence, --compression lz4
Messages ingested : 674
Messages written  : 674
Bytes written     : 76996
Ring drops        : 0
IPC latency (us)  : p50=8.41 | p99=461.26 | max=1148.10
Crashed clients   : 1
Fault events      : 3
Snapshots sealed  : 3

$ qnx_mcap_info --verify-crc /tmp/qnx_recordings/flightrec_live_1796917613.mcap
Library     : qnx-mcap/1.0 (QNX OS 8.0)
Duration    : 6.891 s
Messages    : 674
Chunks      : 11
Channels    : 8 | Schemas: 7 | Metadata: 1 | Attachments: 0
CRC32 Verification: 11 chunks CRC-verified, 674 messages decoded, 0 errors -> PASS

$ on -ad ./buggy_sensor_asan      # codelab step 2, linked with -lasan -lubsan
==1126421==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ae00b94 ...
WRITE of size 21 at 0x00000ae00b94 thread T0
0x00000ae00b94 is located 0 bytes to the right of 20-byte region [0x00000ae00b80,0x00000ae00b94)
```

> **Note on QEMU benchmark numbers:** Uncompressed writes flush **6,332 KiB** to QEMU's emulated IDE disk (vs **667 KiB** with LZ4 and **446 KiB** with Zstd), so LZ4/Zstd cut virtual disk I/O by ~10–14× and finish faster than uncompressed writes on QEMU. The `0.85×` ratio on uncompressed MCAP reflects per-message MCAP framing headers, chunk indexes, and summary records relative to raw 277-byte payloads. Absolute QEMU throughput varies between runs (a second sweep the same day measured LZ4 1,959,015 msg/s at 8.11×, Zstd 1,038,711 msg/s at 12.11×, uncompressed 112,364 msg/s, and handler latency p50 9.28 µs / p99 635.17 µs), while compression ratios are deterministic.

### Phase-4 Run Excerpt (`./scripts/verify_qnx_phase4.sh` and `./scripts/verify_qnx_aarch64_qemu.sh`, Dec 11, 2026)

```text
# Upstream foxglove/mcap Catch2 suite on QNX OS 8.0 x86_64
unit_tests.cpp:2335: failed: reader.size() == (1LL << 31LL) + 1 for: 0 == 2147483649 (0x80000001)
Failed 1 test case, failed 1 assertion.
[WARN] Full upstream run failed (...); retrying excluding >2GiB test...
Passed all 26 test cases with 1658 assertions.

# Live: ASan kills ai_planner_asan -> kernel disconnect -> /dev/flightrec seals the black box
[ai_planner] Sequence phase 3: triggering intentional heap-buffer-overflow (ASan)!
==1179673==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ad00b04 ...
WRITE of size 21 at 0x00000ad00b04 thread T0
0x00000ad00b04 is located 0 bytes to the right of 20-byte region [0x00000ad00af0,0x00000ad00b04)
[flightrec] CRASH DETECTED: Unexpected kernel disconnect from 'ai_planner' (pid=1179673) without graceful unregister (crash/kill -9)
[flightrec] Sealed crash-safe MCAP snapshot (471 records, 60810 bytes): /tmp/qnx_recordings_asan/incident_001_fault_veh_ctrl.mcap
[flightrec] Sealed crash-safe MCAP snapshot (609 records, 80673 bytes): /tmp/qnx_recordings_asan/incident_002_crash_ai_planner.mcap
[flightrec] Sealed crash-safe MCAP snapshot (636 records, 82906 bytes): /tmp/qnx_recordings_asan/incident_003_fault_veh_ctrl.mcap
Messages ingested : 674
Messages written  : 674
Ring drops        : 0
IPC latency (us)  : p50=7.67 | p99=194.54 | max=491.14
CRC32 Verification: 11 chunks CRC-verified, 674 messages decoded, 0 errors -> PASS

# Native QNX OS 8.0 aarch64le in qemu-system-aarch64
QNX noname 8.0.0 2026/10/30-09:09:47EDT QEMU_virt aarch64le
Arch        : aarch64le
HW CRC32    : ARMv8 FEAT_CRC32 enabled (-march=armv8-a+crc)
LZ4         : enabled
Zstd        : enabled
[PASS] CRC32 IEEE & SIMD/HW Equivalence
[PASS] Roundtrip (LZ4 Compressed Chunks)
[PASS] Roundtrip (Zstd Compressed Chunks)
Summary: 8 passed, 0 failed.
Passed all 26 test cases with 1658 assertions.
```

The aarch64le image needs two SDP packages beyond the x86_64 setup: `com.qnx.qnx800.target.qemuvirt` (`startup-qemu-virt`) and `com.qnx.qnx800.target.driver.virtio.devb` (`devb-virtio`); without the second, `mkqnximage` still succeeds but the guest cannot mount its disk.

---

## Codelab

See [`codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md`](codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md) for our official `qnx.github.io/codelabs`-format tutorial on **AddressSanitizer (`-fsanitize=address`)**, **UBSan**, **QNX `librcheck`**, **`_PULSE_CODE_DISCONNECT` crash detection**, and **Foxglove MCAP** black-box recording on QNX OS 8.0 in QEMU.

## License

Apache License 2.0 — see [LICENSE](LICENSE). Upstream `foxglove/mcap` is licensed under Apache-2.0 (`https://github.com/foxglove/mcap`).
