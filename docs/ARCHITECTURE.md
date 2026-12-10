# Architecture: `qnx-mcap` & `/dev/flightrec`

## System Overview

```mermaid
flowchart LR
    subgraph QNX["QNX Neutrino RTOS 8.0 (x86_64 QEMU / aarch64le)"]
        AI["ai_planner / ai_planner_asan (Untrusted AI)"]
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
        FR -- "Ring enqueue" --> RING
        RING --> WR
        WR -- "foxglove/mcap C++17 port (LZ4/Zstd)" --> DISK
    end

    subgraph HOST["Host PC (Linux / WSL2 / macOS / Windows)"]
        BRIDGE["host/foxglove_bridge.py (foxglove.websocket.v1)"]
        STUDIO["Foxglove Studio / Lichtblick (3D + Plot + State + RosOut)"]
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

For reviewers verifying real QNX OS 8.0 usage:

| File | QNX 8.0 APIs / Mechanisms Used | Purpose |
| :--- | :--- | :--- |
| [common.mk](../ports/mcap/common.mk), [CMakeLists.txt](../ports/mcap/CMakeLists.txt), [qnx.nto.toolchain.cmake](../ports/mcap/qnx.nto.toolchain.cmake) | `qconfig.mk`, `qmacros.mk`, `qtargets.mk`, `qcc`/`q++`, `gcc_ntox86_64`, `gcc_ntoaarch64le`, `-march=armv8-a+crc` | Official `qnx-ports/build-files` recursive Make + CMake cross-compilation port exporting relocatable `mcap::mcap` and `mcap.pc` |
| [qnx_mcap_info.cpp](../ports/mcap/tools/qnx_mcap_info.cpp) & [mcap_qnx_tests.cpp](../ports/mcap/tests/mcap_qnx_tests.cpp) | `mcap::TypedRecordReader`, `LZ4Reader`/`ZStdReader`, `SYSPAGE_ENTRY(qtime)->cycles_per_sec`, `_syspage_ptr->num_cpu` | Native QNX 8.0 MCAP inspector, real IEEE CRC32 chunk verifier, and compression benchmark suite |
| [protocol.h](../flightrec/include/flightrec/protocol.h) | `<devctl.h>`, `__DIOT`, `__DIOF`, `__DIOTF`, `__DION` | 8 typed QNX `devctl()` IPC commands (`DCMD_FLIGHTREC_*`) |
| [resmgr_qnx.cpp](../flightrec/daemon/resmgr_qnx.cpp) | `dispatch_create_channel`, `resmgr_attach`, `iofunc_func_init`, `iofunc_attr_init`, `IOFUNC_OCB_T`, `iofunc_funcs_t` (`ocb_calloc`/`ocb_free`), `resmgr_msgread`, `SETIOV`, `_RESMGR_NPARTS`, `io_funcs.close_ocb` (`_PULSE_CODE_DISCONNECT`), `pulse_attach`, `message_connect`, `SIGEV_PULSE_INIT`, `timer_create(CLOCK_MONOTONIC)`, `pthread_setschedparam(SCHED_FIFO)`, `ClockCycles()`, `SYSPAGE_ENTRY(qtime)->cycles_per_sec` | Native QNX 8.0 `/dev/flightrec` Resource Manager with kernel-guaranteed client crash detection, handler+enqueue timing, and 100 ms watchdog timer pulse |
| [mcap_sink.cpp](../flightrec/daemon/mcap_sink.cpp) | `mcap::IWritable` (`DurableFileWriter` + `fsync()`), `pthread_setschedparam(SCHED_FIFO)`, `_syspage_ptr->num_cpu` | Decoupled lower-priority MCAP serialization & pre/post-trigger crash-safe black-box snapshot sealing |
| [flightrec.secpol](../flightrec/qnx/flightrec.secpol) & [secpol_verify.cpp](../flightrec/qnx/secpol_verify.cpp) | `type`, `allow_attach`, `pathspace`, `priority`, `channel connect`, `nonroot` (`secpolcompile` / `secpolpush`) | Reference least-privilege QNX 8.0 security policy (`secpolcompile` verified; designed to confine `ai_planner_t` when pushed at boot; file access is governed by POSIX ownership/permissions) |
| [flightrec.build](../flightrec/qnx/flightrec.build) | `mkifs` startup script, `waitfor /dev/flightrec` | Reference IFS buildfile snippet for QNX 8.0 target integration (untested at boot in QSTI) |

## Why a Real-Time OS (QNX 8.0) Is Essential

1. **Decoupled Priority Isolation:** Telemetry disk writes (`fsync()`, chunk CRC32, LZ4/Zstd compression) run on a lower-priority `SCHED_FIFO` writer thread (`10`) behind a pre-allocated mutex-guarded ring buffer, keeping slow filesystem I/O off the `/dev/flightrec` IPC handler (`20`) and the `veh_ctrl` safety loop (`24`).
2. **Microkernel-Guaranteed Crash Capture:** When an untrusted AI process terminates abruptly (AddressSanitizer abort, `SIGSEGV`, or `kill -9`), QNX Neutrino delivers `_PULSE_CODE_DISCONNECT` directly to `/dev/flightrec`'s `close_ocb`, sealing an `fsync()`-durable `.mcap` snapshot of the rolling pre-fault and post-fault window while `veh_ctrl` stays alive and smoothly stops the vehicle.
3. **Composable Least-Privilege Boundary:** The compiled `flightrec.secpol` (`secpol.bin`) gives integrators a boot-time QNX security policy confining `ai_planner_t` to connecting only to `flightrec_t:channel` while denying pathspace attach and elevated `priority` ranges.
