# QNX FlightRec Post-Mortem Incident Report

- **Verdict:** `SAFE_CONTAINED`
- **MCAP Source:** `<repo>/samples/qnx8-asan/incident_002_crash_ai_planner.mcap` (82,949 bytes)
- **Recorder Library:** `qnx-mcap/1.0 (QNX OS 8.0)` (profile `qnx-flightrec`)
- **MCAP Integrity:** Footer=VALID · Chunks CRC-Verified=11 · CRC Errors=0 · Data CRC=OK · Summary CRC=OK · Codecs=lz4 (11.38x) · Messages=684
- **Analyzer Engine:** `deterministic-physics-engine`

## Executive Summary

Post-mortem audit verdict: SAFE_CONTAINED. Across 6.89s of black-box telemetry recorded on QNX OS 8.0 (684 MCAP messages; 11 chunks passed CRC, 0 failed), the system recorded 4 fault event(s). Untrusted AI planner issued an out-of-envelope command (veh_ctrl: "Rejected unsafe AI command (speed=42.5 m/s > limit 14.0 m/s, steer=0.7 rad); clamped safely"); the QNX safety controller kept the vehicle at <= 14.00 m/s and clamped 44 frames. The crashed process's own AddressSanitizer report was recovered from the black box: heap-buffer-overflow (WRITE of size 21, 0 bytes to the right of 20-byte region) in 'ai_planner'; faulting frame trigger_heap_overflow at ai_planner.cpp:65; object allocated in trigger_heap_overflow at ai_planner.cpp:57; recorded 0.9 ms before the kernel disconnect. The faulting line is flightrec/sim/ai_planner.cpp:65: `std::memcpy(const_cast<char*>(pkt->label), const_cast<const char*>(src), len);`. Abrupt death of 'ai_planner' (pid=4366361) detected via the QNX kernel's _PULSE_CODE_DISCONNECT at t=+6.138s; /dev/flightrec sealed the black box and this file passed every CRC check. Safety controller detected missed AI control deadline (max latency 650 ms) and transitioned deterministically into SAFE_STOP_FALLBACK (final speed 12.05 m/s). veh_ctrl's 20 Hz control loop ran 136 ticks with worst wake-up jitter 2325 us and 0 missed periods; handing each tick's messages to /dev/flightrec took 1408 us at p99 (max 4118 us). From the crash on, while the recorder sealed and fsync'ed the snapshot, worst jitter was 1381 us and worst logging cost 4118 us over 13 ticks.

## Key Safety Metrics

| Metric | Value |
| :--- | :--- |
| Recording Duration | 6.887 s |
| Peak Untrusted AI Speed Command | 42.5 m/s |
| Peak QNX Enforced Vehicle Speed | 14.0 m/s (cap: 14.0 m/s) |
| Final Vehicle Speed | 12.05 m/s |
| Time to Safe Stop after Fallback | not reached in this recording |
| Envelope-Clamped Frames | 44 |
| Safe-Stop Fallback Frames | 6 |
| Control Loop Wake-up Jitter (p50 / p99 / max) | 881 / 2023 / 2325 us over 136 ticks at 20 Hz |
| Logging Cost per Tick (p50 / p99 / max) | 368 / 1408 / 4118 us |
| Missed Control Periods | 0 |
| Worst Jitter / Logging Cost after the Crash | 1381 us / 4118 us over 13 ticks |

## Root-Cause Findings

- Untrusted AI planner issued an out-of-envelope command (veh_ctrl: "Rejected unsafe AI command (speed=42.5 m/s > limit 14.0 m/s, steer=0.7 rad); clamped safely"); the QNX safety controller kept the vehicle at <= 14.00 m/s and clamped 44 frames.
- The crashed process's own AddressSanitizer report was recovered from the black box: heap-buffer-overflow (WRITE of size 21, 0 bytes to the right of 20-byte region) in 'ai_planner'; faulting frame trigger_heap_overflow at ai_planner.cpp:65; object allocated in trigger_heap_overflow at ai_planner.cpp:57; recorded 0.9 ms before the kernel disconnect. The faulting line is flightrec/sim/ai_planner.cpp:65: `std::memcpy(const_cast<char*>(pkt->label), const_cast<const char*>(src), len);`.
- Abrupt death of 'ai_planner' (pid=4366361) detected via the QNX kernel's _PULSE_CODE_DISCONNECT at t=+6.138s; /dev/flightrec sealed the black box and this file passed every CRC check.
- Safety controller detected missed AI control deadline (max latency 650 ms) and transitioned deterministically into SAFE_STOP_FALLBACK (final speed 12.05 m/s).
- veh_ctrl's 20 Hz control loop ran 136 ticks with worst wake-up jitter 2325 us and 0 missed periods; handing each tick's messages to /dev/flightrec took 1408 us at p99 (max 4118 us). From the crash on, while the recorder sealed and fsync'ed the snapshot, worst jitter was 1381 us and worst logging cost 4118 us over 13 ticks.

## AddressSanitizer Report Recovered from the Black Box

- **Process:** `ai_planner` · **Error:** `heap-buffer-overflow` · **Access:** WRITE of size 21 · **Region:** 0 bytes to the right of 20-byte region
- **Faulting frame:** `trigger_heap_overflow at ai_planner.cpp:65` · **Allocated at:** `trigger_heap_overflow at ai_planner.cpp:57`
- **Recorded:** 0.9 ms before the kernel disconnect
- **Symbolized with:** ntox86_64-addr2line on ai_planner_asan

```text
==4366361==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ad00b04 at pc 0x00010006433e bp 0x000000080190 sp 0x00000007f938
WRITE of size 21 at 0x00000ad00b04 thread T0
    #0 0x10006433d  (/data/var/tmp/qnx_mcap/libasan.so.8+0x2833d)
    #1 0x807f396  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x37396)
    #2 0x8082403  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x3a403)
    #3 0x807f105  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x37105)
0x00000ad00b04 is located 0 bytes to the right of 20-byte region [0x00000ad00af0,0x00000ad00b04)
allocated by thread T0 here:
    #0 0x10009279f  (/data/var/tmp/qnx_mcap/libasan.so.8+0x5679f)
    #1 0x100d4b11f  (/system/lib/libc++.so.2+0xe111f)
    #2 0x807f269  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x37269)
    #3 0x8082403  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x3a403)
    #4 0x807f105  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x37105)
SUMMARY: AddressSanitizer: heap-buffer-overflow (/data/var/tmp/qnx_mcap/libasan.so.8+0x2833d) 
Shadow bytes around the buggy address:
  0x0003015a0110: fa fa fa fa fa fa fa fa fa fa fa fa fa fa fa fa
```

**Faulting code** (`flightrec/sim/ai_planner.cpp`, in `trigger_heap_overflow`):

```cpp
    59    const char* volatile src = payload;
    60    const size_t len = std::strlen(const_cast<const char*>(src));
    61    // Intentional 5-byte heap-buffer-overflow (21 bytes into 16-byte label field,
    62    // overflowing past the 20-byte allocation). Under AddressSanitizer or QNX
    63    // librcheck, this aborts the process immediately and triggers a genuine
    64    // microkernel _PULSE_CODE_DISCONNECT in /dev/flightrec.
>   65    std::memcpy(const_cast<char*>(pkt->label), const_cast<const char*>(src), len);
    66    std::fprintf(stderr,
    67                 "[ai_planner] Overflow wrote channel=%u label=%.16s "
    68                 "(no sanitizer active; raising SIGSEGV)\n",
```

## Safety Mode Transitions

| t (s) | From | To | Actual Speed (m/s) | AI Cmd (m/s) |
| :--- | :--- | :--- | :--- | :--- |
| +0.000 | `INIT` | `AWAIT_PLANNER` | 0.0 | 0.0 |
| +3.101 | `AWAIT_PLANNER` | `NOMINAL` | 0.23 | 9.5 |
| +4.602 | `NOMINAL` | `ENVELOPE_CLAMP` | 6.97 | 42.5 |
| +6.501 | `ENVELOPE_CLAMP` | `SAFE_STOP_FALLBACK` | 13.68 | 42.5 |

## Recorded QNX Fault Markers (`/flightrec/faults`)

| t (s) | Kind | Source | PID | Reason |
| :--- | :--- | :--- | :--- | :--- |
| +4.602 | `ENVELOPE_BREACH` | `veh_ctrl` | 4366358 | Rejected unsafe AI command (speed=42.5 m/s > limit 14.0 m/s, steer=0.7 rad); clamped safely |
| +6.137 | `SANITIZER` | `ai_planner` | 4366361 | AddressSanitizer: heap-buffer-overflow (WRITE of size 21) |
| +6.138 | `KERNEL_DISCONNECT` | `ai_planner` | 4366361 | Unexpected kernel disconnect from 'ai_planner' (pid=4366361) without graceful unregister (crash/kill -9) |
| +6.501 | `HEARTBEAT_TIMEOUT` | `veh_ctrl` | 4366358 | AI planner missed 350ms control deadline — engaged deterministic SAFE_STOP_FALLBACK |
