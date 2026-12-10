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
   - Clean upstream patch (`ports/mcap/patches/0001-qnx8-aarch64-crc32.patch`) adding QNX AArch64 syspage CRC32 detection (`<sys/syspage.h>`, `AARCH64_CPU_FLAG_CRC32`), guarded so it compiles out where the SDP does not define the flag (SDP 8.0's `aarch64/syspage.h` does not; MCAP then keeps its software CRC32).
   - LZ4 and Zstd chunk compression, with liblz4 1.10.0 and libzstd 1.5.6 cross-built for QNX 8.0 `x86_64` and `aarch64le`, plus `qnx_mcap_info`, an on-target inspector that re-verifies every chunk CRC32.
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
CPUs        : 4 · Arch: x86_64 · LZ4: enabled · Zstd: enabled
[PASS] CRC32 IEEE & SIMD/HW Equivalence
[PASS] Roundtrip (Uncompressed + Metadata + Attachment + CRC)
[PASS] Roundtrip (LZ4 Compressed Chunks)
[PASS] Roundtrip (Zstd Compressed Chunks)
[PASS] Crash-Truncated File Linear Recovery
  [BENCH:none] 20000 x 277B msgs in 69.3743 ms (288291 msg/s, 76.1573 MB/s, file=6332 KiB, ratio=0.854408x)
  [BENCH:lz4] 20000 x 277B msgs in 6.16336 ms (3244983 msg/s, 857.22 MB/s, file=667 KiB, ratio=8.10999x)
  [BENCH:zstd] 20000 x 277B msgs in 11.0025 ms (1817771 msg/s, 480.197 MB/s, file=446 KiB, ratio=12.1114x)
Summary: 8 passed, 0 failed.

$ flightrec_ctl status            # after the ai_planner crash sequence, --compression lz4
Messages ingested : 674
Messages written  : 674
Ring drops        : 0
IPC latency (us)  : p50=8.41 | p99=461.26 | max=1148.10
Crashed clients   : 1
Fault events      : 3
Snapshots sealed  : 3

$ qnx_mcap_info --verify-crc /tmp/qnx_recordings/flightrec_live_1796917613.mcap
Messages    : 674
Chunks      : 11
Channels    : 8 | Schemas: 7 | Metadata: 1 | Attachments: 0
CRC32 Verification: 11 chunks CRC-verified, 674 messages decoded, 0 errors -> PASS

$ on -ad ./buggy_sensor_asan      # codelab step 2, built with -fsanitize=address,undefined -lasan -lubsan
==1126421==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ae00b94 ...
WRITE of size 21 at 0x00000ae00b94 thread T0
0x00000ae00b94 is located 0 bytes to the right of 20-byte region [0x00000ae00b80,0x00000ae00b94)
$ on -ad ./buggy_sensor_asan --ubsan
buggy_sensor.cpp:23:35: runtime error: signed integer overflow: 2147483637 + 50 cannot be represented in type 'int'
```
- IPC latency is measured inside `/dev/flightrec` with `ClockCycles()` against `SYSPAGE_ENTRY(qtime)->cycles_per_sec`.
- The LZ4 + Zstd build of `qnx-mcap` and `/dev/flightrec` also cross-compiles for `aarch64le`.
- `secpolcompile -o secpol.bin flightrec/qnx/flightrec.secpol` compiled cleanly on QNX SDP 8.0.
- `host/ai_postmortem.py` on the QNX recording: **`VERDICT: SAFE_CONTAINED`**, lz4 at 10.15×, safe stop 2.146 s after the fallback, 0 CRC errors, valid MCAP footer.
- The Foxglove layout (`host/foxglove_studio_layout.json`) renders the recording in Lichtblick 1.31, the open-source continuation of Foxglove Studio: 3D scene following `base_link`, Plot, State Transitions and Log panels.
4. **Hands-On QNX 8.0 Codelab (`codelab/qnx8-asan-mcap-flightrec/`):**
   - Official `qnx.github.io/codelabs`-format tutorial teaching QNX 8.0 ASan/UBSan, `_PULSE_CODE_DISCONNECT` crash detection, and MCAP black-box recording in QEMU. It documents the two QNX-specific steps found on a real target (link `-lasan -lubsan` explicitly; run under `on -ad` because the ASan runtime refuses ASLR) and two checks that need no sanitizer runtime: UBSan trap mode and QNX's `librcheck`.

---

## <3-Minute YouTube Demo Video Script (2:40 total)

- **0:00–0:25 — The Problem:** Explain Physical AI + RTOS black-box challenge and that `foxglove/mcap` had no QNX 8.0 port. Show `ports/mcap/` structure & `0001-qnx8-aarch64-crc32.patch`.
- **0:25–0:55 — Build & Run on QNX 8.0 QEMU:** Show `source ~/qnx800/qnxsdp-env.sh && ./scripts/build_qnx.sh x86_64`, SSH into QNX 8.0 QEMU (`uname -a`), run `/tmp/qnx_mcap/mcap_qnx_tests` (8/8 PASS, LZ4 and Zstd throughput and ratio).
- **0:55–1:45 — Live Multi-Process Crash Isolation:** Run `flightrec_daemon` (`/dev/flightrec`), `veh_ctrl`, `perception_sim`, and `ai_planner --fault-mode sequence`. Show `ls -la /dev/flightrec`, watch `ai_planner` emit a rogue `42.5 m/s` command (clamped to `14.0 m/s`, snapshot #1 sealed) then crash (`_exit(139)` → `_PULSE_CODE_DISCONNECT` → snapshot #2 sealed) while `veh_ctrl` smoothly brakes to `0 m/s`. Run `cat /dev/flightrec` and `flightrec_ctl status`.
- **1:45–2:25 — Foxglove Studio 3D + AI Post-Mortem:** Open the QNX-generated `.mcap` in **Foxglove Studio** (3D vehicle turning emerald → amber → crimson) and show our Mission Control dashboard + `host/ai_postmortem.py` Markdown report (`VERDICT: SAFE_CONTAINED`, 0 CRC errors).
- **2:25–2:40 — Wrap-up:** Highlight the QNX 8.0 Codelab, `secpol` confinement, and upstream PR readiness.
