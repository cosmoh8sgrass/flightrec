# `qnx-mcap` — Foxglove MCAP Port & Crash-Safe `/dev/flightrec` Black-Box Recorder for QNX OS 8.0

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![CI](https://github.com/cosmoh8sgrass/qnx/actions/workflows/ci.yml/badge.svg)](https://github.com/cosmoh8sgrass/qnx/actions/workflows/ci.yml)
[![Target](https://img.shields.io/badge/Target-QNX_SDP_8.0_(x86__64_%7C_aarch64le)-00a8e8.svg)](#building-for-qnx-sdp-80)
[![Upstream](https://img.shields.io/badge/Upstream-foxglove%2Fmcap-6f42c1.svg)](https://github.com/foxglove/mcap)

**`qnx-mcap`** brings **[Foxglove MCAP](https://github.com/foxglove/mcap)** — the industry-standard robotics and autonomous-vehicle recording container — natively to **QNX Neutrino RTOS 8.0**, paired with a real-time, crash-safe **`/dev/flightrec` Resource Manager**, live **Foxglove Studio 3D bridge**, **AI Post-Mortem Incident Analyzer**, and an official-format **QNX 8.0 Codelab**.

- **Hackathon Category:** Open-Source Contribution & Ports *(new repository referencing upstream `https://github.com/foxglove/mcap` by URL, not a fork)*
- **Target OS & Version:** QNX Software Development Platform (**SDP 8.0**), `x86_64` (QEMU) and `aarch64le` (Raspberry Pi 5 / ARM64)
- **Toolchain:** `q++` / `qcc` (`gcc_ntox86_64`, `gcc_ntoaarch64le`, C++17), CMake 3.16+, QNX recursive Make (`qconfig.mk` / `qtargets.mk`)

---

## Why QNX 8.0 + MCAP?

Physical AI systems run untrusted, non-deterministic AI planners alongside deterministic safety controllers. When an AI planner hallucinates an unsafe command or dies abruptly (`SIGSEGV` / `kill -9`), you need:

1. **Zero interference with real-time control:** Disk I/O, chunk CRC32, and compression run in a lower-priority `SCHED_FIFO` writer thread behind a pre-allocated ring buffer — never blocking high-priority IPC or control loops.
2. **Microkernel-guaranteed crash detection:** QNX Neutrino delivers `_PULSE_CODE_DISCONNECT` directly into `/dev/flightrec`'s `io_funcs.close_ocb` the instant a client dies without graceful unregister, sealing an `fsync()`-durable `.mcap` snapshot of the rolling pre-fault window.
3. **Instant robotics/AV visualization & AI root-cause triage:** Every `.mcap` file opens straight into **Foxglove Studio** (3D vehicle, obstacles, plots, logs) and feeds our **AI Post-Mortem Analyzer**.

---

## Repository Layout

```text
├── ports/mcap/                   # Official qnx-ports/build-files-compatible port of foxglove/mcap
│   ├── Makefile, common.mk       # QNX recursive build rules (x86_64 & aarch64le)
│   ├── qnx.nto.toolchain.cmake   # QNX SDP 8.0 CMake cross-compilation toolchain
│   ├── CMakeLists.txt, mcap.pc.in# Exports mcap::mcap CMake package & pkg-config (auto LZ4/Zstd)
│   ├── patches/
│   │   └── 0001-qnx8-aarch64-crc32.patch  # Upstreamable QNX 8.0 AArch64 CRC32 patch
│   ├── tools/qnx_mcap_info.cpp   # Native QNX 8.0 MCAP inspector & CRC32 verifier CLI
│   └── tests/mcap_qnx_tests.cpp  # CRC32, None/LZ4/Zstd roundtrip, recovery & ratio benchmark
├── flightrec/                    # QNX 8.0 /dev/flightrec Black-Box Flight Recorder
│   ├── include/flightrec/        # protocol.h (__DIOT/__DIOF devctls), ring_buffer.hpp, client.hpp, Foxglove schemas
│   ├── daemon/resmgr_qnx.cpp     # Native QNX 8.0 Resource Manager (/dev/flightrec + ClockCycles() IPC latency)
│   ├── daemon/mcap_sink.cpp      # DurableFileWriter (fsync), pre/post-trigger black-box window, live TCP mirror
│   ├── ctl/flightrec_ctl.cpp     # CLI utility (`status`, `watch`, `seal`, `fault`) via native devctl()
│   ├── sim/                      # Multi-process demo: veh_ctrl (Simplex + /tf + 3D), perception_sim, ai_planner
│   └── qnx/                      # flightrec.secpol, secpol_verify.cpp, flightrec.build
├── host/                         # Zero-dependency Python 3 host tooling
│   ├── mcap_reader_pure.py       # Pure-Python MCAP v0 reader & CRC32 verifier (LZ4/Zstd CLI+lib fallback)
│   ├── foxglove_bridge.py        # Official foxglove.websocket.v1 server + interactive HTTP API
│   ├── llm_planner.py            # Interactive Gemini/OpenAI/Anthropic -> QNX veh_ctrl UDP planner
│   ├── ai_postmortem.py          # AI Post-Mortem Incident Analyzer (JSON + Markdown + Gemini/OpenAI/Anthropic)
│   ├── foxglove_studio_layout.json # Ready-to-import 4-panel Foxglove Studio 3D + Plot + State + Log layout
│   ├── dashboard/index.html      # Interactive Mission Control, AI Prompt Deck & Post-Mortem Replay UI
│   └── tests/                    # Automated MCAP integrity, WebSocket, 3D schema & LLM planner tests
├── codelab/                      # Official qnx.github.io/codelabs-format tutorial ($3.5k bonus)
│   └── qnx8-asan-mcap-flightrec/ # Codelab markdown + runnable buggy_sensor.cpp (ASan + UBSan) & Makefile
├── scripts/                      # One-command fetch, QNX build, QEMU launch, deploy & local demo
└── docs/                         # ARCHITECTURE.md, DEVPOST_SUBMISSION.md, UPSTREAM_PR_DRAFT.md
```

---

## Evidence of QNX 8.0 Usage (Reviewer Verification Map)

| QNX 8.0 Mechanism | File & Exact Symbols |
| :--- | :--- |
| **QNX Resource Manager** | `flightrec/daemon/resmgr_qnx.cpp` — `dispatch_create_channel`, `resmgr_attach("/dev/flightrec")`, `iofunc_func_init`, `iofunc_attr_init`, `IOFUNC_OCB_T`, `iofunc_funcs_t` (`flightrec_ocb_calloc`/`free`), `resmgr_msgread`, `SETIOV` |
| **Typed `devctl()` IPC** | `flightrec/include/flightrec/protocol.h` — 8 commands using `__DIOT`, `__DIOF`, `__DIOTF`, `__DION` (`DCMD_FLIGHTREC_*`) |
| **Kernel Crash Detection** | `flightrec/daemon/resmgr_qnx.cpp` — `flightrec_close_ocb` triggered by Neutrino `_PULSE_CODE_DISCONNECT` when a client dies without `DCMD_FLIGHTREC_UNREGISTER_CLIENT` |
| **Deterministic Watchdog Pulse** | `flightrec/daemon/resmgr_qnx.cpp` — `pulse_attach`, `message_connect`, `SIGEV_PULSE_INIT`, `timer_create(CLOCK_MONOTONIC)` (100 ms periodic pulse) |
| **Real-Time Scheduling & Syspage** | `flightrec/daemon/resmgr_qnx.cpp`, `mcap_sink.cpp`, `veh_ctrl.cpp` — `pthread_setschedparam(SCHED_FIFO)`, `SYSPAGE_ENTRY(qtime)->cycles_per_sec`, `_syspage_ptr->num_cpu` |
| **Upstream QNX Port Patch** | `ports/mcap/patches/0001-qnx8-aarch64-crc32.patch` — `<sys/syspage.h>`, `SYSPAGE_ENTRY(cpuinfo)->flags`, `AARCH64_CPU_FLAG_CRC32` |
| **Security Policy & Buildfile** | `flightrec/qnx/flightrec.secpol` (`secpolcompile` / `secpolpush`), `flightrec/qnx/flightrec.build` (`mkifs`) |

---

## Building for QNX SDP 8.0

### Prerequisites
- Linux host (Ubuntu 22.04/24.04 or Windows 11 WSL2 Ubuntu) with **QNX SDP 8.0** installed via QNX Software Center (`QNX Everywhere` free non-commercial license).
- QEMU (`qemu-system-x86_64`) for virtual target execution, or a Raspberry Pi 5 (`aarch64le`).

### 1. Cross-Compile `ports/mcap` and `/dev/flightrec` for QNX 8.0
```bash
source ~/qnx800/qnxsdp-env.sh

# Build for QNX 8.0 x86_64 (QEMU) — or pass `aarch64le` or `all`
./scripts/build_qnx.sh x86_64
```
*(You can also install `ports/mcap` directly into `$QNX_TARGET` via official `qnx-ports` recursive Make: `./scripts/fetch_mcap.sh && make -C ports/mcap install JLEVEL=$(nproc)`.)*

### 2. Boot QNX 8.0 in QEMU (KVM-Accelerated on WSL2 / Ubuntu)
```bash
# Generate a QNX 8.0 QEMU image (if you don't already have QSTI):
mkdir -p ~/qnx-qemu && cd ~/qnx-qemu
# Root SSH login needs a key baked into the image (deploy_and_demo_qnx.sh uses it)
[ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519
mkqnximage --type=qemu --arch=x86_64 --ssh-ident=$HOME/.ssh/id_ed25519.pub --build

# Launch with SSH (2222) and live Foxglove mirror (9876) forwarding:
./scripts/run_qemu_qnx.sh ~/qnx-qemu
```

### 3. Deploy, Run Live Crash Demo & Analyze `.mcap` Recordings
```bash
# Deploys QNX binaries to QEMU, runs mcap_qnx_tests + /dev/flightrec crash sequence,
# pulls back .mcap recordings, and runs AI Post-Mortem:
./scripts/deploy_and_demo_qnx.sh
```

### 4. View in Foxglove Studio 3D & Mission Control Dashboard
```bash
# Live from QNX QEMU (tcp://127.0.0.1:9876) -> Foxglove Studio (ws://127.0.0.1:8765):
python3 host/foxglove_bridge.py --qnx-host 127.0.0.1 --qnx-port 9876

# Or replay any sealed .mcap + serve the Mission Control dashboard (http://127.0.0.1:8080):
python3 host/foxglove_bridge.py \
  --replay recordings/qnx8-run/flightrec_live_*.mcap \
  --report-json recordings/qnx8-run/report.json
```
Open **Foxglove Studio** → *Layout → Import from file* → [`host/foxglove_studio_layout.json`](host/foxglove_studio_layout.json) → *Open Connection* → *Foxglove WebSocket* → `ws://127.0.0.1:8765`, or visit `http://127.0.0.1:8080` to use the interactive **AI Prompt Deck** and post-mortem replay.

---

## Local Linux/WSL2 Verification & Current Test Status

To verify the patched `foxglove/mcap` library, multi-process crash simulation, MCAP binary CRC32 integrity, `foxglove.websocket.v1` bridge, and AI Post-Mortem locally in one command:

```bash
./scripts/run_local_demo.sh
```

| Component | Verified On | Notes |
| :--- | :--- | :--- |
| Upstream patch (`0001-qnx8-aarch64-crc32.patch`) | Linux / WSL2 (`git apply --check`) | Applies cleanly to `foxglove/mcap@9207fbdd` |
| C++ `mcap_qnx_tests` + `/dev/flightrec` engine + publishers | Linux / WSL2 (`g++ -std=c++17 -Wall -Wextra`) | 4/4 C++ tests + live runaway/crash demo pass |
| Host MCAP CRC reader, `foxglove.websocket.v1` bridge, AI Post-Mortem | Linux / WSL2 (`python3 -m unittest`) | 4/4 Python tests pass (`VERDICT: SAFE_CONTAINED`) |
| Codelab frontmatter & schema | QNX `codelab-meta.js` | 0 warnings, `status: published` valid |
| Native QNX SDP 8.0 cross-compile (`q++` gcc 12.2.0, `resmgr_qnx.cpp`) | **QNX SDP 8.0** (`com.qnx.qnx800` 8.0.0.00141), WSL2 Debian 13 host | All 6 `x86_64` binaries build with 0 errors |
| `secpolcompile flightrec.secpol` | **QNX SDP 8.0** | Compiles cleanly → `secpol.bin` |
| `mcap_qnx_tests` on target | **QNX OS 8.0 x86_64 in QEMU/KVM** (`mkqnximage`) | 4/4 pass · 165,024 msg/s, 40.3 MB/s (20k × 256 B) |
| `/dev/flightrec` crash-isolation demo on target | **QNX OS 8.0 x86_64 in QEMU/KVM** | `_PULSE_CODE_DISCONNECT` crash detected · 3 snapshots sealed · 540/540 msgs written, 0 ring drops · post-mortem `SAFE_CONTAINED`, 0 CRC errors |

### Native QNX OS 8.0 run (`./scripts/deploy_and_demo_qnx.sh`, Dec 10 2026)

```text
$ uname -a
QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64

$ /tmp/qnx_mcap/mcap_qnx_tests
OS          : QNX Neutrino RTOS (8.0)
CPUs        : 4
Arch        : x86_64
[PASS] CRC32 IEEE & SIMD/HW Equivalence
[PASS] Roundtrip (Uncompressed + Metadata + Attachment + CRC)
[PASS] Crash-Truncated File Linear Recovery
  [BENCH] Wrote 20000 x 256B msgs in 121.194 ms (165024 msg/s, 40.2892 MB/s)
[PASS] MCAP Write Throughput Benchmark
Summary: 4 passed, 0 failed.

$ cat /dev/flightrec
{"device":"/dev/flightrec","os":"QNX 8.0","messages_ingested":540,"messages_written":540,"bytes_written":205984,"ring_drops":0,"active_clients":0,"crashed_clients":1,"fault_events":3,"snapshots_sealed":3, ...}

[flightrec] QNX 8.0 Resource Manager active at /dev/flightrec (SCHED_FIFO prio=20, watchdog_pulse=100ms, cycles_per_sec=3686619567)
[flightrec] Sealed crash-safe MCAP snapshot (145 records, 70971 bytes): /tmp/qnx_recordings/incident_001_fault_veh_ctrl.mcap
[flightrec] CRASH DETECTED: Unexpected kernel disconnect from 'ai_planner' (pid=765976) without graceful unregister (crash/kill -9)
[flightrec] Sealed crash-safe MCAP snapshot (276 records, 128663 bytes): /tmp/qnx_recordings/incident_002_crash_ai_planner.mcap
[flightrec] Sealed crash-safe MCAP snapshot (303 records, 142293 bytes): /tmp/qnx_recordings/incident_003_fault_veh_ctrl.mcap
[flightrec] Clean shutdown complete; live MCAP sealed.
```

---

## Codelab (Bonus Track)

See [`codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md`](codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md) for our official `qnx.github.io/codelabs`-format tutorial on using **AddressSanitizer (`-fsanitize=address`)**, **UBSan**, **`_PULSE_CODE_DISCONNECT` crash detection**, and **Foxglove MCAP** on QNX 8.0 in QEMU.

## License

Apache License 2.0 — see [LICENSE](LICENSE). Upstream `foxglove/mcap` is licensed under Apache-2.0 (`https://github.com/foxglove/mcap`).
