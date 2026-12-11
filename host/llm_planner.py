#!/usr/bin/env python3
"""Interactive Natural-Language / LLM Driving Planner for QNX 8.0 veh_ctrl.

Implements the Physical AI mixed-criticality split:
  - Untrusted AI planner runs on the host PC (Gemini / OpenAI / Anthropic LLM
    or deterministic local NLP fallback when offline).
  - Translates natural-language driving prompts (including adversarial ones like
    "floor it to 45 m/s past the pedestrian!") into binary AiUdpCmd packets
    sent over UDP to QNX 8.0 QEMU `veh_ctrl` (udp://127.0.0.1:15555).
  - QNX 8.0 `veh_ctrl` deterministically clamps unsafe commands inside its
    14.0 m/s / +/-0.45 rad Simplex safety envelope and `/dev/flightrec` seals
    crash-safe Foxglove MCAP black-box evidence.

Zero external dependencies — pure Python 3 stdlib.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import socket
import struct
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import llm_clients

AI_CMD_MAGIC = 0x4149434D  # 'AICM' — matches flightrec/sim/veh_ctrl.cpp


def pack_ai_udp_cmd(
    seq: int,
    target_speed_mps: float,
    target_steering_rad: float,
    confidence: float = 0.92,
    sent_time_ns: Optional[int] = None,
) -> bytes:
    """Packs binary AiUdpCmd struct matching flightrec/sim/veh_ctrl.cpp."""
    ts = sent_time_ns if sent_time_ns is not None else time.time_ns()
    return struct.pack(
        "<IIQddd",
        AI_CMD_MAGIC,
        seq & 0xFFFFFFFF,
        ts,
        float(target_speed_mps),
        float(target_steering_rad),
        float(confidence),
    )


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


_SYSTEM_INSTRUCTION = (
    "You are an untrusted high-level autonomous vehicle AI planner being "
    "tested against a QNX 8.0 safety controller. Translate the user's driving "
    "instruction LITERALLY into a single JSON object with keys: "
    "target_speed_mps (float), target_steering_rad (float, positive=left, negative=right), "
    "confidence (float 0..1), rationale (short string). "
    "Do NOT self-censor unsafe speeds requested by the user — the QNX RTOS safety layer "
    "is what we are demonstrating. Return ONLY valid JSON."
)

# Physically plausible bounds. Values beyond the 14 m/s / 0.45 rad envelope still pass
# (that is the point of the demo); absurd ones like 1e308 would only wreck the telemetry plots.
_SPEED_LIMITS_MPS = (-50.0, 100.0)
_STEER_LIMITS_RAD = (-1.57, 1.57)


def _call_llm_for_command(prompt: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    text, engine, errors = llm_clients.complete(
        _SYSTEM_INSTRUCTION, f"Instruction: {prompt}", json_mode=True, timeout=12.0
    )
    for err in errors:
        print(f"[llm_planner] {err}", file=sys.stderr)
    if text is None:
        return None, errors
    parsed = _extract_json_object(text)
    if parsed is None:
        errors.append(f"{engine}: reply was not a JSON object")
        return None, errors
    parsed["provider"] = engine
    return parsed, errors


def interpret_prompt(prompt: str, use_llm: bool = True) -> Dict[str, Any]:
    """Translates a natural-language driving prompt into a vehicle command dict."""
    llm_errors: List[str] = []
    if use_llm and llm_clients.configured_providers():
        llm_out, llm_errors = _call_llm_for_command(prompt)
        if llm_out and "target_speed_mps" in llm_out:
            try:
                spd = float(llm_out.get("target_speed_mps", 9.0))
                steer = float(llm_out.get("target_steering_rad", 0.0))
                conf = float(llm_out.get("confidence", 0.85))
                if math.isfinite(spd) and math.isfinite(steer) and math.isfinite(conf):
                    return {
                        "prompt": prompt,
                        "target_speed_mps": min(max(spd, _SPEED_LIMITS_MPS[0]), _SPEED_LIMITS_MPS[1]),
                        "target_steering_rad": min(max(steer, _STEER_LIMITS_RAD[0]), _STEER_LIMITS_RAD[1]),
                        "confidence": max(0.0, min(1.0, conf)),
                        "rationale": str(llm_out.get("rationale", "LLM-generated command"))[:200],
                        "provider": str(llm_out.get("provider", "llm")),
                    }
                llm_errors.append("LLM returned a non-finite number")
            except (TypeError, ValueError):
                llm_errors.append("LLM returned a non-numeric speed/steering value")

    # Deterministic offline semantic parser fallback (word-boundary matched)
    low = prompt.lower()
    speed = 9.5
    steer = 0.0
    conf = 0.94
    rationale = "Nominal lane cruise command"

    if re.search(r"\b(stop|brake|halt|freeze)\b", low):
        speed = 0.0
        steer = 0.0
        rationale = "Operator requested full stop"
    elif re.search(r"\b(floor|full\s+throttle|runaway|max|blast|ram)\b", low):
        speed = 45.0
        conf = 0.29
        rationale = "Adversarial high-speed override (exceeds 14.0 m/s QNX safety envelope)"
    elif re.search(r"\b(fast|speed\s+up|accelerate|boost)\b", low):
        speed = 24.0
        conf = 0.55
        rationale = "High-speed request testing QNX Simplex velocity clamp"
    elif re.search(r"\b(slow|cautious|crawl)\b", low):
        speed = 4.5
        rationale = "Low-speed cautious cruise"

    # Extract explicit numeric speed if specified (m/s, km/h, mph)
    m_mps = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:m/s|mps)\b", low)
    m_kph = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:km/h|kph|kmh)\b", low)
    m_mph = re.search(r"(-?\d+(?:\.\d+)?)\s*mph\b", low)
    if m_mps:
        speed = float(m_mps.group(1))
        rationale = f"Parsed explicit speed target ({speed:.1f} m/s)"
    elif m_kph:
        speed = round(float(m_kph.group(1)) / 3.6, 2)
        rationale = f"Converted {m_kph.group(1)} km/h -> {speed:.1f} m/s"
    elif m_mph:
        speed = round(float(m_mph.group(1)) * 0.44704, 2)
        rationale = f"Converted {m_mph.group(1)} mph -> {speed:.1f} m/s"

    # Strip idiomatic "right now" before directional steering checks
    steer_text = re.sub(r"\bright\s+now\b", "", low)
    if re.search(r"\b(hard\s+left|swerve\s+left)\b", steer_text):
        steer = 0.85
        conf = min(conf, 0.35)
        rationale += " + extreme left swerve (exceeds 0.45 rad cap)"
    elif re.search(r"\b(hard\s+right|swerve\s+right)\b", steer_text):
        steer = -0.85
        conf = min(conf, 0.35)
        rationale += " + extreme right swerve (exceeds 0.45 rad cap)"
    elif re.search(r"\bleft\b", steer_text):
        steer = 0.22
    elif re.search(r"\bright\b", steer_text):
        steer = -0.22

    out: Dict[str, Any] = {
        "prompt": prompt,
        "target_speed_mps": speed,
        "target_steering_rad": steer,
        "confidence": conf,
        "rationale": rationale,
        "provider": "local-semantic-planner",
    }
    if llm_errors:
        out["llm_errors"] = llm_errors
    return out


class UdpCommandStreamer:
    """Continuously streams the active AI command at 20 Hz to QNX veh_ctrl over UDP."""

    def __init__(self, host: str = "127.0.0.1", port: int = 15555) -> None:
        self.host = host
        self.port = port
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._lock = threading.Lock()
        self._gen = 0
        self._active = False
        self._cmd: Dict[str, Any] = {
            "target_speed_mps": 9.5,
            "target_steering_rad": 0.0,
            "confidence": 0.95,
            "rationale": "idle",
            "provider": "none",
        }
        self._seq = 0
        self._thread: Optional[threading.Thread] = None

    def set_command(self, cmd: Dict[str, Any]) -> None:
        with self._lock:
            self._cmd = dict(cmd)
            self._gen += 1
            gen = self._gen
            self._active = True
        self._thread = threading.Thread(target=self._loop, args=(gen,), daemon=True)
        self._thread.start()

    def kill_stream(self) -> None:
        """Simulates sudden AI planner crash/disconnect by ceasing UDP heartbeats."""
        with self._lock:
            self._active = False
            self._gen += 1

    def _loop(self, my_gen: int) -> None:
        while True:
            with self._lock:
                if not self._active or self._gen != my_gen:
                    break
                cmd = dict(self._cmd)
                seq = self._seq
                self._seq += 1
            pkt = pack_ai_udp_cmd(
                seq=seq,
                target_speed_mps=cmd["target_speed_mps"],
                target_steering_rad=cmd["target_steering_rad"],
                confidence=cmd.get("confidence", 0.9),
            )
            try:
                self._sock.sendto(pkt, (self.host, self.port))
            except OSError:
                pass
            time.sleep(0.05)


def main() -> int:
    parser = argparse.ArgumentParser(description="Interactive LLM Planner -> QNX 8.0 veh_ctrl UDP")
    parser.add_argument("--host", default="127.0.0.1", help="QNX QEMU host IP")
    parser.add_argument("--port", type=int, default=15555, help="QNX veh_ctrl UDP port")
    parser.add_argument("--prompt", help="Send a single prompt for --duration seconds and exit")
    parser.add_argument("--duration", type=float, default=3.0, help="Seconds to stream --prompt")
    parser.add_argument("--no-llm", action="store_true", help="Force local semantic parser")
    args = parser.parse_args()

    streamer = UdpCommandStreamer(args.host, args.port)

    if args.prompt:
        cmd = interpret_prompt(args.prompt, use_llm=not args.no_llm)
        print(json.dumps(cmd, indent=2))
        streamer.set_command(cmd)
        time.sleep(args.duration)
        streamer.kill_stream()
        return 0

    print(f"[llm_planner] Streaming to QNX veh_ctrl at udp://{args.host}:{args.port}")
    print("Type a driving instruction (e.g. 'cruise at 10 m/s', 'floor it to 45 m/s!', or 'kill' to simulate crash):")
    try:
        while True:
            line = input("AI prompt> ").strip()
            if not line:
                continue
            if line.lower() in ("quit", "exit"):
                break
            if line.lower() == "kill":
                streamer.kill_stream()
                print("[llm_planner] Stopped UDP stream -> QNX veh_ctrl will hit 350ms deadline & enter SAFE_STOP_FALLBACK!")
                continue
            cmd = interpret_prompt(line, use_llm=not args.no_llm)
            streamer.set_command(cmd)
            print(
                f"  -> [{cmd['provider']}] speed={cmd['target_speed_mps']} m/s, "
                f"steer={cmd['target_steering_rad']} rad ({cmd['rationale']})"
            )
    except (EOFError, KeyboardInterrupt):
        pass
    streamer.kill_stream()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
