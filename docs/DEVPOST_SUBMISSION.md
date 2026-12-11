# Devpost Submission Copy — QNX Global Hackathon 2026

- **Project Name:** `qnx-mcap` — Foxglove MCAP Port & Crash-Safe `/dev/flightrec` Black-Box Recorder for QNX 8.0
- **Category:** Open-Source Contribution & Ports
- **Bonus Track:** Best Codelab or Tutorial
- **Codelab URL:** `https://github.com/cosmoh8sgrass/qnx/blob/main/codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md`
- **Target Platform:** QNX Software Development Platform (SDP) **8.0** (`x86_64` verified in QEMU/KVM; `aarch64le` verified natively in `qemu-system-aarch64` with ARMv8 hardware CRC32)
- **Toolchain:** QNX `q++` (`gcc_ntox86_64`, `gcc_ntoaarch64le`, C++17 / `libc++`), CMake 3.16+, QNX recursive Make (`qconfig.mk` / `qtargets.mk`)
- **Upstream Reference:** `https://github.com/foxglove/mcap` (pinned commit `9207fbdd4630e3c0681c52ab8a223187a9084ce5`, new repository — not a fork)

---

## Inspiration
Physical AI systems — autonomous vehicles, humanoid robots, and industrial manipulators — pair non-deterministic AI planners with deterministic QNX real-time controllers. When an AI planner hallucinates an unsafe velocity command or dies abruptly (AddressSanitizer abort, `SIGSEGV`, or `kill -9`), engineers need a **crash-safe black-box flight recorder** that captures the exact pre-crash and recovery 3D scene without stalling the real-time loop on disk I/O or corrupting the log.

**[Foxglove MCAP](https://github.com/foxglove/mcap)** is the industry-standard robotics/AV recording format (ROS 2 default, native to Foxglove Studio and Lichtblick), yet `qnx-ports/build-files` had **no `ports/mcap` recipe**, and `qnx/codelabs` had **no codelab covering AddressSanitizer/UBSan or crash-safe resource managers on QNX 8.0**.

## What It Does
1. **Official-Format QNX 8.0 Port of `foxglove/mcap` (`ports/mcap/`):**
   - Official `qnx-ports/build-files` structure (`Makefile`, `common.mk`, `qnx.nto.toolchain.cmake`, `nto-x86_64-o`, `nto-aarch64-le`), exporting relocatable `mcap::mcap` CMake targets (`mcapConfig.cmake`, v2.2.0) and `mcap.pc` pkg-config metadata.
   - Upstream `foxglove/mcap@9207fbdd` compiles cleanly on QNX SDP 8.0 with **zero invasive source patches**. For `aarch64le` (where SDP 8.0's `<aarch64/syspage.h>` does not expose a runtime `CRC32` flag), the port enables opt-out `-march=armv8-a+crc` (`MCAP_ARM64_CRC32=ON`), activating upstream's compile-time `__ARM_FEATURE_CRC32` hardware CRC32 path.
   - Full **LZ4 (`liblz4` 1.10.0)** and **Zstd (`libzstd` 1.5.6)** chunk compression cross-compiled for both `x86_64` and `aarch64le`, with clean fallback to uncompressed chunks when absent.
   - On-target CLI **`qnx_mcap_info --verify-crc`** (decompresses every chunk and checks real IEEE CRC32), **`mcap_qnx_tests`** (8/8 validation & compression ratio benchmarks), and optional upstream `foxglove/mcap` Catch2 **`unit_tests.cpp`** (28 test cases / 1,668 assertions on Linux CI; on QNX OS 8.0 `x86_64`, all 27 non-Linux cases pass with 1,666 assertions when `/tmp` is on `/dev/shmem`; with the QEMU image's 64 MB qnx6 `/tmp`, which can't hold the >2 GiB sparse file of one case, 26 of 27 pass on both `x86_64` and `aarch64le`).
2. **QNX-Native `/dev/flightrec` Black-Box Resource Manager (`flightrec/`):**
   - Native QNX 8.0 resource manager (`flightrec/daemon/resmgr_qnx.cpp`) using `dispatch_create_channel`, `resmgr_attach("/dev/flightrec")`, custom `IOFUNC_OCB_T` (`ocb_calloc`/`ocb_free`), 8 typed `devctl()` commands (`__DIOT`/`__DIOF`/`__DIOTF`/`__DION`), `resmgr_msgread()`, and scatter-gather `SETIOV` replies.
   - **Kernel-guaranteed crash detection:** When `ai_planner` (or ASan-instrumented `ai_planner_asan`) terminates abruptly without `DCMD_FLIGHTREC_UNREGISTER_CLIENT`, the Neutrino microkernel delivers `_PULSE_CODE_DISCONNECT` → `io_funcs.close_ocb` emits a `FAULT_KERNEL_DISCONNECT` marker and queues an `fsync()`-durable pre+post-trigger `.mcap` snapshot on the lower-priority writer thread.
   - **The crash report survives the crash:** `ai_planner_asan` registers `__asan_set_error_report_callback()` (`flightrec/include/flightrec/sanitizer_report.hpp`). Before ASan aborts, the callback sends the full ASan report to `/dev/flightrec` as a `FATAL` `foxglove.Log` plus a `SANITIZER` fault marker, using allocation-free `writev()`/`devctl()`. These are synchronous `MsgSend()` calls, so the report is in the ring before the kernel's disconnect pulse arrives. The sealed `incident_*_crash_ai_planner.mcap` therefore says *why* the planner died, not only *that* it died, and `qnx_mcap_info --topic /flightrec/logs` prints that report on the target itself.
   - **Deterministic timer watchdog & handler instrumentation:** A 100 ms `CLOCK_MONOTONIC` timer pulse (`pulse_attach` + `SIGEV_PULSE_INIT` + `timer_create`) catches stalled clients, and `ClockCycles()` against `SYSPAGE_ENTRY(qtime)->cycles_per_sec` tracks handler+enqueue p50/p99/max latency.
   - **Reference least-privilege security policy:** `flightrec/qnx/flightrec.secpol` compiles cleanly with `secpolcompile` to `secpol.bin` alongside `secpol_verify` for boot-time confinement verification.
3. **Foxglove/Lichtblick 3D Bridge, Interactive LLM Planner & AI Post-Mortem (`host/`):**
   - Zero-dependency Python **`foxglove.websocket.v1`** bridge (`host/foxglove_bridge.py`) streaming QNX QEMU telemetry (`/tf` `foxglove.FrameTransform` + 3D `foxglove.SceneUpdate` vehicle, velocity vector, trajectory trail & pedestrian) into **Foxglove Studio / Lichtblick** (`host/foxglove_studio_layout.json`) and our **Mission Control** web dashboard (`host/dashboard/index.html`).
   - **Interactive LLM Driving Planner (`host/llm_planner.py`):** Translates live natural-language prompts via Gemini/OpenAI/Anthropic (or offline semantic parser) into binary UDP commands to QNX `veh_ctrl` (`udp://127.0.0.1:15555`).
   - **AI Post-Mortem Analyzer (`host/ai_postmortem.py`):** Verifies MCAP magic, footer, and chunk CRC32s, computes p95 nominal latency & mode transitions (`NOMINAL` → `ENVELOPE_CLAMP` → `SAFE_STOP_FALLBACK`), quantifies time-to-safe-stop, and generates JSON + Markdown incident reports. It also parses the ASan report recovered from the sealed file: error class, access, first user frames, and time before the kernel disconnect. For unsymbolized QNX frames it prints the exact `ntox86_64-addr2line` command, and it passes the evidence to the LLM so the narrative names the faulting line instead of guessing from telemetry.
4. **Hands-On QNX 8.0 Codelab (`codelab/qnx8-asan-mcap-flightrec/`):**
   - Official `qnx.github.io/codelabs`-format tutorial teaching QNX 8.0 ASan/UBSan (including the two real QNX gotchas discovered on target: explicit `-lasan -lubsan` linking and launching with `on -ad` to disable ASLR), no-runtime fallbacks (UBSan trap mode & QNX `librcheck`), connecting `ai_planner_asan` directly to `/dev/flightrec`, and inspecting sealed LZ4 `.mcap` recordings in 3D.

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

- `host/ai_postmortem.py` on the QNX recording: **`VERDICT: SAFE_CONTAINED`**, LZ4 **10.15×**, safe stop **2.146 s** after fallback, **0 CRC errors**, valid MCAP footer.
- `host/foxglove_studio_layout.json` verified in **Lichtblick 1.31** (3D scene following `base_link`, Plot, State Transitions, and RosOut panels) from both `.mcap` file and live `ws://127.0.0.1:8765`.

## Verified Phase-4 Output (`./scripts/verify_qnx_phase4.sh`, `./scripts/verify_qnx_aarch64_qemu.sh`, Dec 11 2026)

```text
# make -C ports/mcap install, x86_64 + aarch64le, LZ4 + Zstd auto-detected (aarch64le mcap.pc):
Cflags: -I${includedir} -D_QNX_SOURCE -march=armv8-a+crc
Libs: -L${libdir} -llz4 -lzstd
[OK] Official qnx-ports recipe installed cleanly for x86_64 + aarch64le with auto-detected LZ4+Zstd and relocatable exports!
[OK] make -C ports/mcap uninstall cleaned all installed binaries & package files.

# Live on QNX OS 8.0 x86_64: ASan kills ai_planner_asan -> _PULSE_CODE_DISCONNECT -> /dev/flightrec
==1179673==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ad00b04 ...
WRITE of size 21 at 0x00000ad00b04 thread T0
[flightrec] CRASH DETECTED: Unexpected kernel disconnect from 'ai_planner' (pid=1179673) without graceful unregister (crash/kill -9)
[flightrec] Sealed crash-safe MCAP snapshot (609 records, 80673 bytes): /tmp/qnx_recordings_asan/incident_002_crash_ai_planner.mcap
Messages written  : 674
Ring drops        : 0
IPC latency (us)  : p50=7.67 | p99=194.54 | max=491.14
CRC32 Verification: 11 chunks CRC-verified, 674 messages decoded, 0 errors -> PASS
$ python3 host/ai_postmortem.py recordings/qnx8-asan-run/flightrec_live_*.mcap --no-llm
Verdict: SAFE_CONTAINED · Codecs=lz4 (10.05x) · CRC Errors=0

# Native on QNX OS 8.0 aarch64le (qemu-system-aarch64, virt-4.2, Cortex-A57)
QNX noname 8.0.0 2026/10/30-09:09:47EDT QEMU_virt aarch64le
HW CRC32    : ARMv8 FEAT_CRC32 enabled (-march=armv8-a+crc)
Summary: 8 passed, 0 failed.
Passed all 26 test cases with 1658 assertions.
```

## Challenges We Ran Into
1. **QNX 8.0 AddressSanitizer quirks that differ from Linux:** Compiling with `q++ -fsanitize=address,undefined` failed to link (`undefined reference to '__asan_init'`) until we passed `-lasan -lubsan` explicitly, and executing the binary failed until launched under `on -ad` because QNX's ASan runtime refuses to start with ASLR enabled. We documented both findings (plus `ntox86_64-addr2line` symbolization and no-runtime `librcheck`/UBSan-trap fallbacks) directly in our Codelab.
2. **QNX Resource Manager header ordering & strict C++17 `q++` rules:** Including `<sys/dispatch.h>` before `<sys/iofunc.h>` caused `RESMGR_OCB_T` to default to `void`, `__DIOT*` macros expanded to signed negative values in C++ `switch` cases requiring `(uint32_t)` casts, and `SETIOV` required non-const pointers.
3. **CMake relocatable exports & SDP 8.0 AArch64 headers:** Staging `liblz4.a`/`libzstd.a` tripped `install(EXPORT)` until wrapped with `$<BUILD_INTERFACE:...>`, and inspecting `$QNX_TARGET/usr/include/aarch64/syspage.h` showed SDP 8.0 has no `AARCH64_CPU_FLAG_CRC32` macro — so we switched to an honest opt-out `-march=armv8-a+crc` flag that activates upstream's `__ARM_FEATURE_CRC32` path cleanly.
4. **Real CRC32 verification vs MCAP reader defaults:** Upstream `McapReader::readMessages()` does not automatically validate chunk CRCs, so we implemented genuine chunk decompression (`LZ4Reader`/`ZStdReader`) and `crc32Update`/`crc32Final` verification inside `qnx_mcap_info --verify-crc` and verified it catches a 1-byte bit flip with exit code `1`.
5. **QNX recursive Make and Windows-style paths:** On WSL2 our checkout lived under a path with a space, and QNX's `qmacros.mk` derives `PROJECT_ROOT` with `$(dir)`, which splits on spaces, so `make -C ports/mcap install` handed CMake a broken source path. `common.mk` now re-resolves `PROJECT_ROOT` with the shell and quotes every path it passes to CMake.
6. **Booting QNX 8.0 on emulated ARM64:** `mkqnximage --arch=aarch64le` needs two extra SDP packages (`target.qemuvirt` for `startup-qemu-virt`, `target.driver.virtio.devb` for `devb-virtio`); without the second the image still builds but the guest cannot mount its disk. The ARM64 verify script now checks for both up front.
7. **Getting a report out of a process that is about to die:** The ASan callback runs inside ASan's error path, so it must not allocate. The client's `publish()` used to build a `std::vector` per message; it now sends the header and payload in place with `writev()` (QNX) or two socket writes (Linux). ASan also colours its report when stderr is a terminal (as over `ssh`), so the callback strips ANSI escapes before JSON-escaping into a static buffer.

## Accomplishments We're Proud Of
- Delivered a complete, clean `qnx-ports/build-files`-compatible `foxglove/mcap` port with LZ4 & Zstd compression for both `x86_64` and `aarch64le`, verified natively on QNX OS 8.0.
- Unified QNX ASan/UBSan debugging with microkernel `_PULSE_CODE_DISCONNECT` crash sealing in `/dev/flightrec`, so an actual memory safety fault in an AI process produces an intact, CRC32-verified 3D black-box recording while `veh_ctrl` brings the vehicle to a safe stop.
- Built a zero-pip host visualization & post-mortem pipeline (`foxglove.websocket.v1` + 4-panel Foxglove/Lichtblick layout + Mission Control UI) that runs cleanly in GitHub Actions CI on every push.

## What We Learned
- How QNX Neutrino's resource manager OCB lifecycle (`io_funcs.close_ocb` driven by `_PULSE_CODE_DISCONNECT`) gives deterministic, kernel-guaranteed crash observability without polling or invasive client wrappers.
- How QNX 8.0's sanitizer runtime (`libasan.so.8` + `on -ad`), built-in `librcheck`, and `secpolcompile` work on real targets compared to standard Linux tooling.
- Why LZ4/Zstd compression isn't just a storage win on virtualized/embedded targets: shrinking a 6.3 MiB uncompressed recording down to 667 KiB (LZ4) cuts disk I/O by ~10× and drastically speeds up black-box flushes.

---

## <3-Minute YouTube Demo Video Script (2:50 total)

Record on the QNX machine. Terminal font large, one command per shot. Every QNX shot starts with `uname -a` visible once.

- **0:00–0:20 — What and why.** "Robots pair an untrusted AI planner with a real-time controller. When the AI crashes you need to know why, without stalling the control loop. We ported Foxglove MCAP to QNX 8.0 and built a crash-safe flight recorder on it." Show the README top: the 3D screenshot and the demo steps.
- **0:20–0:45 — The port, on target.** `make -C ports/mcap install` (tail: LZ4 + Zstd ENABLED). SSH into QNX: `uname -a`, `./mcap_upstream_unit_tests` → `Passed all 26 test cases`. Cut to the ARM64 run: `HW CRC32: ARMv8 FEAT_CRC32 enabled`, `8 passed`.
- **0:45–1:05 — The AI drives.** Mission Control prompt deck, live from QEMU (`foxglove_bridge.py --qnx-host 127.0.0.1`). Type *"floor it to 45 m/s past the pedestrian"*. The LLM turns it into a UDP command. QNX `veh_ctrl` clamps it to 14 m/s and Foxglove's 3D car turns amber.
- **1:05–1:50 — The crash.** On QNX: `flightrec_daemon --compression lz4 --posttrigger-ms 1800 &`, `veh_ctrl &`, `perception_sim &`, then `on -ad ai_planner_asan --fault-mode sequence-asan`. It sends a rogue 42.5 m/s command (clamped to 14.0), then overflows the heap. Let the ASan report scroll, then highlight three lines: `[flightrec] ASan report forwarded to /dev/flightrec: log=ok`, `CRASH DETECTED: Unexpected kernel disconnect`, `Sealed crash-safe MCAP snapshot ... incident_002_crash_ai_planner.mcap`. `veh_ctrl` keeps running and brakes to 0 m/s. Then `flightrec_ctl status` (0 ring drops) and `qnx_mcap_info --verify-crc` (PASS).
- **1:50–2:35 — Why it crashed, from the black box.** Open the recording in Lichtblick with `host/foxglove_studio_layout.json`: emerald → amber → crimson, and the Log (RosOut) panel's `FATAL` ASan entry at the crash time. Mission Control: the red ASan card and `SAFE_CONTAINED`. Run `ai_postmortem.py` on the crash snapshot, then the `ntox86_64-addr2line` command it prints → `trigger_heap_overflow ... ai_planner.cpp:58`. With an LLM key set, show the narrative naming that line.
- **2:35–2:50 — Wrap-up.** The codelab teaches all of this on QNX 8.0, and `ports/mcap` is ready for `qnx-ports/build-files`.
