# QNX OS 8.0 crash snapshot with its ASan report

Recorded by `/dev/flightrec` on QNX OS 8.0 `x86_64` (QEMU/KVM) on Dec 11, 2026, during `./scripts/verify_qnx_phase4.sh` on branch `phase5-upgrades`. `ai_planner_asan` ran under `on -ad` with `--fault-mode sequence-asan`. AddressSanitizer caught a 21-byte write into a 20-byte heap object, the planner sent ASan's report into `/dev/flightrec`, and the kernel's `_PULSE_CODE_DISCONNECT` made the recorder seal this snapshot.

| File | What it is |
| :--- | :--- |
| `incident_002_crash_ai_planner.mcap` | The sealed crash snapshot: 648 messages in 10 LZ4 chunks, 84,332 bytes. Chunk, data-section and summary CRCs all pass on the target and on the host |
| `crash_report.json`, `crash_report.md` | `host/ai_postmortem.py --no-llm` output for the snapshot: verdict `SAFE_CONTAINED`, the recovered ASan report, fault markers and mode transitions |
| `symbolized.txt` | `ntox86_64-addr2line -Cfpe ai_planner_asan 0x2e706 0x2e5d9` on the host build of `ai_planner_asan`: both frames resolve to `trigger_heap_overflow` in `flightrec/sim/ai_planner.cpp` |

The snapshot ends 1.8 s after the crash, while the vehicle is still braking (4.25 m/s), so the report says the safe stop was not reached in this recording. In this run the simulators were set to stop at 6.8 s, so the live recording also ends while braking, at 2.3 m/s.

Look at it without a QNX target:

```bash
python3 host/ai_postmortem.py samples/qnx8-asan/incident_002_crash_ai_planner.mcap --no-llm
python3 host/foxglove_bridge.py --replay samples/qnx8-asan/incident_002_crash_ai_planner.mcap \
  --report-json samples/qnx8-asan/crash_report.json    # Mission Control on http://127.0.0.1:8080
```

Or drag the `.mcap` into Foxglove or Lichtblick and import `host/foxglove_studio_layout.json`. The ASan report is on `/flightrec/logs`.
