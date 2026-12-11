# Does recording disturb the controller? Linux vs QNX, measured

`scripts/measure_rt.sh` runs the same binaries through four scenarios and reports what
`veh_ctrl` (the 20 Hz safety controller) measured on itself: how late each tick woke up,
how long each tick spent handing its four messages to `/dev/flightrec`, and how many
50 ms periods it missed.

| Scenario | What runs besides the controller and planner |
|---|---|
| baseline | nothing |
| flood | the untrusted planner logs in a tight loop (`ai_planner --fault-mode flood`) |
| load | `cpu_load` spins at SCHED_FIFO 15: below the controller (24), above anything at a fixed lower priority |
| flood+load | both |

## Why the "load" scenario is the one that matters

On Linux the recorder's threads have one fixed priority (here the default, SCHED_OTHER).
A medium-priority CPU hog then starves the thread that would accept the controller's
messages, and the high-priority controller waits behind it: priority inversion.
Raising the recorder's threads above the controller does not fix it either; then the
untrusted planner's flood is handled at the controller's priority.

On QNX the recorder is a resource manager. The kernel runs the receiving thread at the
priority of the client that sent the message (message-driven priority inheritance), so
the controller's messages are handled at 24 and the planner's at the planner's own
priority. `resmgr_qnx.cpp` logs this per client ("Priority inheritance: ...").

## Linux results (WSL2, Linux 6.6, x86_64, 24 CPUs)

Real-time scheduling granted (run as root), every process pinned to one CPU with `taskset`:

```
sudo scripts/measure_rt.sh --bin build --pin 3
```

| Scenario | Ticks | Wake-up jitter p50 / p99 / max (us) | Logging per tick p50 / p99 / max (us) | Missed periods | Planner flood | Throttled | Ring drops |
|---|---|---|---|---|---|---|---|
| baseline | 201 | 182 / 713 / 884 | 161 / 504 / 5061 | 0 | - | 0 | 0 |
| flood | 201 | 23 / 307 / 5851 | 129 / 426 / 7242 | 0 | 1147618 tried, 1145918 refused | 1146065 | 0 |
| **load** | **73** | 92 / 387 / 387 | 136 / **4624698** / **4624698** | **128** | - | 0 | 0 |
| flood+load | 73 | 65 / 482 / 482 | 138 / 4488082 / 4488082 | 128 | 144816 tried, 143418 refused | 143438 | 0 |

Under load, one logging call blocked the SCHED_FIFO 24 controller for **4.6 s**, and it
missed **128 of its 200 periods**. Its own wake-ups stayed on time; it was stuck waiting
for the recorder.

Without real-time scheduling (normal user, no pinning, load on all 24 CPUs), the hog
time-shares with everything and logging p99 rises to 15-26 ms:

| Scenario | Ticks | Wake-up jitter p50 / p99 / max (us) | Logging per tick p50 / p99 / max (us) | Missed periods | Planner flood | Throttled | Ring drops |
|---|---|---|---|---|---|---|---|
| baseline | 201 | 516 / 963 / 980 | 426 / 1151 / 1627 | 0 | - | 0 | 0 |
| flood | 201 | 195 / 358 / 564 | 323 / 647 / 1164 | 0 | 165927 tried, 164227 refused | 164370 | 0 |
| load | 201 | 188 / 10966 / 22186 | 251 / 14888 / 27238 | 0 | - | 0 | 0 |
| flood+load | 201 | 82 / 9066 / 9967 | 273 / 25773 / 33599 | 0 | 332074 tried, 330426 refused | 330520 | 0 |

WSL2 is a VM on Windows, so the maximums include the host scheduling the VM's CPUs.

## QNX results

QNX OS 8.0 `x86_64` in QEMU/KVM, Dec 12, 2026, as root, with the binaries
`verify_qnx_phase4.sh` had just built with `q++`:

```
./scripts/measure_rt_qnx.sh
```

| Scenario | Ticks | Wake-up jitter p50 / p99 / max (us) | Logging per tick p50 / p99 / max (us) | Missed periods | Planner flood | Throttled | Ring drops |
|---|---|---|---|---|---|---|---|
| baseline | 201 | 831 / 1533 / 1598 | 447 / 1451 / 1550 | 0 | - | 0 | 0 |
| flood | 201 | 92 / 1020 / 1405 | 380 / 804 / 1262 | 0 | 561884 tried, 560196 refused | 560338 | 0 |
| **load** | **201** | 252 / 1166 / 1612 | 274 / **1422** / **3145** | **0** | - | 0 | 0 |
| flood+load | 201 | 116 / 734 / 1069 | 268 / 1181 / 28199 | 0 | 73759 tried, 73160 refused | 73179 | 0 |

`veh_ctrl` at SCHED_FIFO 24; `cpu_load`: 4 threads spinning for 6.5 s at SCHED_FIFO 15
(the VM has 4 CPUs, so the hog takes every one of them). 10 s per scenario.

Under the same load that cost the Linux controller 128 of its 200 periods, the QNX
controller kept **all 201 ticks and missed 0 periods**; its worst logging call took
**3.1 ms** against 4.6 s on Linux. The recorder's receive thread was started at
priority 20, below the controller, yet the controller's messages were handled at 24:
every scenario's `daemon.log` has
`Priority inheritance: 'veh_ctrl' ... sent at priority 24; /dev/flightrec handled it at priority 24`.

With flood and load together, one logging call took 28 ms; the period is 50 ms, so no
tick was late. The numbers are from a VM: the maximums include the host scheduling its
virtual CPUs.

The same run checked the recorder restart (`check_reconnect.sh`): after `SIGKILL`,
`veh_ctrl` noticed the dead recorder through `MsgSend()`'s `ESRCH`/`EBADF`, re-registered once
`/dev/flightrec` was back, and the check printed
`[OK] [veh_ctrl] /dev/flightrec back after 2000 ms; 41 ticks were not recorded`
(1000 ms and 21 ticks in an earlier run that day).

## The flood, before and after the rate limit

In every flood row the recorder refused over 99% of the planner's writes
(`--untrusted-rate-limit`, default 200 msg/s for clients registered as UNTRUSTED_AI or
DIAGNOSTICS) and the controller missed nothing. Before the limit, the flood also filled
the shared 1200-slot pre-trigger history in milliseconds: a crash snapshot sealed
mid-flood held **0** controller records
(`test_planner_flood_cannot_push_the_controller_out_of_the_history`).
A connection that never registers gets the same limit, and all such connections share
one budget, so skipping registration or opening more connections does not get around it
(`test_connections_that_never_register_share_the_untrusted_limit`).
