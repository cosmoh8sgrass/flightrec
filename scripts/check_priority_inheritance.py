#!/usr/bin/env python3
"""Checks /dev/flightrec's daemon log from a QNX run: every client's messages must
have been handled at that client's own priority, veh_ctrl's at its SCHED_FIFO 24.

The QNX recorder (flightrec/daemon/resmgr_qnx.cpp) prints one line per client:
  [flightrec] Priority inheritance: 'veh_ctrl' (pid 7) sent at priority 24; /dev/flightrec handled it at priority 24 (lowest of its first 8 messages)
"""
import re
import sys

LINE = re.compile(
    r"Priority inheritance: '([^']*)' \(pid (\d+)\) sent at priority (\d+); "
    r"/dev/flightrec handled it at priority (\d+)"
)
EXPECTED = {"veh_ctrl", "perception_sim", "ai_planner"}
CONTROLLER_PRIO = 24


def check(log_text: str) -> list[str]:
    rows = [(m[1], int(m[3]), int(m[4])) for m in LINE.finditer(log_text)]
    errors = []
    for name, sent, handled in rows:
        print(f"  {name:<15} sent at priority {sent:>3}   handled at priority {handled:>3}")
        if sent != handled:
            errors.append(f"'{name}' sent at priority {sent} but /dev/flightrec handled it at {handled}")
    missing = EXPECTED - {name for name, _, _ in rows}
    if missing:
        errors.append(f"no priority line for {', '.join(sorted(missing))}")
    if any(name == "veh_ctrl" and sent != CONTROLLER_PRIO for name, sent, _ in rows):
        errors.append(f"veh_ctrl did not send at SCHED_FIFO {CONTROLLER_PRIO} (did pthread_setschedparam fail?)")
    return errors


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <daemon.log>", file=sys.stderr)
        return 2
    with open(sys.argv[1], encoding="utf-8", errors="replace") as f:
        errors = check(f.read())
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    if errors:
        return 1
    print("[OK] /dev/flightrec handled every client's messages at that client's own priority")
    return 0


if __name__ == "__main__":
    sys.exit(main())
