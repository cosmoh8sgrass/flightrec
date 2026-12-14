# QNX OS 8.0 crash snapshot with its ASan report

Recorded by `/dev/flightrec` on QNX OS 8.0 `x86_64` (QEMU/KVM) on Dec 12, 2026, during `./scripts/verify_qnx_phase4.sh` on branch `phase5-upgrades`. `ai_planner_asan` ran under `on -ad` with `--fault-mode sequence-asan`. AddressSanitizer caught a 21-byte write into a 20-byte heap object, the planner sent ASan's report into `/dev/flightrec`, and the kernel's `_PULSE_CODE_DISCONNECT` made the recorder seal this snapshot.

| File | What it is |
| :--- | :--- |
| `incident_002_crash_ai_planner.mcap` | The sealed crash snapshot: 684 messages in 11 LZ4 chunks (11.38×), 82,949 bytes. Chunk, data-section and summary CRCs all pass on the target and on the host |
| `crash_report.json`, `crash_report.md` | `host/ai_postmortem.py --no-llm --binary-dir build-qnx-x86_64` output for the snapshot: verdict `SAFE_CONTAINED`, the recovered ASan report with its frames resolved to `flightrec/sim/ai_planner.cpp:65` (the `memcpy`) and `:57` (the allocation), the faulting code, `veh_ctrl`'s control-loop timing, fault markers and mode transitions |
| `report.json`, `report.md` | The same report as `scripts/build_replay_site.sh` writes it for the static Mission Control replay. The hosted replay is built from it, because a machine without the QNX toolchain cannot resolve the frames |
| `symbolized.txt` | `ntox86_64-addr2line -Cfpe ai_planner_asan 0x37396 0x37269` on the host build of `ai_planner_asan`: both frames resolve to `trigger_heap_overflow` in `flightrec/sim/ai_planner.cpp` |

The planner crashed at +6.14 s and the simulators were set to stop at 6.9 s, so the recording ends 0.75 s after the crash, while `veh_ctrl` is braking in `SAFE_STOP_FALLBACK` (12.05 m/s). The report therefore says the safe stop was not reached in this recording, and Mission Control shows *Still braking*.

`scripts/verify_qnx_phase4.sh` has since been changed to run for 12 s with a 3 s post-trigger window, and to fail unless the stop is in both the live recording and the crash snapshot (`scripts/check_safe_stop.py`). On Linux, with the planner started 3.1 s late to match the timing above, the snapshot then ends with the vehicle at rest, 2.1 s after `SAFE_STOP_FALLBACK`. This sample predates that change; a QNX run with the new settings has not been made yet.

Look at it without a QNX target:

```bash
python3 host/ai_postmortem.py samples/qnx8-asan/incident_002_crash_ai_planner.mcap --no-llm
python3 host/foxglove_bridge.py --replay samples/qnx8-asan/incident_002_crash_ai_planner.mcap \
  --report-json samples/qnx8-asan/crash_report.json    # Mission Control on http://127.0.0.1:8080
```

Or drag the `.mcap` into Foxglove or Lichtblick and import `host/foxglove_studio_layout.json`. The ASan report is on `/flightrec/logs`.
