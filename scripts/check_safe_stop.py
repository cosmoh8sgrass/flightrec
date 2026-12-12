#!/usr/bin/env python3
"""Checks post-mortem reports (host/ai_postmortem.py --json-out): after veh_ctrl engaged
SAFE_STOP_FALLBACK, the recording must show the vehicle reach a standstill.

The post-mortem's verdict only says the speed envelope held. A recording that ends while
the vehicle is still braking gets SAFE_CONTAINED too, so a run that stops its processes
too early, or seals the crash snapshot before the stop, would pass without ever showing
the safe stop.
"""
import json
import sys
from typing import Optional


def check(path: str) -> Optional[str]:
    with open(path, encoding="utf-8") as f:
        m = json.load(f)["metrics"]
    if not m["fallback_frames"]:
        return f"{path}: veh_ctrl never engaged SAFE_STOP_FALLBACK"
    stop_s = m["time_to_safe_stop_s"]
    if stop_s is None:
        return (
            f"{path}: the recording ends at {m['final_speed_mps']} m/s, before the vehicle stopped. "
            "Run veh_ctrl longer (--duration-ms), or give the recorder a longer --posttrigger-ms "
            "if this is a crash snapshot"
        )
    print(f"[OK] {path}: veh_ctrl stopped the vehicle {stop_s} s after engaging SAFE_STOP_FALLBACK")
    return None


def main() -> int:
    if len(sys.argv) < 2:
        print(f"usage: {sys.argv[0]} <report.json>...", file=sys.stderr)
        return 2
    errors = [e for e in map(check, sys.argv[1:]) if e]
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
