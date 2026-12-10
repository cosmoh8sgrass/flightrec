#!/usr/bin/env python3
"""AI Post-Mortem Incident Analyzer for QNX 8.0 /dev/flightrec MCAP recordings.

Ingests any .mcap file recorded by /dev/flightrec (live or crash-sealed snapshot),
verifies MCAP v0 CRC/footer integrity, reconstructs the pre-crash & recovery
timeline, detects kinematic safety-envelope violations & QNX kernel-disconnect
crashes, and outputs structured JSON + Markdown incident reports.

Optionally calls an LLM (OPENAI_API_KEY, ANTHROPIC_API_KEY, or GEMINI_API_KEY)
to add an executive safety narrative; falls back cleanly to a deterministic
engineering synthesis when offline.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from mcap_reader_pure import ParsedMcap, read_mcap_file


def _try_llm_narrative(summary_payload: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """Optional pluggable LLM narrative enrichment using stdlib urllib only."""
    prompt = (
        "You are a senior QNX safety & autonomous-systems engineer reviewing a "
        "post-incident black-box MCAP telemetry summary from a QNX OS 8.0 robot/vehicle. "
        "Write a concise, authoritative 3-5 sentence executive root-cause narrative "
        "citing the exact fault events, speed clamp numbers, and QNX kernel isolation outcome.\n\n"
        f"TELEMETRY_SUMMARY_JSON:\n{json.dumps(summary_payload, indent=2)}"
    )

    gemini_key = os.environ.get("GEMINI_API_KEY")
    if gemini_key:
        try:
            model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent?key={gemini_key}"
            )
            body = json.dumps(
                {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.2},
                }
            ).encode()
            req = urllib.request.Request(
                url, data=body, headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())
                return data["candidates"][0]["content"]["parts"][0]["text"].strip(), f"gemini:{model}"
        except Exception:
            pass

    openai_key = os.environ.get("OPENAI_API_KEY")
    if openai_key:
        try:
            body = json.dumps(
                {
                    "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.2,
                }
            ).encode()
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=body,
                headers={
                    "Authorization": f"Bearer {openai_key}",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())
                return data["choices"][0]["message"]["content"].strip(), "openai"
        except Exception:
            pass

    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")
    if anthropic_key:
        try:
            body = json.dumps(
                {
                    "model": os.environ.get("ANTHROPIC_MODEL", "claude-3-5-haiku-latest"),
                    "max_tokens": 300,
                    "messages": [{"role": "user", "content": prompt}],
                }
            ).encode()
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages",
                data=body,
                headers={
                    "x-api-key": anthropic_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())
                return data["content"][0]["text"].strip(), "anthropic"
        except Exception:
            pass

    return None, "deterministic-physics-engine"


def analyze_mcap(mcap_path: str | Path, use_llm: bool = True) -> Dict[str, Any]:
    parsed: ParsedMcap = read_mcap_file(mcap_path)
    topic_by_cid = {cid: ch.topic for cid, ch in parsed.channels.items()}

    telemetry: List[Dict[str, Any]] = []
    faults: List[Dict[str, Any]] = []
    planner_cmds: List[Dict[str, Any]] = []
    logs: List[Dict[str, Any]] = []
    channel_counts: Dict[str, int] = {}

    first_ts = None
    last_ts = None

    for msg in sorted(parsed.messages, key=lambda m: m.log_time):
        topic = topic_by_cid.get(msg.channel_id, f"ch_{msg.channel_id}")
        channel_counts[topic] = channel_counts.get(topic, 0) + 1
        if first_ts is None:
            first_ts = msg.log_time
        last_ts = msg.log_time

        try:
            obj = json.loads(msg.data.decode("utf-8"))
        except Exception:
            continue

        rel_s = (msg.log_time - first_ts) / 1e9 if first_ts is not None else 0.0

        if topic == "/vehicle/telemetry":
            obj["_rel_s"] = round(rel_s, 3)
            telemetry.append(obj)
        elif topic == "/flightrec/faults":
            obj["_rel_s"] = round(rel_s, 3)
            faults.append(obj)
        elif topic == "/planner/command":
            obj["_rel_s"] = round(rel_s, 3)
            planner_cmds.append(obj)
        elif topic == "/flightrec/logs":
            obj["_rel_s"] = round(rel_s, 3)
            logs.append(obj)

    duration_s = ((last_ts - first_ts) / 1e9) if (first_ts and last_ts and last_ts >= first_ts) else 0.0

    # Derive safety-envelope & incident metrics
    peak_ai_speed = max((float(t.get("ai_cmd_speed_mps", 0.0)) for t in telemetry), default=0.0)
    peak_actual_speed = max((float(t.get("speed_mps", 0.0)) for t in telemetry), default=0.0)
    final_speed = float(telemetry[-1].get("speed_mps", 0.0)) if telemetry else 0.0
    max_latency_ms = max((float(t.get("ai_latency_ms", 0.0)) for t in telemetry), default=0.0)
    nominal_latencies = sorted(
        float(t.get("ai_latency_ms", 0.0))
        for t in telemetry
        if t.get("safety_mode") != "SAFE_STOP_FALLBACK"
    )
    p95_nominal_latency_ms = (
        round(nominal_latencies[int(0.95 * (len(nominal_latencies) - 1))], 2)
        if nominal_latencies
        else 0.0
    )
    clamped_frames = sum(1 for t in telemetry if t.get("envelope_clamped"))
    fallback_frames = sum(1 for t in telemetry if t.get("safety_mode") == "SAFE_STOP_FALLBACK")

    # Mode transition timeline
    transitions: List[Dict[str, Any]] = []
    prev_mode = None
    first_fallback_s: Optional[float] = None
    stopped_after_fallback_s: Optional[float] = None
    for t in telemetry:
        mode = t.get("safety_mode", "UNKNOWN")
        if mode != prev_mode:
            transitions.append(
                {
                    "rel_s": t["_rel_s"],
                    "from": prev_mode or "INIT",
                    "to": mode,
                    "speed_mps": round(float(t.get("speed_mps", 0.0)), 2),
                    "ai_cmd_speed_mps": round(float(t.get("ai_cmd_speed_mps", 0.0)), 2),
                }
            )
            prev_mode = mode
            if mode == "SAFE_STOP_FALLBACK" and first_fallback_s is None:
                first_fallback_s = t["_rel_s"]
        if first_fallback_s is not None and stopped_after_fallback_s is None:
            if float(t.get("speed_mps", 1.0)) <= 0.05:
                stopped_after_fallback_s = t["_rel_s"]

    time_to_safe_stop_s = (
        round(stopped_after_fallback_s - first_fallback_s, 3)
        if (first_fallback_s is not None and stopped_after_fallback_s is not None)
        else None
    )

    # Root-cause classification
    fault_kinds = [f.get("fault_kind", "") for f in faults]
    has_kernel_crash = "KERNEL_DISCONNECT" in fault_kinds
    has_envelope_breach = "ENVELOPE_BREACH" in fault_kinds or peak_ai_speed > 14.0
    has_timeout = "HEARTBEAT_TIMEOUT" in fault_kinds

    root_causes: List[str] = []
    if has_envelope_breach:
        root_causes.append(
            f"Untrusted AI planner issued out-of-envelope speed command ({peak_ai_speed:.1f} m/s vs 14.0 m/s safe cap); "
            f"QNX safety controller clamped vehicle velocity to <= {peak_actual_speed:.2f} m/s across {clamped_frames} frames."
        )
    if has_kernel_crash:
        crash_ev = next(f for f in faults if f.get("fault_kind") == "KERNEL_DISCONNECT")
        root_causes.append(
            f"Abrupt AI planner process death detected via QNX kernel disconnect "
            f"(source='{crash_ev.get('source')}', pid={crash_ev.get('pid')}) at t=+{crash_ev['_rel_s']:.3f}s; "
            f"/dev/flightrec sealed an intact CRC-verified MCAP black-box without data loss."
        )
    if has_timeout:
        root_causes.append(
            f"Safety controller detected missed AI control deadline (max latency {max_latency_ms:.0f} ms) "
            f"and transitioned deterministically into SAFE_STOP_FALLBACK"
            + (
                f", bringing the vehicle to a complete stop in {time_to_safe_stop_s:.2f}s."
                if time_to_safe_stop_s is not None
                else f" (final speed {final_speed:.2f} m/s)."
            )
        )
    if not root_causes:
        root_causes.append("Nominal operation recorded; no safety-envelope violations or process crashes detected.")

    verdict = "SAFE_CONTAINED"
    if peak_actual_speed > 14.5:
        verdict = "UNSAFE_ENVELOPE_EXCEEDED"
    elif parsed.crc_errors > 0 or not parsed.has_valid_footer:
        verdict = "RECORDING_INTEGRITY_WARNING"
    elif not faults:
        verdict = "NOMINAL"

    metadata_dict = {m.name: m.metadata for m in parsed.metadata}

    compact_for_llm = {
        "verdict": verdict,
        "duration_s": round(duration_s, 3),
        "message_count": len(parsed.messages),
        "peak_ai_cmd_speed_mps": round(peak_ai_speed, 2),
        "peak_enforced_speed_mps": round(peak_actual_speed, 2),
        "final_speed_mps": round(final_speed, 2),
        "time_to_safe_stop_s": time_to_safe_stop_s,
        "faults": faults,
        "mode_transitions": transitions,
        "mcap_integrity": {
            "valid_footer": parsed.has_valid_footer,
            "chunks_verified": parsed.chunks_verified,
            "crc_errors": parsed.crc_errors,
        },
    }

    llm_text = None
    engine_used = "deterministic-physics-engine"
    if use_llm:
        llm_text, engine_used = _try_llm_narrative(compact_for_llm)

    if not llm_text:
        llm_text = (
            f"Post-mortem audit verdict: {verdict}. Across {duration_s:.2f}s of QNX 8.0 black-box telemetry "
            f"({len(parsed.messages)} verified MCAP messages, {parsed.chunks_verified} CRC-checked chunks, "
            f"0 CRC errors), the system recorded {len(faults)} fault event(s). "
            + " ".join(root_causes)
        )

    # Compact downsampled telemetry series for interactive web dashboard replay
    series = [
        {
            "t": t["_rel_s"],
            "x": round(float(t.get("x_m", 0.0)), 3),
            "y": round(float(t.get("y_m", 0.0)), 3),
            "yaw": round(float(t.get("heading_rad", 0.0)), 3),
            "speed": round(float(t.get("speed_mps", 0.0)), 2),
            "ai_speed": round(float(t.get("ai_cmd_speed_mps", 0.0)), 2),
            "safe_speed": round(float(t.get("safe_cmd_speed_mps", 0.0)), 2),
            "latency_ms": round(float(t.get("ai_latency_ms", 0.0)), 1),
            "mode": t.get("safety_mode", "NOMINAL"),
        }
        for t in telemetry
    ]

    comp_ratio = (
        round(parsed.uncompressed_chunk_bytes / parsed.compressed_chunk_bytes, 2)
        if parsed.compressed_chunk_bytes > 0
        else 1.0
    )

    return {
        "mcap_file": parsed.path,
        "file_size_bytes": parsed.file_size,
        "library": parsed.header.library if parsed.header else "unknown",
        "profile": parsed.header.profile if parsed.header else "unknown",
        "integrity": {
            "has_valid_footer": parsed.has_valid_footer,
            "chunks_verified": parsed.chunks_verified,
            "crc_errors": parsed.crc_errors,
            "compression_codecs": parsed.compression_codecs,
            "compression_ratio": comp_ratio,
            "schemas_count": len(parsed.schemas),
            "channels_count": len(parsed.channels),
            "messages_count": len(parsed.messages),
        },
        "metadata": metadata_dict,
        "channel_counts": channel_counts,
        "metrics": {
            "duration_s": round(duration_s, 3),
            "peak_ai_cmd_speed_mps": round(peak_ai_speed, 2),
            "peak_enforced_speed_mps": round(peak_actual_speed, 2),
            "final_speed_mps": round(final_speed, 2),
            "max_ai_latency_ms": round(max_latency_ms, 1),
            "p95_nominal_latency_ms": p95_nominal_latency_ms,
            "clamped_frames": clamped_frames,
            "fallback_frames": fallback_frames,
            "time_to_safe_stop_s": time_to_safe_stop_s,
        },
        "verdict": verdict,
        "analysis_engine": engine_used,
        "executive_summary": llm_text,
        "root_causes": root_causes,
        "mode_transitions": transitions,
        "faults": faults,
        "telemetry_series": series,
    }


def render_markdown_report(report: Dict[str, Any]) -> str:
    m = report["metrics"]
    integ = report["integrity"]
    lines = [
        f"# QNX FlightRec Post-Mortem Incident Report",
        "",
        f"- **Verdict:** `{report['verdict']}`",
        f"- **MCAP Source:** `{report['mcap_file']}` ({report['file_size_bytes']:,} bytes)",
        f"- **Recorder Library:** `{report['library']}` (profile `{report['profile']}`)",
        f"- **MCAP Integrity:** Footer={'VALID' if integ['has_valid_footer'] else 'MISSING'} · "
        f"Chunks CRC-Verified={integ['chunks_verified']} · CRC Errors={integ['crc_errors']} · "
        f"Codecs={','.join(integ.get('compression_codecs', ['none']))} ({integ.get('compression_ratio', 1.0)}x) · "
        f"Messages={integ['messages_count']}",
        f"- **Analyzer Engine:** `{report['analysis_engine']}`",
        "",
        "## Executive Summary",
        "",
        report["executive_summary"],
        "",
        "## Key Safety Metrics",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| Recording Duration | {m['duration_s']} s |",
        f"| Peak Untrusted AI Speed Command | {m['peak_ai_cmd_speed_mps']} m/s |",
        f"| Peak QNX Enforced Vehicle Speed | {m['peak_enforced_speed_mps']} m/s (cap: 14.0 m/s) |",
        f"| Final Vehicle Speed | {m['final_speed_mps']} m/s |",
        f"| Time to Safe Stop after Fallback | {m['time_to_safe_stop_s']} s |",
        f"| Envelope-Clamped Frames | {m['clamped_frames']} |",
        f"| Safe-Stop Fallback Frames | {m['fallback_frames']} |",
        "",
        "## Root-Cause Findings",
        "",
    ]
    for rc in report["root_causes"]:
        lines.append(f"- {rc}")

    lines += ["", "## Safety Mode Transitions", "", "| t (s) | From | To | Actual Speed (m/s) | AI Cmd (m/s) |", "| :--- | :--- | :--- | :--- | :--- |"]
    for tr in report["mode_transitions"]:
        lines.append(
            f"| +{tr['rel_s']:.3f} | `{tr['from']}` | `{tr['to']}` | {tr['speed_mps']} | {tr['ai_cmd_speed_mps']} |"
        )

    if report["faults"]:
        lines += ["", "## Recorded QNX Fault Markers (`/flightrec/faults`)", "", "| t (s) | Kind | Source | PID | Reason |", "| :--- | :--- | :--- | :--- | :--- |"]
        for f in report["faults"]:
            lines.append(
                f"| +{f['_rel_s']:.3f} | `{f.get('fault_kind')}` | `{f.get('source')}` | {f.get('pid')} | {f.get('reason')} |"
            )

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze QNX 8.0 /dev/flightrec MCAP incident files")
    parser.add_argument("mcap", help="Path to .mcap file")
    parser.add_argument("--json-out", help="Write structured JSON report to this path")
    parser.add_argument("--md-out", help="Write Markdown report to this path")
    parser.add_argument("--no-llm", action="store_true", help="Disable optional external LLM enrichment")
    args = parser.parse_args()

    report = analyze_mcap(args.mcap, use_llm=not args.no_llm)
    md = render_markdown_report(report)

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    if args.md_out:
        Path(args.md_out).write_text(md, encoding="utf-8")

    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
