# Architecture: `qnx-mcap` & `/dev/flightrec`

## System Overview

```mermaid
flowchart LR
    subgraph QNX["QNX Neutrino RTOS 8.0 (x86_64 QEMU / aarch64le Pi 5)"]
        AI["ai_planner (Untrusted / secpol sandboxed)"]
        PERC["perception_sim (3D Corridor & Obstacles)"]
        CTRL["veh_ctrl (SCHED_FIFO prio 24, Simplex Envelope)"]
        FR["/dev/flightrec Resource Manager (IPC prio 20)"]
        RING["Pre-allocated Ring Queue + Rolling Black-Box Window"]
        WR["MCAP Writer Thread (SCHED_FIFO prio 10, DurableFileWriter fsync)"]
        DISK[("incident_*.mcap + flightrec_live_*.mcap")]

        AI -- "UDP cmd (15555)" --> CTRL
        AI -- "open/devctl/write (/dev/flightrec)" --> FR
        PERC -- "open/devctl/write (/dev/flightrec)" --> FR
        CTRL -- "open/devctl/write (/dev/flightrec)" --> FR
        AI -. "_PULSE_CODE_DISCONNECT -> close_ocb()" .-> FR
        FR -- "Zero-alloc push" --> RING
        RING --> WR
        WR -- "foxglove/mcap C++17 port" --> DISK
    end

    subgraph HOST["Host PC (Windows / macOS / Linux)"]
        BRIDGE["host/foxglove_bridge.py (foxglove.websocket.v1)"]
        STUDIO["Foxglove Studio (3D + Plot + Log)"]
        DASH["Mission Control Dashboard (http://127.0.0.1:8080)"]
        ANALYZER["host/ai_postmortem.py (MCAP CRC + Root-Cause AI)"]
    end

    WR -- "Non-blocking TCP Mirror (9876)" --> BRIDGE
    BRIDGE -- "ws://127.0.0.1:8765" --> STUDIO
    BRIDGE --> DASH
    DISK -- "scp / local replay" --> ANALYZER
    ANALYZER --> DASH
```

## Exact QNX 8.0 Files, APIs, and Verification Evidence

For hackathon reviewers verifying real QNX OS 8.0 usage:

| File | QNX 8.0 APIs / Mechanisms Used | Purpose |
| :--- | :--- | :--- |
| [0001-qnx8-aarch64-crc32.patch](../ports/mcap/patches/0001-qnx8-aarch64-crc32.patch) | `<sys/syspage.h>`, `SYSPAGE_ENTRY(cpuinfo)->flags`, `AARCH64_CPU_FLAG_CRC32` | Upstreamable QNX 8.0 AArch64 hardware CRC32 syspage patch for `foxglove/mcap` |
| [common.mk](../ports/mcap/common.mk) & [qnx.nto.toolchain.cmake](../ports/mcap/qnx.nto.toolchain.cmake) | `qconfig.mk`, `qmacros.mk`, `qtargets.mk`, `qcc`/`q++`, `gcc_ntox86_64`, `gcc_ntoaarch64le` | Official `qnx-ports/build-files` recursive Make + CMake cross-compilation port |
| [protocol.h](../flightrec/include/flightrec/protocol.h) | `<devctl.h>`, `__DIOT`, `__DIOF`, `__DIOTF`, `__DION` | 8 typed QNX `devctl()` IPC commands (`DCMD_FLIGHTREC_*`) |
| [resmgr_qnx.cpp](../flightrec/daemon/resmgr_qnx.cpp) | `dispatch_create_channel`, `resmgr_attach`, `iofunc_func_init`, `iofunc_attr_init`, `IOFUNC_OCB_T`, `iofunc_funcs_t` (`ocb_calloc`/`ocb_free`), `resmgr_msgread`, `SETIOV`, `_RESMGR_NPARTS`, `io_funcs.close_ocb` (`_PULSE_CODE_DISCONNECT`), `pulse_attach`, `message_connect`, `SIGEV_PULSE_INIT`, `timer_create(CLOCK_MONOTONIC)`, `pthread_setschedparam(SCHED_FIFO)`, `SYSPAGE_ENTRY(qtime)->cycles_per_sec` | Native QNX 8.0 `/dev/flightrec` Resource Manager with kernel-guaranteed client crash detection & 100 ms watchdog timer pulse |
| [mcap_sink.cpp](../flightrec/daemon/mcap_sink.cpp) | `mcap::IWritable` (`DurableFileWriter` + `fsync()`), `pthread_setschedparam(SCHED_FIFO)`, `_syspage_ptr->num_cpu` | Decoupled lower-priority MCAP serialization & crash-safe black-box snapshot sealing |
| [flightrec.secpol](../flightrec/qnx/flightrec.secpol) | `type`, `allow_attach`, `pathspace`, `prio`, `channel_connect`, `nonroot` (`secpolcompile` / `secpolpush`) | Least-privilege QNX 8.0 security policy isolating `ai_planner_t` |
| [flightrec.build](../flightrec/qnx/flightrec.build) | `mkifs` startup script, `waitfor /dev/flightrec` | Target image integration snippet for QNX 8.0 QEMU / Pi 5 |

## Why a Real-Time OS (QNX 8.0) Is Essential

1. **Deterministic Priority Isolation:** Telemetry disk writes (`fsync()`, chunk CRC32, compression) run at lower `SCHED_FIFO` priority (`10`) behind a pre-allocated ring buffer, so filesystem I/O never preempts `/dev/flightrec` IPC ingestion (`20`) or the `veh_ctrl` safety loop (`24`).
2. **Microkernel-Guaranteed Crash Capture:** When an untrusted AI process crashes (`kill -9` / `SIGSEGV`), QNX Neutrino delivers `_PULSE_CODE_DISCONNECT` directly to `/dev/flightrec`'s `close_ocb`, sealing an uncorrupted `.mcap` snapshot of the rolling pre-fault window while `veh_ctrl` keeps running untouched.
3. **Least-Privilege Confinement:** QNX `secpol` guarantees a compromised AI process cannot touch raw hardware, elevate scheduling priority, or tamper with sealed `/data/flightrec/*.mcap` evidence files.
