# `qnx-mcap`: Foxglove MCAP for QNX OS 8.0, and a crash-safe flight recorder built on it

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![CI](https://github.com/cosmoh8sgrass/flightrec/actions/workflows/ci.yml/badge.svg)](https://github.com/cosmoh8sgrass/flightrec/actions/workflows/ci.yml)
[![Target](https://img.shields.io/badge/Target-QNX_SDP_8.0_(x86__64_%7C_aarch64le)-00a8e8.svg)](#build-and-run-on-qnx-os-80)
[![Upstream](https://img.shields.io/badge/Upstream-foxglove%2Fmcap-6f42c1.svg)](https://github.com/foxglove/mcap)

This repository does two things on QNX OS 8.0:

1. **Ports [foxglove/mcap](https://github.com/foxglove/mcap)**, the log format used by ROS 2 and Foxglove, as a `qnx-ports/build-files`-style recipe (`ports/mcap/`). It builds with LZ4 and Zstd for `x86_64` and `aarch64le`, needs no source patches, and passes upstream's own test suite on the target.
2. **Uses that port to build `/dev/flightrec`**, a QNX resource manager that records robot telemetry. When a process crashes, it seals a CRC-checked `.mcap` covering the seconds before and after the crash. If AddressSanitizer killed the process, the recording also holds ASan's own report, so the post-mortem can point at the line that broke.

A hands-on [codelab](codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md) teaches the QNX parts: ASan and UBSan on QNX 8.0, crash detection with `_PULSE_CODE_DISCONNECT`, and recording to MCAP.

**Start here**

| To see | Go to |
| :--- | :--- |
| What ran on QNX 8.0, with numbers | [Results on QNX OS 8.0](#results-on-qnx-os-80), then the run logs in [docs/VERIFICATION.md](docs/VERIFICATION.md) |
| The demo on QNX 8.0 in under 3 minutes | [the video](https://youtu.be/COVYAFDfOWM) |
| The QNX recording replayed in your browser, nothing to install | [flightrec.pages.dev](https://flightrec.pages.dev) |
| The one script that checks every claim on QNX | [`scripts/verify_qnx_phase4.sh`](scripts/verify_qnx_phase4.sh) |
| The demo without QNX, in about 2 minutes | [`./scripts/run_local_demo.sh`](#without-qnx-linux-or-wsl2-about-2-minutes) |
| The tutorial | [the codelab](codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md) |
| The upstream pull requests | the port: [qnx-ports/build-files#383](https://github.com/qnx-ports/build-files/pull/383); the codelab: [qnx/codelabs#156](https://github.com/qnx/codelabs/pull/156) |
| How it fits together | [Architecture](#architecture) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |

![QNX 8.0 recording in 3D: ego vehicle clamped to 14.0 m/s while the untrusted planner asks for 42.5 m/s](codelab/qnx8-asan-mcap-flightrec/img/qnx8-3d-envelope-clamp.png)

![Mission Control replaying the crash snapshot sealed on QNX 8.0: the controller's timing through the crash, and the ASan report recovered from the black box with the faulting line](codelab/qnx8-asan-mcap-flightrec/img/mission-control.png)

- **Target:** QNX SDP 8.0 on `x86_64` (QEMU/KVM) and `aarch64le` (`qemu-system-aarch64`)
- **Toolchain:** `q++` / `qcc` (`gcc_ntox86_64`, `gcc_ntoaarch64le`, C++17), CMake 3.16+, QNX recursive make (`qconfig.mk` / `qtargets.mk`)
- **Upstream:** `foxglove/mcap` at commit `9207fbdd4630e3c0681c52ab8a223187a9084ce5` (library v2.2.0)

---

## What the demo shows

Four processes run on QNX: a safety controller (`veh_ctrl`), a perception simulator, an untrusted AI planner, and `/dev/flightrec`.

1. `veh_ctrl` holds the vehicle still until the planner's first command. The planner then asks for **42.5 m/s**. `veh_ctrl` clamps the vehicle to **14.0 m/s** and logs an `ENVELOPE_BREACH`.
2. The planner then overflows a heap buffer. **ASan catches it.** Before ASan aborts the process, the planner sends ASan's full report into `/dev/flightrec` (a `FATAL` log plus a `SANITIZER` fault marker).
3. The planner dies. The QNX kernel delivers **`_PULSE_CODE_DISCONNECT`** to `/dev/flightrec`, which seals `incident_002_crash_ai_planner.mcap`. The ASan report is already inside it.
4. `veh_ctrl` sees the planner miss its 350 ms deadline and **brakes to a stop**. Nothing else crashes. Its 20 Hz loop records its own wake-up jitter and logging cost through all of this, so the recording shows whether the crash or the seal disturbed it.
5. On the host, the recording opens in Foxglove or Lichtblick in 3D. The AI post-mortem reads the sealed file and names the memory error, the time to stop and the line that crashed. On QNX, where ASan frames are `module+offset`, it resolves them with `ntox86_64-addr2line` against the host-side build and quotes the faulting source line.

## Who needs this

Robots and cars now put an AI model next to a safety controller: the AI proposes, the controller enforces limits. When the AI misbehaves or crashes, someone has to show what happened, and more and more often the law asks for that record.

- **QNX's own markets.** QNX runs in more than 275 million vehicles ([QNX, Dec 2025](https://www.automotiveworld.com/news/qnx-software-now-embedded-in-275-million-vehicles/)), and QNX's functional-safety platform for robots exists to run safety systems and AI workloads on one machine ([QNX with Intel and NexCOBOT](https://builders.intel.com/docs/networkbuilders/qnx-launches-functional-safety-platform-to-consolidate-safety-systems-and-ai-workloads-1744112782.pdf)). That is the setup this demo models.
- **Regulation asks for automatic logs.** The EU AI Act requires high-risk AI systems to "technically allow for the automatic recording of events (logs) over the lifetime of the system" ([Article 12](https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-12)). AI that acts as a safety component of machinery, such as a vision system that safe-stops a robot cell, can fall in that class ([Annex I](https://ai-act-service-desk.ec.europa.eu/en/ai-act/annex-1)). For cars, UN Regulation No. 157 requires automated lane keeping systems to store occurrences such as minimum risk manoeuvres in a Data Storage System for Automated Driving ([R157 as published in the EU Official Journal](https://eur-lex.europa.eu/eli/reg/2021/389/oj/eng)).
- **The format teams already use.** MCAP has been the default ROS 2 bag format since ROS 2 Iron ([rosbag2](https://github.com/ros2/rosbag2/blob/rolling/README.md)), and the recordings open in Foxglove and Lichtblick with no converter. The channels carry JSON with JSON Schema, so ROS 2 tools such as `ros2 bag play` would need ROS message types first.

`/dev/flightrec` is that record for a QNX system: always on, sealed by the kernel when a process dies, CRC-checked, and holding the crashed process's own explanation.

## Why it needs a real-time OS

- **The AI can't slow down the controller's logging.** A `write()` to `/dev/flightrec` is a synchronous QNX message, and the recorder's receive thread takes the priority of whoever sent it ([priority inheritance](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Priority_inheritance_messages.html)). `veh_ctrl`'s messages are handled at its `SCHED_FIFO` priority 24 and the untrusted planner's at its own lower priority. Messages are received in priority order, and when the controller sends while the recorder's receive thread is busy with the planner, the kernel boosts that thread to 24 at once ([server boost](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Server_boost.html)). A flood from the planner can't queue ahead of the controller. The QNX recorder checks this on itself: for each client it reads its receive thread's running priority (`sched_curpriority`) while handling that client's messages and logs it next to the sender's priority, and `scripts/verify_qnx_phase4.sh` fails unless every client was handled at its own priority.
- **Disk I/O never runs on the controller's time.** Handling a message only copies it into a pre-allocated ring. Writes, `fsync()`, CRC32 and compression happen on a `SCHED_FIFO` priority 10 writer thread. The ring's mutex uses QNX's default priority inheritance ([mutexes](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/kernel_Mutexes.html)), so the writer can't keep a higher-priority thread waiting for long.
- **Measured on every run.** `veh_ctrl` sleeps to absolute `CLOCK_MONOTONIC` deadlines and records each tick's wake-up jitter and logging cost in the recording. The post-mortem and Mission Control report both, including the ticks after the crash while the snapshot is sealed and `fsync()`ed.
- **Crash detection comes from the kernel, not from polling.** Every client holds an open file descriptor to `/dev/flightrec`. When a client dies without unregistering, Neutrino tells the resource manager through `close_ocb`. It doesn't matter whether ASan, `SIGSEGV` or `kill -9` killed it.
- **The report gets out before the process dies.** `write()` and `devctl()` to a resource manager are synchronous `MsgSend()` calls. Once the ASan callback returns, the report is already in the recorder's ring.

## Architecture

```mermaid
flowchart LR
    subgraph QNX["QNX OS 8.0 (x86_64 QEMU / aarch64le)"]
        AI["ai_planner_asan<br/>(untrusted AI)"]
        PERC["perception_sim"]
        CTRL["veh_ctrl<br/>SCHED_FIFO 24, safety envelope"]
        FR["/dev/flightrec<br/>resource manager, runs at each sender's priority"]
        RING["pre-allocated ring<br/>+ pre/post-trigger window"]
        WR["MCAP writer thread<br/>SCHED_FIFO 10, fsync"]
        DISK[("flightrec_live_*.mcap<br/>incident_*.mcap")]

        AI -- "UDP commands" --> CTRL
        AI -- "write / devctl" --> FR
        AI -- "ASan report (error callback)" --> FR
        PERC -- "write / devctl" --> FR
        CTRL -- "write / devctl" --> FR
        AI -. "process dies: _PULSE_CODE_DISCONNECT" .-> FR
        FR --> RING --> WR
        WR -- "ports/mcap (LZ4 / Zstd)" --> DISK
    end

    subgraph HOST["Host"]
        BRIDGE["foxglove_bridge.py<br/>foxglove.websocket.v1"]
        STUDIO["Foxglove / Lichtblick 3D"]
        DASH["Mission Control :8080"]
        PM["ai_postmortem.py<br/>CRC check, root cause, optional LLM"]
    end

    WR -- "TCP mirror :9876" --> BRIDGE
    BRIDGE --> STUDIO
    BRIDGE --> DASH
    DISK -- "scp" --> PM --> DASH
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Results on QNX OS 8.0

| Check | Result |
| :--- | :--- |
| `make -C ports/mcap install` / `uninstall` | `x86_64` and `aarch64le`, LZ4 + Zstd detected, relocatable `mcapConfig.cmake` and `mcap.pc` |
| Upstream `foxglove/mcap` Catch2 suite on the target | 27 of 27 cases, 1,666 assertions, on `x86_64` with `/tmp` on `/dev/shmem`. With the QEMU image's default `/tmp`, a 64 MB qnx6 partition that can't hold the 2 GiB sparse file of one case, 26 of 27 on both architectures ([details](docs/VERIFICATION.md#why-the-upstream-suite-shows-26-of-27-on-qnx)) |
| `mcap_qnx_tests` on the target | 8/8. LZ4 8.11× and Zstd 12.11× on a 277-byte telemetry message mix |
| ARM64 hardware CRC32 | `HW CRC32: ARMv8 FEAT_CRC32 enabled`, all 8 tests pass in `qemu-system-aarch64` |
| Live ASan crash → `/dev/flightrec` | 674/674 messages, 0 ring drops, 3 snapshots sealed, `qnx_mcap_info --verify-crc` 0 errors, post-mortem `SAFE_CONTAINED` |
| `/dev/flightrec` handler + enqueue time (`ClockCycles()`) | p50 7.67 µs, p99 194.54 µs (QEMU/KVM) |
| Codelab: ASan, UBSan, UBSan trap mode, `librcheck` | All four catch their bug on the target |
| ASan report recorded in the sealed snapshot | On the target: `ASan report forwarded to /dev/flightrec: log=ok`, `qnx_mcap_info --topic /flightrec/logs` reads it back from the crash snapshot, and the post-mortem resolves its frames itself: `[OK] ntox86_64-addr2line on ai_planner_asan: flightrec/sim/ai_planner.cpp:65: std::memcpy(...)`. The snapshot is committed in [`samples/qnx8-asan/`](samples/qnx8-asan/). Also checked in CI on every push (Linux) |
| Recording CRCs and recorder health | `qnx_mcap_info --verify-crc`: chunk, data-section and summary CRCs all pass on the live recording and the crash snapshot; `flightrec_ctl status` reports `Recording : OK` |
| Priority inheritance, checked by the recorder | Receive thread started at 20. `'veh_ctrl' ... sent at priority 24; /dev/flightrec handled it at priority 24`; `perception_sim` and `ai_planner` 10 and 10 |
| Controller under a `SCHED_FIFO` 15 CPU hog | QNX: **201 of 201 ticks, 0 missed periods**, worst logging call 3.1 ms. Linux, same binaries: 128 of 200 periods missed, one logging call blocked 4.6 s ([RT_MEASUREMENT.md](docs/RT_MEASUREMENT.md)) |
| `veh_ctrl`'s own loop during the crash demo | `Control loop: 137 ticks at 20 Hz, wake-up jitter p50=889 p99=2023 max=2325 us; /dev/flightrec logging p50=368 p99=1408 max=4118 us per tick; 0 overruns` |
| Untrusted planner flood; recorder killed and restarted | 560,196 of 561,884 flood writes refused (`EAGAIN`), controller missed nothing; after `SIGKILL`, `veh_ctrl` re-registered: `/dev/flightrec back after 2000 ms; 41 ticks were not recorded` |

Full table, run logs and dates: [docs/VERIFICATION.md](docs/VERIFICATION.md).

## Try it

### Without QNX (Linux or WSL2, about 2 minutes)

Builds the port and the recorder for the host, runs the same multi-process crash demo against a UNIX-socket transport, checks the recordings, and runs the tests that need no QNX target:

```bash
./scripts/run_local_demo.sh
```

CI runs these on every push, plus the LZ4/Zstd build, the live ASan crash and upstream's test suite ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

To look at a real QNX recording without a target, open the crash snapshot sealed on QNX OS 8.0 in [`samples/qnx8-asan/`](samples/qnx8-asan/) (drag it into Foxglove or Lichtblick, or replay it into Mission Control):

```bash
python3 host/foxglove_bridge.py --replay samples/qnx8-asan/incident_002_crash_ai_planner.mcap \
  --report-json samples/qnx8-asan/crash_report.json
```

### Build and run on QNX OS 8.0

Needs a Linux or WSL2 host with QNX SDP 8.0 (free non-commercial [QNX Everywhere](https://www.qnx.com/products/everywhere/) license) and QEMU.

```bash
source ~/qnx800/qnxsdp-env.sh

# 1. Cross-compile LZ4, Zstd, the MCAP port and /dev/flightrec (x86_64, aarch64le or all)
./scripts/build_qnx_compression.sh x86_64

# 2. Build and boot a QNX 8.0 QEMU image (SSH on 2222, MCAP mirror 9876, planner UDP 15555)
mkdir -p ~/qnx-qemu && cd ~/qnx-qemu
[ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519
mkqnximage --type=qemu --arch=x86_64 --ssh-ident="$HOME/.ssh/id_ed25519.pub" --build
cd - && ./scripts/run_qemu_qnx.sh ~/qnx-qemu

# 3. In a second terminal: port recipe, upstream tests, live ASan crash demo, CRC check, post-mortem
./scripts/verify_qnx_phase4.sh

# 4. View: replay a recording into Foxglove/Lichtblick (ws://127.0.0.1:8765) and Mission Control (http://127.0.0.1:8080)
python3 host/foxglove_bridge.py \
  --replay "$(ls -t recordings/qnx8-asan-run/flightrec_live_*.mcap | head -n 1)" \
  --report-json recordings/qnx8-asan-run/report.json
```

In Foxglove Studio or [Lichtblick](https://github.com/lichtblick-suite/lichtblick), import [`host/foxglove_studio_layout.json`](host/foxglove_studio_layout.json) and connect to `ws://127.0.0.1:8765`, or drag a `.mcap` file in. For the port recipe alone, see [`ports/mcap/README.md`](ports/mcap/README.md). For ARM64, see `scripts/verify_qnx_aarch64_qemu.sh`.

## Where QNX 8.0 is used

| QNX mechanism | Files and symbols |
| :--- | :--- |
| **Resource manager** | `flightrec/daemon/resmgr_qnx.cpp`: `dispatch_create_channel`, `resmgr_attach("/dev/flightrec")`, `iofunc_func_init`, `iofunc_attr_init`, custom `IOFUNC_OCB_T` (`ocb_calloc` / `ocb_free`), `resmgr_msgread`, `SETIOV` |
| **Typed `devctl()` IPC** | `flightrec/include/flightrec/protocol.h`: 8 commands built with `__DIOT`, `__DIOF`, `__DIOTF`, `__DION` (`DCMD_FLIGHTREC_*`) |
| **Kernel crash detection** | `resmgr_qnx.cpp`: `flightrec_close_ocb`, reached through `_PULSE_CODE_DISCONNECT` when a client dies without `DCMD_FLIGHTREC_UNREGISTER_CLIENT` |
| **Sanitizer report into the recorder** | `flightrec/include/flightrec/sanitizer_report.hpp`: `__asan_set_error_report_callback`, allocation-free `writev()` + `devctl()` from inside the ASan error path |
| **Message-driven priority inheritance** | `resmgr_qnx.cpp`: `ctp->info.priority` (sender) against `pthread_getschedparam` → `sched_curpriority` (the recorder's running priority), logged per client; `scripts/check_priority_inheritance.py` fails the QNX run unless they match |
| **Watchdog timer pulse** | `resmgr_qnx.cpp`: `pulse_attach`, `message_connect`, `SIGEV_PULSE_INIT`, `timer_create(CLOCK_MONOTONIC)` (100 ms) |
| **Real-time scheduling and syspage** | `resmgr_qnx.cpp`, `mcap_sink.cpp`, `veh_ctrl.cpp`: `pthread_setschedparam(SCHED_FIFO)`, `ClockCycles()`, `SYSPAGE_ENTRY(qtime)->cycles_per_sec`, `_syspage_ptr->num_cpu` |
| **Port packaging** | `ports/mcap/common.mk`, `CMakeLists.txt`, `qnx.nto.toolchain.cmake`: `qconfig.mk` / `qtargets.mk`, relocatable `mcap::mcap` export and `mcap.pc`, `-march=armv8-a+crc` on `aarch64le` (SDP 8.0's `<aarch64/syspage.h>` has no runtime CRC32 flag) |
| **Security policy (reference)** | `flightrec/qnx/flightrec.secpol` (compiles with `secpolcompile`), `secpol_verify.cpp`, `flightrec.build` (`mkifs` snippet). Not pushed at boot in the demo image |

## Repository layout

```text
ports/mcap/        qnx-ports/build-files-style recipe, CMake/pkg-config packaging, qnx_mcap_info, tests
flightrec/         /dev/flightrec resource manager, client SDK, demo processes, secpol, buildfile, tests
host/              Foxglove bridge, Mission Control, AI post-mortem, LLM planner, tests (Python stdlib only)
codelab/           QNX 8.0 codelab with its buggy_sensor.cpp exercise and screenshots
samples/qnx8-asan/ Crash snapshot sealed on QNX OS 8.0 with its ASan report, post-mortem and symbolized frames
scripts/           Fetch, cross-build, QEMU, deploy, and the QNX verification sweeps
docs/              Architecture, deploy guide, verification log, upstream PR text, Devpost text
```

## License

Apache License 2.0, see [LICENSE](LICENSE). Upstream `foxglove/mcap` is also Apache-2.0. Mission Control is set in IBM Plex, whose font files in [`host/dashboard/fonts/`](host/dashboard/fonts/) are under the SIL Open Font License 1.1.
