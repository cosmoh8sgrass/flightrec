# Devpost Submission Copy — QNX Global Hackathon 2026

- **Project Name:** `qnx-mcap` — Foxglove MCAP Port & Crash-Safe `/dev/flightrec` Black-Box Recorder for QNX 8.0
- **Category:** Open-Source Contribution & Ports
- **Bonus Target (pick one):** Best Codelab or Tutorial *(or Best Use of QNX-Specific Technologies)*
- **Codelab Path:** `codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md`
- **Target Platform:** QNX Software Development Platform (SDP) **8.0** (`x86_64` QEMU & `aarch64le` Raspberry Pi 5)
- **Toolchain:** QNX `q++` (`gcc_ntox86_64`, `gcc_ntoaarch64le`, C++17), CMake 3.16+, QNX recursive Make (`qconfig.mk` / `qtargets.mk`)
- **Upstream Reference:** `https://github.com/foxglove/mcap` (pinned commit `9207fbdd4630e3c0681c52ab8a223187a9084ce5`, new repository — not a fork)

---

## Inspiration
Physical AI systems — autonomous vehicles, humanoid robots, and surgical manipulators — pair non-deterministic AI planners with deterministic QNX real-time controllers. When an AI planner hallucinates a dangerous velocity command or crashes with `SIGSEGV`, engineers need a **crash-safe black-box flight recorder** that captures the exact pre-crash 3D scene and control loop state without blocking the real-time loop or corrupting the log.

**[Foxglove MCAP](https://github.com/foxglove/mcap)** is the industry-standard robotics/AV recording format (ROS 2 default, native to Foxglove Studio), yet `qnx-ports` had **no MCAP port**.

## What It Does
1. **Official-Format QNX 8.0 Port of `foxglove/mcap` (`ports/mcap/`):**
   - Clean upstream patch (`ports/mcap/patches/0001-qnx8-aarch64-crc32.patch`) adding QNX AArch64 syspage CRC32 support (`<sys/syspage.h>`, `AARCH64_CPU_FLAG_CRC32`).
   - Official `qnx-ports/build-files` structure (`Makefile`, `common.mk`, `qnx.nto.toolchain.cmake`, `nto-x86_64-o`, `nto-aarch64-le`), exporting `mcap::mcap` CMake & `mcap.pc` pkg-config with auto-detection of `qnx-ports` `liblz4`/`libzstd`.
   - Validation & benchmark binary (`mcap_qnx_tests`) verifying IEEE CRC32, metadata/attachments, crash-truncated recovery, and write throughput.
2. **QNX-Native `/dev/flightrec` Black-Box Resource Manager (`flightrec/`):**
   - Native QNX 8.0 resource manager (`flightrec/daemon/resmgr_qnx.cpp`) using `dispatch_create_channel`, `resmgr_attach("/dev/flightrec")`, custom `IOFUNC_OCB_T` (`ocb_calloc`/`ocb_free`), 8 typed `devctl()` commands (`__DIOT`/`__DIOF`/`__DIOTF`/`__DION` in `flightrec/include/flightrec/protocol.h`), `resmgr_msgread()`, and scatter-gather `SETIOV` replies.
   - **Kernel-guaranteed crash detection:** When an untrusted AI process dies abruptly (`kill -9` / `SIGSEGV`) without calling `DCMD_FLIGHTREC_UNREGISTER_CLIENT`, the Neutrino microkernel delivers `_PULSE_CODE_DISCONNECT` → `io_funcs.close_ocb` automatically logs a `FAULT_KERNEL_DISCONNECT` marker and triggers an `fsync()`-durable `.mcap` snapshot of the rolling pre-fault window.
   - **Deterministic timer watchdog:** A 100 ms `CLOCK_MONOTONIC` QNX timer pulse (`pulse_attach` + `SIGEV_PULSE_INIT` + `timer_create`) catches deadlocked/stalled clients.
   - **Priority & security isolation:** `SCHED_FIFO` priority separation (`veh_ctrl` prio 24 > IPC prio 20 > MCAP writer prio 10) + QNX `secpol` least-privilege policy (`flightrec/qnx/flightrec.secpol`).
3. **Foxglove Studio 3D Bridge, Interactive LLM Planner & AI Post-Mortem (`host/`):**
   - Zero-dependency Python **`foxglove.websocket.v1`** bridge (`host/foxglove_bridge.py`) streaming QNX QEMU telemetry (including `/tf` `foxglove.FrameTransform` + full 3D `foxglove.SceneUpdate` vehicle, velocity vector, trajectory trail & obstacles) live into **Foxglove Studio 3D** + serving our Mission Control web dashboard (`host/dashboard/index.html`).
   - **Interactive Natural-Language LLM Driving Planner (`host/llm_planner.py`):** Translates live operator prompts (e.g., *"floor it to 45 m/s past the pedestrian!"*) via Gemini/OpenAI/Anthropic (or offline semantic fallback) into binary UDP control packets forwarded straight into QNX 8.0 QEMU `veh_ctrl` (`udp://127.0.0.1:15555`) so judges see QNX's safety envelope reject rogue AI commands in real time.
   - **AI Post-Mortem Analyzer (`host/ai_postmortem.py`):** Verifies MCAP magic, footer, and chunk CRC32s, computes p95 nominal latency & mode transitions (`NOMINAL` → `ENVELOPE_CLAMP` → `SAFE_STOP_FALLBACK`), quantifies time-to-safe-stop, and produces JSON + Markdown incident reports with pluggable Gemini/OpenAI/Anthropic executive synthesis.

## Verified Native QNX OS 8.0 Output (`QEMU/KVM x86_64`)

```text
$ uname -a
QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64

$ /tmp/qnx_mcap/mcap_qnx_tests
OS          : QNX Neutrino RTOS (8.0)
CPUs        : 4 · Arch: x86_64
[PASS] CRC32 IEEE & SIMD/HW Equivalence
[PASS] Roundtrip (Uncompressed + Metadata + Attachment + CRC)
[PASS] Crash-Truncated File Linear Recovery
[PASS] MCAP Write Throughput Benchmark (165,024 msg/s, 40.3 MB/s)
Summary: 4 passed, 0 failed.

$ cat /dev/flightrec
{"device":"/dev/flightrec","os":"QNX 8.0","messages_ingested":540,"messages_written":540,"ring_drops":0,"crashed_clients":1,"fault_events":3,"snapshots_sealed":3}
```
- `secpolcompile -o secpol.bin flightrec/qnx/flightrec.secpol` compiled cleanly on QNX SDP 8.0.
- `host/ai_postmortem.py` verified QNX-generated `.mcap` recordings: **`VERDICT: SAFE_CONTAINED`**, 0 CRC errors, valid MCAP footer.
4. **Hands-On QNX 8.0 Codelab (`codelab/qnx8-asan-mcap-flightrec/`):**
   - Official `qnx.github.io/codelabs`-format tutorial teaching QNX 8.0 ASan/UBSan (`qcc -fsanitize=address,undefined`), `_PULSE_CODE_DISCONNECT` crash detection, and MCAP black-box recording in QEMU.

---

## <3-Minute YouTube Demo Video Script (2:40 total)

- **0:00–0:25 — The Problem:** Explain Physical AI + RTOS black-box challenge and that `foxglove/mcap` had no QNX 8.0 port. Show `ports/mcap/` structure & `0001-qnx8-aarch64-crc32.patch`.
- **0:25–0:55 — Build & Run on QNX 8.0 QEMU:** Show `source ~/qnx800/qnxsdp-env.sh && ./scripts/build_qnx.sh x86_64`, SSH into QNX 8.0 QEMU (`uname -a`), run `/tmp/qnx_mcap/mcap_qnx_tests` (4/4 PASS + throughput numbers).
- **0:55–1:45 — Live Multi-Process Crash Isolation:** Run `flightrec_daemon` (`/dev/flightrec`), `veh_ctrl`, `perception_sim`, and `ai_planner --fault-mode sequence`. Show `ls -la /dev/flightrec`, watch `ai_planner` emit a rogue `42.5 m/s` command (clamped to `14.0 m/s`, snapshot #1 sealed) then crash (`_exit(139)` → `_PULSE_CODE_DISCONNECT` → snapshot #2 sealed) while `veh_ctrl` smoothly brakes to `0 m/s`. Run `cat /dev/flightrec` and `flightrec_ctl status`.
- **1:45–2:25 — Foxglove Studio 3D + AI Post-Mortem:** Open the QNX-generated `.mcap` in **Foxglove Studio** (3D vehicle turning emerald → amber → crimson) and show our Mission Control dashboard + `host/ai_postmortem.py` Markdown report (`VERDICT: SAFE_CONTAINED`, 0 CRC errors).
- **2:25–2:40 — Wrap-up:** Highlight the QNX 8.0 Codelab, `secpol` confinement, and upstream PR readiness.
