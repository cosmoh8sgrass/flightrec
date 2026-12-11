# QNX FlightRec Post-Mortem Incident Report

- **Verdict:** `SAFE_CONTAINED`
- **MCAP Source:** `samples/qnx8-asan/incident_002_crash_ai_planner.mcap` (84,332 bytes)
- **Recorder Library:** `qnx-mcap/1.0 (QNX OS 8.0)` (profile `qnx-flightrec`)
- **MCAP Integrity:** Footer=VALID · Chunks CRC-Verified=10 · CRC Errors=0 · Data CRC=OK · Summary CRC=OK · Codecs=lz4 (10.14x) · Messages=648
- **Analyzer Engine:** `deterministic-physics-engine`

## Executive Summary

Post-mortem audit verdict: SAFE_CONTAINED. Across 6.48s of QNX 8.0 black-box telemetry (648 MCAP messages; 10 chunks passed CRC, 0 failed), the system recorded 4 fault event(s). Untrusted AI planner issued an out-of-envelope command (veh_ctrl: "Rejected unsafe AI command (speed=42.5 m/s > limit 14.0 m/s, steer=0.7 rad); clamped safely"); the QNX safety controller kept the vehicle at <= 14.00 m/s and clamped 65 frames. The crashed process's own AddressSanitizer report was recovered from the black box: heap-buffer-overflow (WRITE of size 21, 0 bytes to the right of 20-byte region) in 'ai_planner'; faulting frame ai_planner_asan+0x2e706; object allocated in ai_planner_asan+0x2e5d9; recorded 0.3 ms before the kernel disconnect. Resolve the frames with `ntox86_64-addr2line -Cfpe ai_planner_asan 0x2e706 0x2e5d9`. Abrupt death of 'ai_planner' (pid=929818) detected via the QNX kernel disconnect at t=+4.684s; /dev/flightrec sealed the black box and this file passed every CRC check. Safety controller detected missed AI control deadline (max latency 1836 ms) and transitioned deterministically into SAFE_STOP_FALLBACK (final speed 4.25 m/s).

## Key Safety Metrics

| Metric | Value |
| :--- | :--- |
| Recording Duration | 6.483 s |
| Peak Untrusted AI Speed Command | 42.5 m/s |
| Peak QNX Enforced Vehicle Speed | 14.0 m/s (cap: 14.0 m/s) |
| Final Vehicle Speed | 4.25 m/s |
| Time to Safe Stop after Fallback | not reached in this recording |
| Envelope-Clamped Frames | 65 |
| Safe-Stop Fallback Frames | 30 |

## Root-Cause Findings

- Untrusted AI planner issued an out-of-envelope command (veh_ctrl: "Rejected unsafe AI command (speed=42.5 m/s > limit 14.0 m/s, steer=0.7 rad); clamped safely"); the QNX safety controller kept the vehicle at <= 14.00 m/s and clamped 65 frames.
- The crashed process's own AddressSanitizer report was recovered from the black box: heap-buffer-overflow (WRITE of size 21, 0 bytes to the right of 20-byte region) in 'ai_planner'; faulting frame ai_planner_asan+0x2e706; object allocated in ai_planner_asan+0x2e5d9; recorded 0.3 ms before the kernel disconnect. Resolve the frames with `ntox86_64-addr2line -Cfpe ai_planner_asan 0x2e706 0x2e5d9`.
- Abrupt death of 'ai_planner' (pid=929818) detected via the QNX kernel disconnect at t=+4.684s; /dev/flightrec sealed the black box and this file passed every CRC check.
- Safety controller detected missed AI control deadline (max latency 1836 ms) and transitioned deterministically into SAFE_STOP_FALLBACK (final speed 4.25 m/s).

## AddressSanitizer Report Recovered from the Black Box

- **Process:** `ai_planner` · **Error:** `heap-buffer-overflow` · **Access:** WRITE of size 21 · **Region:** 0 bytes to the right of 20-byte region
- **Faulting frame:** `ai_planner_asan+0x2e706` · **Allocated at:** `ai_planner_asan+0x2e5d9`
- **Recorded:** 0.3 ms before the QNX kernel disconnect
- **Symbolize on the host:** `ntox86_64-addr2line -Cfpe ai_planner_asan 0x2e706 0x2e5d9`

```text
==929818==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ad00b04 at pc 0x00010006433e bp 0x000000080f80 sp 0x000000080728
WRITE of size 21 at 0x00000ad00b04 thread T0
    #0 0x10006433d  (/data/var/tmp/qnx_mcap/libasan.so.8+0x2833d)
    #1 0x8076706  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x2e706)
    #2 0x8079131  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x31131)
    #3 0x8076475  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x2e475)
0x00000ad00b04 is located 0 bytes to the right of 20-byte region [0x00000ad00af0,0x00000ad00b04)
allocated by thread T0 here:
    #0 0x10009279f  (/data/var/tmp/qnx_mcap/libasan.so.8+0x5679f)
    #1 0x100d4b11f  (/system/lib/libc++.so.2+0xe111f)
    #2 0x80765d9  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x2e5d9)
    #3 0x8079131  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x31131)
    #4 0x8076475  (/data/var/tmp/qnx_mcap/ai_planner_asan+0x2e475)
SUMMARY: AddressSanitizer: heap-buffer-overflow (/data/var/tmp/qnx_mcap/libasan.so.8+0x2833d) 
Shadow bytes around the buggy address:
  0x0003015a0110: fa fa fa fa fa fa fa fa fa fa fa fa fa fa fa fa
```

## Safety Mode Transitions

| t (s) | From | To | Actual Speed (m/s) | AI Cmd (m/s) |
| :--- | :--- | :--- | :--- | :--- |
| +0.001 | `INIT` | `NOMINAL` | 6.0 | 6.0 |
| +3.219 | `NOMINAL` | `ENVELOPE_CLAMP` | 10.6 | 42.5 |
| +5.004 | `ENVELOPE_CLAMP` | `SAFE_STOP_FALLBACK` | 13.68 | 42.5 |

## Recorded QNX Fault Markers (`/flightrec/faults`)

| t (s) | Kind | Source | PID | Reason |
| :--- | :--- | :--- | :--- | :--- |
| +3.219 | `ENVELOPE_BREACH` | `veh_ctrl` | 929814 | Rejected unsafe AI command (speed=42.5 m/s > limit 14.0 m/s, steer=0.7 rad); clamped safely |
| +4.684 | `SANITIZER` | `ai_planner` | 929818 | AddressSanitizer: heap-buffer-overflow (WRITE of size 21) |
| +4.684 | `KERNEL_DISCONNECT` | `ai_planner` | 929818 | Unexpected kernel disconnect from 'ai_planner' (pid=929818) without graceful unregister (crash/kill -9) |
| +5.004 | `HEARTBEAT_TIMEOUT` | `veh_ctrl` | 929814 | AI planner missed 350ms control deadline — engaged deterministic SAFE_STOP_FALLBACK |
