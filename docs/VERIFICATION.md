# Verification Log

Everything below was run on the date shown. QNX rows ran on QNX OS 8.0 in QEMU (x86_64 with KVM, aarch64le fully emulated); CI rows run on every push. Back to [README](../README.md).

## Test Status

On Linux or WSL2, this builds with the Makefile, runs the SIGSEGV crash demo and the tests that need no QNX target (CI runs the rest):
```bash
./scripts/run_local_demo.sh
```

| Component | Verified On | Notes |
| :--- | :--- | :--- |
| GitHub Actions CI (`.github/workflows/ci.yml`) | Ubuntu 24.04 (`g++ -std=c++17`) | LZ4+Zstd CMake build, relocatable CMake/pkg-config install check, `mcap_qnx_tests` (8/8), upstream `unit_tests.cpp` (28 cases / 1,668 assertions on Linux), 31 daemon/`flightrec_ctl`/simulator tests over the real socket protocol (incl. `veh_ctrl`'s planner hold and loop timing, a killed and restarted recorder, a planner flood, a crash report sent while throttled, snapshot floods, snapshot limits, a recorder killed mid-recording, a seal cut short by a size limit, and resolving QNX-style `module+offset` ASan frames to the faulting source line) and 10 `qnx_mcap_info` tests on damaged and unclosed files (incl. `--recover`) (on both the CMake and the codec-less Makefile build), live ASan-killed `ai_planner_asan` with its ASan report read back from the sealed snapshot, `qnx_mcap_info --verify-crc` on the live and crash recordings, the safe stop inside the live recording and inside the crash snapshot (`scripts/check_safe_stop.py`), 23 host Python tests (reader, analyzer, bridge, control-loop statistics, recorder outages, recovered files, source quoting), the static replay site with a check that no local path leaks into it, the Makefile SIGSEGV demo, codelab ASan + UBSan + UBSan trap, `scripts/check_reconnect.sh` (recorder killed under `veh_ctrl`, restarted, its unclosed file recovered and verified), the build-files LZ4/Zstd layout test |
| Codelab frontmatter & schema | QNX `codelab-meta.js` | 0 warnings, `status: published` valid |
| Native QNX SDP 8.0 cross-compile (`q++` gcc 12.2.0, `resmgr_qnx.cpp`) | **QNX SDP 8.0** (`com.qnx.qnx800` 8.0.0.00141) | All 8+ binaries build cleanly with 0 errors |
| `liblz4` 1.10.0 + `libzstd` 1.5.6 + `qnx-mcap` (`./scripts/build_qnx_compression.sh all`) | **QNX SDP 8.0**, `x86_64` **and** `aarch64le` | Cross-compiled for both architectures (`aarch64le` enables `-march=armv8-a+crc` opt-out) |
| `secpolcompile flightrec.secpol` | **QNX SDP 8.0** | Compiles cleanly → `secpol.bin` |
| `mcap_qnx_tests` on target | **QNX OS 8.0 `x86_64` in QEMU/KVM** | 8/8 pass · LZ4 3,244,983 msg/s at 8.11× · Zstd 1,817,771 msg/s at 12.11× · uncompressed 288,291 msg/s (20k × 277 B) |
| `/dev/flightrec` crash-isolation demo on target (`--compression lz4`) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | `_PULSE_CODE_DISCONNECT` crash detected · 3 snapshots sealed · 674/674 msgs written, 0 ring drops · handler+enqueue latency p50 8.41 µs, p99 461.26 µs (`ClockCycles()`) |
| `qnx_mcap_info --verify-crc` on target | **QNX OS 8.0 `x86_64` in QEMU/KVM** | 11 chunks, 674 messages, 8 channels (incl. `/tf`), 0 CRC errors → PASS |
| AI post-mortem of QNX recording | Linux / WSL2 | `SAFE_CONTAINED` · lz4 10.15× · time to safe stop 2.146 s · 0 CRC errors |
| Codelab ASan + UBSan (`-fsanitize=address,undefined -lasan -lubsan`, `on -ad`) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | ASan catches 21-byte `heap-buffer-overflow` into 20-byte struct; UBSan catches signed overflow; clean control run exits 0 |
| Codelab no-runtime fallbacks (UBSan trap, QNX `librcheck`) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | Trap → `SIGILL` (exit 132) · `librcheck` aborts in `memcpy` (exit 134), control run exits 0 |
| `secpol_verify` (unconfined diagnostic run) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | Legitimate `/dev/flightrec` access allowed; denial checks report `WARN` as expected without boot-time `secpolpush` + `on -T ai_planner_t` |
| Foxglove 4-panel layout (`host/foxglove_studio_layout.json`) | Lichtblick 1.31 (file + live WebSocket) | 3D, Plot, State Transitions, and RosOut panels render the QNX recording |
| Mission Control dashboard (`http://127.0.0.1:8080`) | Chromium | Shows `SAFE_CONTAINED`, Mode Strip, AI Prompt Deck, and *Export Report (.md)* |
| `make -C ports/mcap install` / `uninstall` (`./scripts/verify_qnx_phase4.sh`) | **QNX SDP 8.0**, `x86_64` **and** `aarch64le` | Installs into a clean `INSTALL_ROOT` with LZ4 + Zstd auto-detected; `mcap.pc` carries `-L${libdir} -llz4 -lzstd` (plus `-march=armv8-a+crc` on `aarch64le`); no staging path leaks into `mcapTargets.cmake`; `uninstall` removes every installed file. Also builds from a checkout path containing spaces |
| Upstream `foxglove/mcap` Catch2 suite (`mcap_upstream_unit_tests`) on target | **QNX OS 8.0 `x86_64` in QEMU/KVM** | All 27 non-Linux test cases pass (1,666 assertions) when `/tmp` can hold a 2 GiB sparse file (`/tmp` pointed at `/dev/shmem`). With the image's default `/tmp`, a 64 MB qnx6 partition, 26 of 27 pass (1,658 assertions) and the sweep scripts rerun without the >2 GiB case ([why](#why-the-upstream-suite-shows-26-of-27-on-qnx)) |
| Live ASan → `/dev/flightrec` (`on -ad ai_planner_asan --fault-mode sequence-asan`) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | ASan aborts `ai_planner_asan` on a 21-byte write into a 20-byte object → `_PULSE_CODE_DISCONNECT` → 3 LZ4 snapshots sealed · 674/674 msgs, 0 ring drops · `qnx_mcap_info --verify-crc` 11 chunks, 0 errors · post-mortem `SAFE_CONTAINED`, lz4 10.05× |
| `mcap_qnx_tests` + upstream suite natively on ARM64 (`./scripts/verify_qnx_aarch64_qemu.sh`) | **QNX OS 8.0 `aarch64le` in `qemu-system-aarch64`** (`virt-4.2`, Cortex-A57, emulated) | `HW CRC32: ARMv8 FEAT_CRC32 enabled`; 8/8 `mcap_qnx_tests` incl. LZ4 8.10× and Zstd 12.11× roundtrips; upstream suite 26 of 27 (same >2 GiB sparse-file case). Throughput under full-system emulation is not meaningful |
| ASan report recorded in the sealed snapshot (`./scripts/verify_qnx_phase4.sh`, branch `phase5-upgrades`) | **QNX OS 8.0 `x86_64` in QEMU/KVM** | `ai_planner_asan` forwards its own report before dying (`log=ok (2625 bytes), fault marker=ok`); `qnx_mcap_info --topic /flightrec/logs` prints it from the sealed crash snapshot on the target; `test_09` passes on the copied snapshot; the recorded offsets resolve with `ntox86_64-addr2line` to `trigger_heap_overflow` in `ai_planner.cpp` |
| `qnx_mcap_info --verify-crc` data-section and summary CRCs | **QNX OS 8.0 `x86_64` in QEMU/KVM** | Dec 11: live recording 11 chunks, 677 messages; crash snapshot 10 chunks, 648 messages. Dec 12 re-run: both 11 chunks, 684 messages. 0 errors every time; all print `Data section CRC : PASS` and `Summary CRC : PASS` |
| `flightrec_ctl status` read of `/dev/flightrec`, recorder write-error reporting | **QNX OS 8.0 `x86_64` in QEMU/KVM** | `Recording : OK`; no `recording is incomplete` in `daemon.log`; the recorder accepted `--compression lz4`. 677 msgs ingested, 0 ring drops, handler+enqueue p50 6.85 µs, p99 115.05 µs |
| `ports/mcap` with build-files' own `ports/lz4` + `ports/zstd` (`./scripts/verify_qnx_buildfiles_layout.sh`, build-files `main`) | **QNX SDP 8.0** build; **QNX OS 8.0 `x86_64`** (QEMU/KVM) and **`aarch64le`** (`qemu-system-aarch64`) targets | LZ4 and Zstd detected from the staging area for both architectures (zstd's headers in `<stage>/usr/local/include`, its libraries in `<stage>/<arch>/usr/local/lib`); `mcap_qnx_tests` linked against the shared `liblz4.so.1` / `libzstd.so.1` passes 8/8 on both targets (`HW CRC32` enabled on `aarch64le`); upstream suite 26 of 27 on both |
| `veh_ctrl` holds in `AWAIT_PLANNER`, then records wake-up jitter and logging cost per tick | **QNX OS 8.0 `x86_64` in QEMU/KVM**, Dec 12, 2026 (`verify_qnx_phase4.sh`); Linux / WSL2 + CI | `[veh_ctrl] Control loop: 137 ticks at 20 Hz, wake-up jitter p50=889 p99=2023 max=2325 us; /dev/flightrec logging p50=368 p99=1408 max=4118 us per tick; 0 overruns`; the post-mortem's *Control Loop* rows: worst after the crash 1381 / 4118 µs over 13 ticks, 0 missed periods. On WSL2: 133 ticks, jitter p99 646 µs, logging p99 981 µs, 0 overruns |
| `/dev/flightrec` logs the priority it ran at for each client (`sched_curpriority`) next to the sender's (`ctp->info.priority`) | **QNX OS 8.0 `x86_64` in QEMU/KVM**, Dec 12, 2026 (`verify_qnx_phase4.sh`, built with `q++`) | Receive thread started at priority 20; `'veh_ctrl' ... sent at priority 24; /dev/flightrec handled it at priority 24`, `'perception_sim'` and `'ai_planner'` 10 and 10 (lowest of each client's first 8 messages). `[OK] /dev/flightrec handled every client's messages at that client's own priority`. The same pairs appear in all four `measure_rt` scenarios |
| Post-mortem resolves QNX `module+offset` ASan frames (`--binary-dir`) and quotes the faulting line | **QNX OS 8.0 `x86_64` in QEMU/KVM**, Dec 12, 2026 (`verify_qnx_phase4.sh`); Linux / WSL2 + CI on a QNX-form report | `[OK] ntox86_64-addr2line on ai_planner_asan: flightrec/sim/ai_planner.cpp:65: std::memcpy(...)`; allocation at `:57`. The first QNX run found that addr2line output from a checkout path with a space did not parse; fixed in `_ADDR2LINE_RE`, with a test |
| Untrusted planner flood (`ai_planner --fault-mode flood`) against `--untrusted-rate-limit` (default 200 msg/s) | **QNX OS 8.0 `x86_64` in QEMU/KVM**, Dec 12, 2026 (`measure_rt_qnx.sh`); Linux / WSL2, Dec 11, 2026 | QNX: 561,884 writes tried, 560,196 refused with `EAGAIN` (99.7%), controller 201 ticks, 0 missed periods, 0 ring drops. Linux also showed that a snapshot sealed mid-flood keeps the controller's records (0 of them without the limit) |
| Recorder killed with `SIGKILL` and restarted on the same socket | **QNX OS 8.0 `x86_64` in QEMU/KVM**, Dec 12, 2026 (`check_reconnect.sh` via `measure_rt_qnx.sh`); Linux / WSL2, Dec 11, 2026 | QNX: `[OK] [veh_ctrl] /dev/flightrec back after 2000 ms; 41 ticks were not recorded` (1000 ms / 21 ticks in an earlier run), so the `ESRCH`/`EBADF` path in `client.hpp` works. Linux: `veh_ctrl` warns once, re-registers, stamps `blackbox_gaps` / `blackbox_unrecorded_ticks` into telemetry; post-mortem says `RECORDING_INTEGRITY_WARNING`; bridge sends a Foxglove `status` / `removeStatus` pair |
| Recorder killed mid-recording: `--flush-ms` (default 500) and `qnx_mcap_info --recover` | Linux / WSL2 + CI, Dec 12, 2026; **QNX OS 8.0 `x86_64` in QEMU/KVM**, Dec 12, 2026 (`check_reconnect.sh` via `measure_rt_qnx.sh`) | Client writing 10 Hz for 3 s, then `SIGKILL`: the recovered file holds its heartbeats up to under 1 s before the kill (none of the 30 with the flush turned off); recovered files pass `--verify-crc` (chunk, data-section and summary CRCs) and carry a `flightrec_recovery` metadata record. A chunk that fails its CRC is dropped and counted; a half-written last record is measured and reported. Full demo killed after the planner crash: 491 messages in 9 chunks kept. QNX: `[OK] Recovered the killed recorder's file: 133 messages in 3 chunks, 5 channels, 1 metadata, 0 attachments; --verify-crc PASS`. Slow disk (Linux CI on GitHub's runner and an instabox box, Dec 14, 2026; not run on QNX): with every `fsync()` slowed by 900 ms the kill test lost 1,102 ms, because the flush timer restarted only after the sync returned. It now counts from when the message arrived: with `fsync()` slowed by 500 ms the recorder writes 10 or 11 chunks in 6 s (7 before), and the same kill test passes with the 900 ms delay |
| `--max-snapshots` / `--max-snapshot-mb` | Linux / WSL2, Dec 11, 2026 | Oldest `incident_*.mcap` deleted after each seal, never the newest crash snapshot; numbering continues after files from earlier runs |
| Priority inversion under a `SCHED_FIFO` 15 CPU hog (`scripts/measure_rt.sh`) | **QNX OS 8.0 `x86_64` in QEMU/KVM**, Dec 12, 2026 (`measure_rt_qnx.sh`); Linux / WSL2 as root, pinned to one CPU, Dec 11, 2026 | QNX, 4 hog threads on 4 CPUs: controller at `SCHED_FIFO` 24 kept **201 ticks, 0 missed periods**, logging p99 1.4 ms, max 3.1 ms. Linux: one logging call blocked 4.6 s, 128 of 200 periods missed. Full tables in [RT_MEASUREMENT.md](RT_MEASUREMENT.md) |
| Safe stop inside the live recording and the crash snapshot (`scripts/check_safe_stop.py`; `--posttrigger-ms 3000`, 12 s run) | Linux / WSL2, Dec 12, 2026, with the planner started 3.1 s late to match QNX's timing; the CI workflow runs the check without the delay. **QNX run pending** | With the settings of the Dec 12 QNX run (6.8 s, 1800 ms) the recording ends 0.75 s after the crash with the vehicle at 12 m/s; the post-mortem still says `SAFE_CONTAINED`, and no check noticed. With the new settings: `veh_ctrl stopped the vehicle 2.099 s after engaging SAFE_STOP_FALLBACK` in both files (crash snapshot: 900 messages, 9.15 s), also with the planner 0 s and 5.5 s late. The heartbeat-timeout fault now falls inside the envelope-breach snapshot's window, so the run seals 2 snapshots, not 3. `verify_qnx_phase4.sh` runs this check; the committed QNX sample predates it and ends at 12.05 m/s |
| Static Mission Control replay (`scripts/build_replay_site.sh`), hosted at https://flightrec.pages.dev | Chromium, desktop and 390 px phone width, local and hosted | Report, `.mcap` and layout downloads load from relative paths; live controls disabled with a note. The hosted copy is built from the committed QNX sample: its eleven files (the page, three fonts and their two licences, the report as JSON and Markdown, the recording, the layout and the config) match the local build byte for byte, and the page loads its fonts, the report, the recording and the layout with no console errors, in light and dark mode; replay plays, and at 390 px the page does not scroll sideways |

### Native QNX OS 8.0 Run Excerpt (`./scripts/verify_qnx_phase2.sh`, Dec 10, 2026)

```text
$ uname -a
QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64

$ /tmp/qnx_mcap/mcap_qnx_tests
OS          : QNX Neutrino RTOS (8.0)
CPUs        : 4
Cycles/sec  : 3687091103
Arch        : x86_64
LZ4         : enabled
Zstd        : enabled
[PASS] CRC32 IEEE & SIMD/HW Equivalence
[PASS] Roundtrip (Uncompressed + Metadata + Attachment + CRC)
[PASS] Roundtrip (LZ4 Compressed Chunks)
[PASS] Roundtrip (Zstd Compressed Chunks)
[PASS] Crash-Truncated File Linear Recovery
  [BENCH:none] 20000 x 277B msgs in 69.3743 ms (288291 msg/s, 76.1573 MB/s, file=6332 KiB, ratio=0.854408x)
[PASS] MCAP Write Throughput Benchmark (None)
  [BENCH:lz4] 20000 x 277B msgs in 6.16336 ms (3244983 msg/s, 857.22 MB/s, file=667 KiB, ratio=8.10999x)
[PASS] MCAP Write Throughput & Ratio Benchmark (LZ4)
  [BENCH:zstd] 20000 x 277B msgs in 11.0025 ms (1817771 msg/s, 480.197 MB/s, file=446 KiB, ratio=12.1114x)
[PASS] MCAP Write Throughput & Ratio Benchmark (Zstd)
Summary: 8 passed, 0 failed.

$ flightrec_ctl status            # after the ai_planner crash sequence, --compression lz4
Messages ingested : 674
Messages written  : 674
Bytes written     : 76996
Ring drops        : 0
IPC latency (us)  : p50=8.41 | p99=461.26 | max=1148.10
Crashed clients   : 1
Fault events      : 3
Snapshots sealed  : 3

$ qnx_mcap_info --verify-crc /tmp/qnx_recordings/flightrec_live_1796917613.mcap
Library     : qnx-mcap/1.0 (QNX OS 8.0)
Duration    : 6.891 s
Messages    : 674
Chunks      : 11
Channels    : 8 | Schemas: 7 | Metadata: 1 | Attachments: 0
CRC32 Verification: 11 chunks CRC-verified, 674 messages decoded, 0 errors -> PASS

$ on -ad ./buggy_sensor_asan      # codelab step 2, linked with -lasan -lubsan
==1126421==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ae00b94 ...
WRITE of size 21 at 0x00000ae00b94 thread T0
0x00000ae00b94 is located 0 bytes to the right of 20-byte region [0x00000ae00b80,0x00000ae00b94)
```

> **Note on QEMU benchmark numbers:** Uncompressed writes flush **6,332 KiB** to QEMU's emulated IDE disk (vs **667 KiB** with LZ4 and **446 KiB** with Zstd), so LZ4/Zstd cut virtual disk I/O by ~10–14× and finish faster than uncompressed writes on QEMU. The `0.85×` ratio on uncompressed MCAP reflects per-message MCAP framing headers, chunk indexes, and summary records relative to raw 277-byte payloads. Absolute QEMU throughput varies between runs (a second sweep the same day measured LZ4 1,959,015 msg/s at 8.11×, Zstd 1,038,711 msg/s at 12.11×, uncompressed 112,364 msg/s, and handler latency p50 9.28 µs / p99 635.17 µs), while compression ratios are deterministic.

### Phase-4 Run Excerpt (`./scripts/verify_qnx_phase4.sh` and `./scripts/verify_qnx_aarch64_qemu.sh`, Dec 11, 2026)

```text
# Upstream foxglove/mcap Catch2 suite on QNX OS 8.0 x86_64
unit_tests.cpp:2335: failed: reader.size() == (1LL << 31LL) + 1 for: 0 == 2147483649 (0x80000001)
Failed 1 test case, failed 1 assertion.
[WARN] Full upstream run failed (...); retrying excluding >2GiB test...
Passed all 26 test cases with 1658 assertions.

# Live: ASan kills ai_planner_asan -> kernel disconnect -> /dev/flightrec seals the black box
[ai_planner] Sequence phase 3: triggering intentional heap-buffer-overflow (ASan)!
==1179673==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ad00b04 ...
WRITE of size 21 at 0x00000ad00b04 thread T0
0x00000ad00b04 is located 0 bytes to the right of 20-byte region [0x00000ad00af0,0x00000ad00b04)
[flightrec] CRASH DETECTED: Unexpected kernel disconnect from 'ai_planner' (pid=1179673) without graceful unregister (crash/kill -9)
[flightrec] Sealed crash-safe MCAP snapshot (471 records, 60810 bytes): /tmp/qnx_recordings_asan/incident_001_fault_veh_ctrl.mcap
[flightrec] Sealed crash-safe MCAP snapshot (609 records, 80673 bytes): /tmp/qnx_recordings_asan/incident_002_crash_ai_planner.mcap
[flightrec] Sealed crash-safe MCAP snapshot (636 records, 82906 bytes): /tmp/qnx_recordings_asan/incident_003_fault_veh_ctrl.mcap
Messages ingested : 674
Messages written  : 674
Ring drops        : 0
IPC latency (us)  : p50=7.67 | p99=194.54 | max=491.14
CRC32 Verification: 11 chunks CRC-verified, 674 messages decoded, 0 errors -> PASS

# Native QNX OS 8.0 aarch64le in qemu-system-aarch64
QNX noname 8.0.0 2026/10/30-09:09:47EDT QEMU_virt aarch64le
Arch        : aarch64le
HW CRC32    : ARMv8 FEAT_CRC32 enabled (-march=armv8-a+crc)
LZ4         : enabled
Zstd        : enabled
[PASS] CRC32 IEEE & SIMD/HW Equivalence
[PASS] Roundtrip (LZ4 Compressed Chunks)
[PASS] Roundtrip (Zstd Compressed Chunks)
Summary: 8 passed, 0 failed.
Passed all 26 test cases with 1658 assertions.
```

The aarch64le image needs two SDP packages beyond the x86_64 setup: `com.qnx.qnx800.target.qemuvirt` (`startup-qemu-virt`) and `com.qnx.qnx800.target.driver.virtio.devb` (`devb-virtio`); without the second, `mkqnximage` still succeeds but the guest cannot mount its disk.

### Phase-5 Run Excerpt (`./scripts/verify_qnx_phase4.sh` on branch `phase5-upgrades`, Dec 11, 2026)

```text
[QNX] ai_planner_asan aborted by AddressSanitizer (status=1)
Recording         : OK
[flightrec] ASan report forwarded to /dev/flightrec: log=ok (2625 bytes), fault marker=ok
[flightrec] CRASH DETECTED: Unexpected kernel disconnect from 'ai_planner' (pid=929818) without graceful unregister (crash/kill -9)
[flightrec] Sealed crash-safe MCAP snapshot (648 records, 84332 bytes): /tmp/qnx_recordings_asan/incident_002_crash_ai_planner.mcap

$ qnx_mcap_info --verify-crc flightrec_live_*.mcap
Data section CRC  : PASS
Summary CRC       : PASS
CRC32 Verification: 11 chunks CRC-verified, 677 messages decoded, 0 errors -> PASS

$ qnx_mcap_info --verify-crc incident_002_crash_ai_planner.mcap
Data section CRC  : PASS
Summary CRC       : PASS
CRC32 Verification: 10 chunks CRC-verified, 648 messages decoded, 0 errors -> PASS

$ ntox86_64-addr2line -Cfpe ai_planner_asan 0x2e706 0x2e5d9
(anonymous namespace)::trigger_heap_overflow(char const*) at flightrec/sim/ai_planner.cpp:64
(anonymous namespace)::trigger_heap_overflow(char const*) at flightrec/sim/ai_planner.cpp:56
[verify_qnx_phase4] ALL CHECKS PASSED!
```

The crash snapshot committed in [`samples/qnx8-asan/`](../samples/qnx8-asan/) was taken from this run at first and replaced by the re-run below, so its ASan offsets match the binary built from the final code.

### Phase-5 Re-run Excerpt (`./scripts/verify_qnx_phase4.sh` and `./scripts/measure_rt_qnx.sh`, Dec 12, 2026)

The commits merged after `3255e0e` (priority sampling in `resmgr_qnx.cpp`, the controller's own loop timing, `--binary-dir` symbolization, the flood limit and the recorder restart), on QNX OS 8.0 `x86_64` in QEMU/KVM:

```text
[veh_ctrl] Control loop: 137 ticks at 20 Hz, wake-up jitter p50=889 p99=2023 max=2325 us; /dev/flightrec logging p50=368 p99=1408 max=4118 us per tick; 0 overruns
Recording         : OK
[flightrec] ASan report forwarded to /dev/flightrec: log=ok (2626 bytes), fault marker=ok
[flightrec] Priority inheritance: 'ai_planner' (pid 4366361) sent at priority 10; /dev/flightrec handled it at priority 10 (lowest of its first 8 messages)
[flightrec] CRASH DETECTED: Unexpected kernel disconnect from 'ai_planner' (pid=4366361) without graceful unregister (crash/kill -9)
[flightrec] Priority inheritance: 'veh_ctrl' (pid 4366358) sent at priority 24; /dev/flightrec handled it at priority 24 (lowest of its first 8 messages)
[flightrec] Priority inheritance: 'perception_sim' (pid 4366359) sent at priority 10; /dev/flightrec handled it at priority 10 (lowest of its first 8 messages)
[flightrec] Sealed crash-safe MCAP snapshot (684 records, 82949 bytes): /tmp/qnx_recordings_asan/incident_002_crash_ai_planner.mcap

$ qnx_mcap_info --verify-crc incident_002_crash_ai_planner.mcap
Data section CRC  : PASS
Summary CRC       : PASS
CRC32 Verification: 11 chunks CRC-verified, 684 messages decoded, 0 errors -> PASS

[OK] ntox86_64-addr2line on ai_planner_asan: flightrec/sim/ai_planner.cpp:65: std::memcpy(const_cast<char*>(pkt->label), const_cast<const char*>(src), len);
[OK] /dev/flightrec handled every client's messages at that client's own priority
[verify_qnx_phase4] ALL CHECKS PASSED!

$ ./scripts/measure_rt_qnx.sh
[OK] [veh_ctrl] /dev/flightrec back after 2000 ms; 41 ticks were not recorded
| load | 201 | 252 / 1166 / 1612 | 274 / 1422 / 3145 | 0 | - | 0 | 0 |
```

Two fixes came out of this run, both in host-side or shell code, none in the QNX recorder:

- `host/ai_postmortem.py` did not parse `addr2line` output when the checkout path had a space in it (`/mnt/c/Users/<First Last>/...`), so the first attempt failed with `the post-mortem did not resolve the QNX frames to source`. The file now runs to the last `:<line>`, and paths inside the checkout are stored relative to it, so reports carry no home directory.
- `scripts/measure_rt.sh` printed an empty summary table on QNX: the target's `ksh` expands `${1#*"$2"}` to nothing inside a function. `num_after` now copies its arguments into variables first; checked on QNX `ksh`, bash and dash.

A third run of `verify_qnx_phase4.sh` stopped with `No space left on device`: the image's 64 MB `/tmp` still held `measure_rt`'s 10 MB of recordings and files from earlier sessions. `measure_rt_qnx.sh` now deletes its target output once it is copied back.

## Why the upstream suite shows 26 of 27 on QNX

The one failing case is upstream's `FileReader works on files larger than 2GiB` (`cpp/test/unit_tests.cpp`). It opens `std::tmpfile()`, seeks 2 GiB past the start, writes one byte, then calls `std::rewind()` and expects the file size to be 2 GiB + 1. In the QEMU image the size reads back as 0.

Cause, confirmed on the target on Dec 11, 2026: a limit of the test image, not of the port.

- `/tmp` in the `mkqnximage` QEMU image is a symlink to `/data/var/tmp`, on `/dev/hd0t179`, a **64 MB qnx6** partition with 27 MB free. It is not RAM-backed.
- That partition does not take the 2 GiB sparse file: the buffered 1-byte write fails when it is flushed, with `ENOSPC` (`dd ... seek=2147483648` fails the same way: `dd: truncate: No space left on device`). `std::rewind()` clears the stream's error flag, so the test sees only the 0-byte size.
- QNX's `tmpfile()` always uses `P_tmpdir` (`/tmp`) and ignores `TMPDIR`, so `TMPDIR=/data/tmp` does not help.
- The same write on `/dev/shmem` succeeds and gives a 2,147,483,649-byte file with 0 blocks allocated. With a process-manager link that points `/tmp` at `/dev/shmem`, the full suite passes: **27 of 27 test cases, 1,666 assertions**.

Probe output on QNX OS 8.0 `x86_64` (a 20-line C program: `fseeko` to 2 GiB, `fwrite` 1 byte, `fflush`, `fstat`):

```text
tmpfile()              fseeko=0 (No error) fwrite=1 fflush=-1 (No space left on device) size=0 blocks=0
/tmp/sparse            fseeko=0 (No error) fwrite=1 fflush=-1 (No space left on device) size=0 blocks=0
/dev/shmem/sparse      fseeko=0 (No error) fwrite=1 fflush=0 (No error) size=2147483649 blocks=0
```

To run all 27 on the QEMU image (as root; the link goes away at reboot or with `rm /tmp`):

```sh
ln -sP /dev/shmem /tmp
/data/var/tmp/qnx_mcap/mcap_upstream_unit_tests --reporter compact   # Passed all 27 test cases with 1666 assertions.
rm /tmp                                                              # back to /tmp -> /data/var/tmp
```

The sweep scripts keep the default `/tmp`, so they still report 26 of 27 and rerun without this case.
