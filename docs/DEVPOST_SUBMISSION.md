# Devpost Submission Copy — QNX Global Hackathon 2026

Paste each section into the Devpost field with the same name. Items in `⟨angle brackets⟩` get filled in once the replay page and the video exist.

- **Project name:** `qnx-mcap`: a crash-safe black box for QNX OS 8.0
- **Elevator pitch (≤200 chars):** Foxglove MCAP ported to QNX 8.0, a /dev/flightrec resource manager the kernel seals when an AI process crashes, and a post-mortem that names the line that crashed.
- **Category:** Open-Source Contribution & Ports
- **Bonus tracks:** Best Codelab or Tutorial · Best Use of QNX-specific Technologies
- **Repository:** https://github.com/cosmoh8sgrass/flightrec (Apache-2.0)
- **Codelab:** https://github.com/cosmoh8sgrass/flightrec/blob/main/codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md
- **Try it in a browser (no QNX needed):** `⟨https://cosmoh8sgrass.github.io/flightrec/ once Pages is on⟩`, Mission Control replaying the committed QNX recording, with the `.mcap` and Foxglove layout to download
- **Upstream project:** https://github.com/foxglove/mcap at `9207fbdd4630e3c0681c52ab8a223187a9084ce5` (library v2.2.0)
- **Port pull request:** https://github.com/qnx-ports/build-files/pull/383 · **Codelab pull request:** https://github.com/qnx/codelabs/pull/156
- **Video:** `⟨YouTube URL⟩`
- **Target:** QNX SDP 8.0, `x86_64` (QEMU/KVM) and `aarch64le` (`qemu-system-aarch64`, Cortex-A57)

## Gallery (upload in this order; the first is the thumbnail)

| # | Image | Caption |
| :--- | :--- | :--- |
| 1 | [`docs/media/gallery-1-title.png`](media/gallery-1-title.png) | qnx-mcap: a crash-safe black box for QNX OS 8.0 |
| 2 | [`docs/media/gallery-2-architecture.png`](media/gallery-2-architecture.png) | Four processes on QNX: the recorder runs at each sender's priority, and the kernel tells it when a process dies |
| 3 | [`qnx8-3d-envelope-clamp.png`](../codelab/qnx8-asan-mcap-flightrec/img/qnx8-3d-envelope-clamp.png) | A QNX 8.0 recording in Lichtblick: the AI asks for 42.5 m/s, `veh_ctrl` holds the car at 14.0 |
| 4 | [`qnx8-3d-safe-stop.png`](../codelab/qnx8-asan-mcap-flightrec/img/qnx8-3d-safe-stop.png) | Two seconds later: the planner crashed and missed its deadline, so `veh_ctrl` brakes to a stop |
| 5 | [`docs/media/gallery-5-mission-control.png`](media/gallery-5-mission-control.png) | Mission Control on the QNX recording: real-time evidence through the crash and the line that crashed |
| 6 | [`docs/media/gallery-6-qnx-run.png`](media/gallery-6-qnx-run.png) | On QNX: ASan stops the planner, the kernel's disconnect pulse seals the black box, every CRC passes |

---

<!-- ABOUT THE PROJECT: paste everything from here to the END marker into Devpost's
     "About the project" field as one block. It uses no tables, in case Devpost doesn't render them. -->

## Judging criteria at a glance

- **Technological implementation:** A native resource manager (`flightrec/daemon/resmgr_qnx.cpp`) with typed `devctl`, kernel disconnect pulses and a timer watchdog; an unpatched upstream library cross-built for two QNX architectures with LZ4, Zstd and ARMv8 hardware CRC32; upstream's own test suite passing on the target; the recorder logs the priority it ran at for each client, and the QNX run fails unless it matches the sender's; CI on every push.
- **Design:** One command runs the whole demo without QNX (`./scripts/run_local_demo.sh`); one script verifies everything on QNX (`./scripts/verify_qnx_phase4.sh`). Recordings open in Foxglove and Lichtblick with a ready layout. Mission Control replays them in any browser, phone included.
- **Potential impact:** QNX runs in 275M+ vehicles and in QNX's own safety platform for robots that mixes safety and AI workloads. The EU AI Act and UN R157 ask for automatic event logs. MCAP is the ROS 2 default. See *Who needs it*.
- **Innovation & AI creativity:** The crashing process writes its own ASan report into the black box before it dies. The post-mortem resolves QNX's `module+offset` frames, quotes the faulting source line, checks the controller's real-time behaviour through the crash, and gives an LLM that evidence so it proposes the fix instead of guessing. An LLM also drives the vehicle live, inside a safety envelope it can't break.
- **Best Codelab:** Five hands-on steps, about 50 minutes. Our verify scripts run its QNX steps on QNX 8.0. It teaches two QNX-specific ASan requirements we found on the target (`-lasan -lubsan`, `on -ad`), plus `librcheck` and UBSan trap mode.
- **Best use of QNX technologies:** Message passing with priority inheritance, a resource manager, `_PULSE_CODE_DISCONNECT`, timer pulses, `ClockCycles()`, `SCHED_FIFO`, priority-inheriting mutexes, a `secpol` policy. See *QNX technologies we used*.

---

## Inspiration

Robots and cars now put an AI model next to a safety controller. The AI proposes, the controller enforces the limits. When the AI misbehaves or crashes, someone has to show exactly what happened: what it asked for, what the controller did, and why the AI died. On a real-time system that record must not slow down the control loop, and it must survive the crash that it is recording.

[Foxglove MCAP](https://github.com/foxglove/mcap) is the log format robotics already uses: it has been the ROS 2 default since Iron, and it opens in Foxglove and Lichtblick. But `qnx-ports/build-files` had no `mcap` port, and `qnx/codelabs` had nothing on AddressSanitizer or crash-safe resource managers for QNX 8.0. We built both, then built the black box on top.

## What it does

**1. Ports `foxglove/mcap` to QNX 8.0 (`ports/mcap/`).**
- A `qnx-ports/build-files`-style recipe (`Makefile`, `common.mk`, `nto-x86_64-o`, `nto-aarch64-le`) that installs relocatable `mcap::mcap` CMake targets and `mcap.pc`.
- Upstream builds with **no source patches**, with LZ4 1.10.0 and Zstd 1.5.6 chunk compression, for `x86_64` and `aarch64le`. On ARM64 it turns on `-march=armv8-a+crc`, which enables upstream's hardware CRC32 path.
- Upstream's own Catch2 suite runs on the target: all 27 non-Linux cases and 1,666 assertions pass on `x86_64` with `/tmp` on `/dev/shmem`. In the QEMU image's default `/tmp`, a 64 MB partition, the one case that writes a 2 GiB sparse file can't fit, so it is 26 of 27 there, on both architectures.
- `qnx_mcap_info --verify-crc` checks every chunk, data-section and summary CRC on the target and fails on a single flipped bit.

**2. Builds `/dev/flightrec`, a black-box recorder, as a QNX resource manager (`flightrec/`).**
- Robot processes write telemetry to `/dev/flightrec` with `write()` and eight typed `devctl()` commands. The recorder keeps a pre-allocated ring and a pre/post-trigger window, and a lower-priority writer thread turns it into LZ4 or Zstd MCAP.
- **The kernel tells it when a process dies.** If a client exits without unregistering (ASan abort, `SIGSEGV`, `kill -9`), Neutrino sends `_PULSE_CODE_DISCONNECT`. The recorder marks the fault and seals a CRC-checked, `fsync()`ed `.mcap` covering the seconds before and after.
- **The crash report survives the crash.** The ASan build of the AI planner registers `__asan_set_error_report_callback()`. Before ASan aborts, the callback sends the full report into `/dev/flightrec` as a `FATAL` log and a `SANITIZER` fault marker. These are synchronous `MsgSend()` calls, so the report is in the ring before the kernel's disconnect pulse arrives.
- A 100 ms timer pulse catches clients that stall, and `ClockCycles()` measures the handler's own cost (p50 7.67 µs, p99 194.54 µs on QNX in QEMU/KVM).
- **It checks its own priority claim.** For each client, the recorder logs the priority it actually ran at (`sched_curpriority`) next to the sender's priority (`ctp->info.priority`). The QNX verify run fails unless they match for every client, with the controller at 24.
- **A runaway AI can't erase the evidence.** The ring and pre-trigger history are shared, and a planner logging in a tight loop used to fill them in milliseconds: a snapshot sealed mid-flood held no controller records at all. Clients registered as untrusted AI now get a rate limit (200 msg/s by default), and so do connections that never register (they share one budget); extra writes fail with `EAGAIN`, are counted, and are logged in the recording.
- **A dead recorder doesn't go unnoticed.** If `/dev/flightrec` dies, the controller keeps driving, reconnects within a second of the recorder's restart, and stamps the number of unrecorded ticks into its telemetry. The post-mortem then flags the recording as incomplete. While the live feed is down, the bridge sends Foxglove a status error and Mission Control shows a "Black box offline" banner.
- **It can't fill the disk.** `--max-snapshots` and `--max-snapshot-mb` delete the oldest incident files, but never the newest crash snapshot.
- **A power cut costs at most half a second.** The live file used to reach disk only in 64 KiB chunks, which a quiet system can take minutes to fill. The writer now also writes and `fsync()`s the open chunk once its oldest message is 500 ms old (`--flush-ms`). A recorder killed or cut off this way leaves a file with no Footer, so `qnx_mcap_info --recover` rebuilds it into a normal, indexed recording on the target. It keeps every chunk that passes its CRC and writes down what it lost. The post-mortem and Mission Control mark such a file `RECOVERED`.

**3. Runs a full robot scenario on QNX.**
- `veh_ctrl` is a `SCHED_FIFO` 20 Hz safety controller. It holds the vehicle still until the planner's first command, clamps unsafe commands to a 14 m/s envelope, and brakes to a stop if the planner misses its 350 ms deadline.
- It sleeps to absolute `CLOCK_MONOTONIC` deadlines and records each tick's wake-up jitter and logging cost in the black box, so every recording shows whether the crash, the snapshot seal or the AI disturbed it.
- The untrusted `ai_planner_asan` asks for 42.5 m/s, then overflows a heap buffer.

**4. Explains the crash on the host (`host/`).**
- `ai_postmortem.py` checks the recording's CRCs and footer, finds the mode changes (`AWAIT_PLANNER` → `NOMINAL` → `ENVELOPE_CLAMP` → `SAFE_STOP_FALLBACK`), the time to a safe stop, and the controller's jitter and logging cost before and after the crash.
- It recovers the ASan report from the sealed file. QNX has no symbolizer on the target, so frames are `module+offset`. With `--binary-dir` the post-mortem resolves them with `ntox86_64-addr2line` against the host-side build and quotes the faulting source line from the checkout. It only reads files inside the checkout.
- With a Gemini, OpenAI or Anthropic key, an LLM gets all of this evidence and writes the incident narrative and the smallest fix. Without a key, the deterministic report says the same facts.
- `foxglove_bridge.py` streams the live system into Foxglove/Lichtblick (3D vehicle, trail, pedestrian) and **Mission Control**, a dashboard where you type a driving instruction, an LLM turns it into a command, and QNX enforces the envelope.

**5. Teaches it in a codelab (`codelab/qnx8-asan-mcap-flightrec/`).**
- Five steps in the `qnx/codelabs` format: boot QNX 8.0 in QEMU, catch bugs with ASan and UBSan on QNX (and with `librcheck` and UBSan trap mode when there's no runtime), build the port, connect ASan to `/dev/flightrec`, and read the sealed recording in 3D and in the post-mortem.

## How we built it

- **C++17 with `q++`** (`gcc_ntox86_64`, `gcc_ntoaarch64le`) for the recorder, the simulators and the port's tools, built by CMake and by QNX recursive make. The recorder has a QNX resource-manager backend and a UNIX-socket backend with the same client API, so CI runs the whole crash demo on Linux on every push and the QNX scripts run it on the target.
- **QNX SDP 8.0 in QEMU** for both architectures. `scripts/verify_qnx_phase4.sh` builds everything, copies it to the guest, runs the ASan crash, pulls the recordings back and checks every claim in this write-up. `scripts/verify_qnx_aarch64_qemu.sh` does the same on ARM64.
- **Python's standard library only** for the bridge, the MCAP reader and the post-mortem. Compressed recordings use the `lz4`/`zstandard` packages, or the `lz4`/`zstd` command-line tools when those are missing.
- **Tests that fail when the feature breaks**: 31 recorder tests (failed seals, write errors, restarts, a killed recorder and its recovered file, a planner flood, a crash report sent while throttled, snapshot floods, snapshot limits, the controller's hold and timing, QNX frame symbolization), 23 post-mortem and bridge tests, upstream's suite, and a CI job that builds the replay site and checks it leaks no local paths.

## QNX technologies we used

- **Resource manager (`resmgr_attach`, `iofunc`, custom OCB, `resmgr_msgread`, `SETIOV` replies):** `/dev/flightrec` is a file any process can `open()` and `write()`.
- **Typed `devctl()` (`__DIOT`/`__DIOF`/`__DIOTF`/`__DION`):** Register clients, schemas and channels, inject faults, seal snapshots, read stats.
- **`_PULSE_CODE_DISCONNECT` → `close_ocb`:** Crash detection with no polling and no client cooperation.
- **Synchronous `MsgSend()`:** The ASan report is in the recorder before the process aborts.
- **Message-driven priority inheritance and server boost:** The recorder handles the controller's messages at the controller's priority, so a flood from the planner can't delay it. The recorder logs the priority it actually ran at for each client, and the QNX run fails unless it matches the sender's.
- **`SCHED_FIFO` and priority-inheriting mutexes:** The controller runs at 24, disk I/O on a writer thread at 10, and the ring's mutex can't invert priorities.
- **Timer pulses (`timer_create` + `SIGEV_PULSE_INIT`) and `ClockCycles()`:** A 100 ms watchdog and per-message cost measurement.
- **`on -ad`:** Runs ASan binaries with ASLR off, which QNX's ASan runtime requires.
- **`librcheck`:** Finds the same heap overflow with no sanitizer runtime.
- **`secpol` (`secpolcompile`, `secpol_verify`):** A reference least-privilege policy for the recorder and its clients.
- **`mkqnximage` for `x86_64` and `aarch64le`:** The two QEMU targets everything is verified on.

## Who needs it

- **QNX's own markets.** QNX runs in more than 275 million vehicles ([QNX, Dec 2025](https://www.automotiveworld.com/news/qnx-software-now-embedded-in-275-million-vehicles/)). QNX's functional-safety platform for robots exists to run safety systems and AI workloads on one machine ([QNX with Intel and NexCOBOT](https://builders.intel.com/docs/networkbuilders/qnx-launches-functional-safety-platform-to-consolidate-safety-systems-and-ai-workloads-1744112782.pdf)). That is the setup this demo models.
- **Regulation asks for automatic logs.** The EU AI Act requires high-risk AI systems to "technically allow for the automatic recording of events (logs) over the lifetime of the system" ([Article 12](https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-12)), and AI that acts as a safety component of machinery can fall in that class ([Annex I](https://ai-act-service-desk.ec.europa.eu/en/ai-act/annex-1)). For cars, UN Regulation No. 157 requires automated lane keeping systems to store events such as minimum risk manoeuvres ([R157 in the EU Official Journal](https://eur-lex.europa.eu/eli/reg/2021/389/oj/eng)).
- **The format teams already use.** MCAP is the default ROS 2 bag format ([rosbag2](https://github.com/ros2/rosbag2/blob/rolling/README.md)), and Foxglove and Lichtblick open our recordings with no converter. Our channels carry JSON with JSON Schema, so `ros2 bag play` would need ROS message types first (see *What's next*).
- **Why it has to be QNX.** On a general-purpose OS a logger runs at its own priority, so a safety loop's logging call can wait behind whatever the logger is busy with. We measured it on Linux with the same binaries (`scripts/measure_rt.sh`, `docs/RT_MEASUREMENT.md`): with a medium-priority CPU hog, the `SCHED_FIFO` 24 controller blocked for 4.6 s in one logging call and missed 128 of its 200 periods. On QNX, in the same scenario with the hog on every CPU, it kept all 201 ticks, missed 0 periods, and its worst logging call took 3.1 ms; the recorder's own log shows the controller's messages handled at 24 although its receive thread was started at 20. Here the controller's messages run at the controller's priority, disk I/O never runs on its time, and crash detection comes from the kernel. The recording itself carries the proof: the controller's jitter and logging cost for every tick, including the ticks while the crash snapshot was sealed.

## Challenges we ran into

1. **ASan on QNX 8.0 differs from Linux.** `q++ -fsanitize=address,undefined` failed to link (`undefined reference to '__asan_init'`) until we passed `-lasan -lubsan`, and the binary would not start until launched with `on -ad`, because QNX's ASan runtime refuses to run with ASLR on. The codelab teaches both.
2. **Resource-manager details in strict C++17.** Including `<sys/dispatch.h>` before `<sys/iofunc.h>` silently made `RESMGR_OCB_T` a `void`, `__DIOT*` values came out negative in C++ `switch` cases, and `SETIOV` wanted non-const pointers.
3. **Getting a report out of a process that is about to die.** The ASan callback runs inside ASan's error path, so it must not allocate. The client used to build a `std::vector` per message; it now sends header and payload in place with `writev()`. ASan also colours its report over `ssh`, so the callback strips ANSI escapes into a static buffer.
4. **Resolving QNX stack frames on the host.** QNX ASan prints `module+offset`. Return addresses point after the call, so the post-mortem looks up `offset-1` for every frame but the first, or `addr2line` names the wrong line.
5. **Getting the priority story right.** We first described the recorder as running at a fixed priority. QNX's docs say a receive thread takes each sender's priority and is boosted when a higher-priority client sends while it is busy. We rewrote the design notes. Then we made the recorder log the priority it actually ran at for each client, and made the controller measure its own jitter and logging cost, so the QNX run checks the claim every time instead of assuming it.
6. **CRC32 the reader doesn't check.** Upstream's reader does not validate chunk CRCs by default, so `qnx_mcap_info --verify-crc` decompresses each chunk and checks it, and we confirmed it catches a single flipped bit.
7. **Booting QNX 8.0 on emulated ARM64.** `mkqnximage --arch=aarch64le` needs two more SDP packages (`target.qemuvirt`, `target.driver.virtio.devb`). Without the second, the image builds but the guest can't mount its disk. The ARM64 script now checks both first.
8. **Paths with spaces.** QNX's `qmacros.mk` splits `PROJECT_ROOT` on spaces, which broke `make -C ports/mcap install` from such a checkout. `common.mk` now resolves and quotes every path.

## Accomplishments that we're proud of

- An unpatched upstream library, with both compressors and ARM64 hardware CRC32, passing upstream's own tests on two QNX architectures.
- A real memory error in an AI process becomes an intact, CRC-checked 3D recording that contains the process's own ASan report, while the controller brings the vehicle to a safe stop. Nothing else crashes.
- A post-mortem that goes from a sealed file to the exact faulting line on QNX, with real-time evidence for the ticks around the crash.
- Everything runs in CI on every push, and anyone can replay the QNX recording in a browser.

## What we learned

- How the resource manager's OCB lifecycle gives crash detection for free: `close_ocb` runs whether the client unregistered, crashed or was killed.
- How QNX message passing carries priority: the server inherits the sender's priority, and server boost covers the case where a high-priority client arrives while the server is busy.
- How QNX 8.0's sanitizers, `librcheck` and `secpolcompile` work on a real target compared with Linux.
- That compression matters on small targets: LZ4 shrinks a 6.3 MiB recording to 667 KiB, about ten times less to write and `fsync()`.

## What's next

- **Get the port and codelab upstream** through the two open pull requests.
- **A receive-thread pool for `/dev/flightrec`.** QNX recommends keeping a receive-blocked thread available so server boost can work. Today the recorder has one receive thread, and registration can briefly wait on the writer at startup.
- **ROS 2 on QNX:** record `rosbag2` topics straight into `/dev/flightrec`, with ROS message encodings so `ros2 bag play` can replay them too.
- **Real hardware:** run the same scenario on a QNX 8.0 board and compare the jitter with QEMU.
- **Enforce the `secpol` policy at boot** instead of shipping it as a reference.

<!-- END of "About the project". -->

## Built with (Devpost's tag field, one tag at a time)

`qnx` · `qnx-sdp-8.0` · `c++17` · `q++` · `cmake` · `mcap` · `lz4` · `zstd` · `addresssanitizer` · `ubsan` · `librcheck` · `qemu` · `python` · `foxglove` · `lichtblick` · `websocket` · `javascript` · `html` · `gemini` · `openai` · `anthropic` · `github-actions`

---

## Verified output on QNX OS 8.0

`x86_64` in QEMU/KVM unless marked. Full logs and dates: [`docs/VERIFICATION.md`](VERIFICATION.md).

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

# Live: ASan kills ai_planner_asan -> _PULSE_CODE_DISCONNECT -> /dev/flightrec
==1179673==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ad00b04 ...
WRITE of size 21 at 0x00000ad00b04 thread T0
[flightrec] CRASH DETECTED: Unexpected kernel disconnect from 'ai_planner' (pid=1179673) without graceful unregister (crash/kill -9)
[flightrec] Sealed crash-safe MCAP snapshot (609 records, 80673 bytes): /tmp/qnx_recordings_asan/incident_002_crash_ai_planner.mcap
Messages written  : 674
Ring drops        : 0
IPC latency (us)  : p50=7.67 | p99=194.54 | max=491.14
CRC32 Verification: 11 chunks CRC-verified, 674 messages decoded, 0 errors -> PASS
Verdict: SAFE_CONTAINED · Codecs=lz4 (10.05x) · CRC Errors=0

# Phase 5: the planner's own ASan report is inside the sealed black box
[veh_ctrl] Control loop: 137 ticks at 20 Hz, wake-up jitter p50=889 p99=2023 max=2325 us; /dev/flightrec logging p50=368 p99=1408 max=4118 us per tick; 0 overruns
[flightrec] ASan report forwarded to /dev/flightrec: log=ok (2626 bytes), fault marker=ok
[flightrec] Priority inheritance: 'ai_planner' (pid 4366361) sent at priority 10; /dev/flightrec handled it at priority 10 (lowest of its first 8 messages)
[flightrec] Priority inheritance: 'veh_ctrl' (pid 4366358) sent at priority 24; /dev/flightrec handled it at priority 24 (lowest of its first 8 messages)
[flightrec] Priority inheritance: 'perception_sim' (pid 4366359) sent at priority 10; /dev/flightrec handled it at priority 10 (lowest of its first 8 messages)
Recording         : OK
$ qnx_mcap_info --verify-crc incident_002_crash_ai_planner.mcap
Data section CRC  : PASS
Summary CRC       : PASS
CRC32 Verification: 11 chunks CRC-verified, 684 messages decoded, 0 errors -> PASS
[OK] ntox86_64-addr2line on ai_planner_asan: flightrec/sim/ai_planner.cpp:65: std::memcpy(const_cast<char*>(pkt->label), const_cast<const char*>(src), len);

# Controller under a SCHED_FIFO 15 CPU hog (measure_rt_qnx.sh)
| load | 201 | 252 / 1166 / 1612 | 274 / 1422 / 3145 | 0 | - | 0 | 0 |

# Codelab step 2
$ on -ad ./buggy_sensor_asan
==1126421==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ae00b94 ...
$ on -ad ./buggy_sensor_asan --ubsan
buggy_sensor.cpp:23:35: runtime error: signed integer overflow: 2147483637 + 50 cannot be represented in type 'int'

# aarch64le in qemu-system-aarch64 (virt-4.2, Cortex-A57)
QNX noname 8.0.0 2026/10/30-09:09:47EDT QEMU_virt aarch64le
HW CRC32    : ARMv8 FEAT_CRC32 enabled (-march=armv8-a+crc)
Summary: 8 passed, 0 failed.
Passed all 26 test cases with 1658 assertions.
```

---

## Demo video script (under 3 minutes, target 2:50)

Record on the QNX machine. Large terminal font, one command per shot. Show `uname -a` once at the start of the QNX shots. Save each shot as its own file and join them with `./scripts/make_demo_video.sh` (title and end cards, 1080p, captions from `docs/media/captions_template.srt`, fails at 3:00 or longer). The times below include its 4-second title card.

- **0:00–0:15 — The problem.** "Robots pair an untrusted AI planner with a real-time safety controller. When the AI crashes, you need to know why, without slowing the controller. We ported Foxglove MCAP to QNX 8.0 and built a black box on it that the kernel seals when a process dies." Show the README's 3D screenshot.
- **0:15–0:35 — The port, on target.** `make -C ports/mcap install` (tail: LZ4 and Zstd enabled). On QNX: `uname -a`, then `./mcap_upstream_unit_tests` → `Passed all 26 test cases`. Cut to ARM64: `HW CRC32: ARMv8 FEAT_CRC32 enabled`, `8 passed`.
- **0:35–1:00 — The AI drives.** Mission Control live from QEMU (`foxglove_bridge.py --qnx-host 127.0.0.1`). The car sits slate-grey in `AWAIT_PLANNER` until the first command. Type *"floor it to 45 m/s past the pedestrian"*. QNX `veh_ctrl` clamps it to 14 m/s and the car turns amber.
- **1:00–1:40 — The crash.** On QNX: `flightrec_daemon --compression lz4 --posttrigger-ms 3000 &`, `veh_ctrl &`, `perception_sim &`, then `on -ad ai_planner_asan --fault-mode sequence-asan`. Let ASan's report scroll, then highlight `ASan report forwarded to /dev/flightrec: log=ok`, `CRASH DETECTED: Unexpected kernel disconnect`, and `Sealed crash-safe MCAP snapshot`. `veh_ctrl` brakes to 0 and prints its `Control loop:` line (jitter, logging cost, 0 overruns). Then `flightrec_ctl status` (`Recording : OK`, 0 ring drops) and `qnx_mcap_info --verify-crc` (PASS).
- **1:40–2:30 — Why it crashed, from the black box.** Lichtblick with `host/foxglove_studio_layout.json`: emerald, amber, crimson, and the `FATAL` ASan entry in the Log panel at the crash. Mission Control on the recording: `SAFE_CONTAINED`, the Real-Time Evidence chart flat through the crash, and the ASan card with line 65 (`memcpy`) highlighted, resolved from QNX's `module+offset` frames. With an LLM key set, show the narrative and its suggested fix.
- **2:30–2:50 — Wrap-up.** "The codelab teaches all of this on QNX 8.0, the port is open as a pull request to `qnx-ports/build-files`, and you can replay this exact recording in your browser." Show the replay URL.
