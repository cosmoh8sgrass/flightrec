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
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import llm_clients
from mcap_reader_pure import ParsedMcap, read_mcap_file


_SAN_KIND_RE = re.compile(r"ERROR: AddressSanitizer: ([\w-]+)")
_SAN_ACCESS_RE = re.compile(r"\b(READ|WRITE) of size (\d+)")
# GCC 12 (QNX SDP 8.0) prints "to the right of"; newer runtimes print "after".
_SAN_REGION_RE = re.compile(
    r"located (\d+) bytes (to the right of|to the left of|after|before|inside of) (\d+)-byte region"
)
_SAN_SYM_FRAME_RE = re.compile(r"^\s*#(\d+) 0x[0-9a-fA-F]+ in (.+?) (\S+?):(\d+)(?::\d+)?\s*$")
_SAN_RAW_FRAME_RE = re.compile(r"^\s*#(\d+) 0x[0-9a-fA-F]+\s+(?:in (\S+) )?\(([^)+]+)\+(0x[0-9a-fA-F]+)\)")
_RUNTIME_MODULE_HINTS = ("libasan", "libubsan", "libc.so", "libc++", "libstdc++", "ld-linux", "libgcc")
# addr2line -Cfp output: "trigger_heap_overflow(char const*) at /src/ai_planner.cpp:64 (discriminator 1)"
# The file can contain spaces (a checkout under "My Projects/"), so it runs to the last ":<line>".
_ADDR2LINE_RE = re.compile(r"^(?P<func>.+?) at (?P<file>.+):(?P<line>\d+)(?: \(discriminator \d+\))?$")
REPO_ROOT = Path(__file__).resolve().parents[1]
_SKIP_SOURCE_DIRS = {".git", "third_party", "recordings", "node_modules", "__pycache__"}


def _num(value: Any, default: float = 0.0) -> float:
    """float() that tolerates null/strings/garbage in client-supplied JSON."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out == out else default  # NaN -> default


def _percentile(sorted_values: List[float], pct: float) -> float:
    """Nearest-rank percentile of an already-sorted list."""
    if not sorted_values:
        return 0.0
    rank = max(1, math.ceil(pct / 100.0 * len(sorted_values)))
    return sorted_values[rank - 1]


def _md_cell(value: Any) -> str:
    """Makes a client-supplied string safe inside a Markdown table cell."""
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _is_runtime_frame(frame: Dict[str, Any]) -> bool:
    if "file" in frame:
        f = frame["file"]
        return "libsanitizer" in f or f.startswith("/usr/include/") or "sanitizer_common" in f
    module = os.path.basename(frame.get("module", ""))
    return module.startswith(_RUNTIME_MODULE_HINTS) or frame.get("function") == "_start"


def _parse_frames(section: str) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    for line in section.splitlines():
        m = _SAN_SYM_FRAME_RE.match(line)
        if m and "(" not in m.group(3):
            frames.append({"index": int(m.group(1)), "function": m.group(2), "file": m.group(3), "line": int(m.group(4))})
            continue
        m = _SAN_RAW_FRAME_RE.match(line)
        if m:
            fr: Dict[str, Any] = {"index": int(m.group(1)), "module": m.group(3), "offset": m.group(4)}
            if m.group(2):
                fr["function"] = m.group(2)
            frames.append(fr)
    return frames


def _short_function(name: str) -> str:
    """'(anonymous namespace)::trigger_heap_overflow(char const*)' -> 'trigger_heap_overflow',
    the name GCC's ASan symbolizer prints on Linux."""
    name = name.replace("(anonymous namespace)::", "")
    depth = 0
    for i in range(len(name) - 1, -1, -1):
        if name[i] == ")":
            depth += 1
        elif name[i] == "(":
            depth -= 1
            if depth == 0:
                return name[:i] if i > 0 else name
    return name


def _frame_str(frame: Optional[Dict[str, Any]]) -> Optional[str]:
    if frame is None:
        return None
    if "file" in frame:
        return f"{_short_function(frame['function'])} at {os.path.basename(frame['file'])}:{frame['line']}"
    return f"{os.path.basename(frame['module'])}+{frame['offset']}"


def _location(frame: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if frame is None or "file" not in frame:
        return None
    return {"function": _short_function(frame["function"]), "file": frame["file"], "line": frame["line"]}


def parse_sanitizer_report(text: str, arch: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Extracts the memory-error class, access, region and first user-code frames
    from an AddressSanitizer report (symbolized Linux or unsymbolized QNX form)."""
    kind_m = _SAN_KIND_RE.search(text)
    if not kind_m:
        return None
    access_m = _SAN_ACCESS_RE.search(text)
    region_m = _SAN_REGION_RE.search(text)

    alloc_split = re.split(r"^\s*(?:previously )?(?:allocated|freed) by thread .*$", text, maxsplit=1, flags=re.M)
    access_section = alloc_split[0]
    alloc_section = alloc_split[1].split("SUMMARY:")[0] if len(alloc_split) > 1 else ""
    access_frames = [f for f in _parse_frames(access_section) if not _is_runtime_frame(f)]
    alloc_frames = [f for f in _parse_frames(alloc_section) if not _is_runtime_frame(f)]

    excerpt_lines = [ln for ln in text.splitlines() if ln.strip() and not set(ln.strip()) <= {"="}]
    result: Dict[str, Any] = {
        "kind": kind_m.group(1),
        "access": access_m.group(1) if access_m else None,
        "access_size": int(access_m.group(2)) if access_m else None,
        "region": (
            f"{region_m.group(1)} bytes {region_m.group(2)} {region_m.group(3)}-byte region" if region_m else None
        ),
        "top_frame": _frame_str(access_frames[0] if access_frames else None),
        "alloc_frame": _frame_str(alloc_frames[0] if alloc_frames else None),
        "user_frames": [_frame_str(f) for f in access_frames[:6]],
        "excerpt": "\n".join(excerpt_lines[:16]),
        "top_location": _location(access_frames[0] if access_frames else None),
        "alloc_location": _location(alloc_frames[0] if alloc_frames else None),
    }

    roles = [(role, frames[0]) for role, frames in (("top", access_frames), ("alloc", alloc_frames))
             if frames and "file" not in frames[0]]
    if roles:
        module = os.path.basename(roles[0][1]["module"])
        roles = [(role, f) for role, f in roles if os.path.basename(f["module"]) == module]
        offsets = [f["offset"] for _, f in roles]
        tool = {"x86_64": "ntox86_64-addr2line", "aarch64le": "ntoaarch64-addr2line"}.get(arch or "", "addr2line")
        result["symbolize"] = {
            "tool": tool,
            "module": module,
            "offsets": offsets,
            "roles": [role for role, _ in roles],
            # Every frame but #0 holds a return address, which addr2line maps to the line
            # after the call; one byte back is the call itself (what ASan's symbolizer does).
            "lookup_offsets": [hex(int(f["offset"], 16) - (1 if f["index"] > 0 else 0)) for _, f in roles],
        }
        result["symbolize_hint"] = f"{tool} -Cfpe {module} {' '.join(offsets)}"
    return result


def _repo_relative(path: str) -> str:
    """addr2line prints the build's absolute source paths; inside this checkout, keep them
    relative so a shared report does not carry the builder's home directory."""
    try:
        return Path(path).resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except (OSError, ValueError):
        return path


def symbolize_report(rep: Dict[str, Any], binary_dir: str | Path, tool: Optional[str] = None) -> Optional[str]:
    """Resolves a report's module+offset frames (QNX) with addr2line and the host-side
    -g build of the crashed binary. Returns why it could not, or None on success."""
    sym = rep.get("symbolize")
    if not sym:
        return None
    tool = tool or sym["tool"]
    exe = shutil.which(tool)
    if exe is None:
        return f"{tool} not found on PATH"
    binary = Path(binary_dir) / sym["module"]
    if not binary.is_file():
        return f"{binary} not found"
    try:
        out = subprocess.run(
            [exe, "-Cfpe", str(binary), *sym["lookup_offsets"]],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return f"{tool} failed: {exc}"
    lines = [ln.strip() for ln in out.splitlines() if ln.strip() and not ln.lstrip().startswith("(inlined by)")]
    resolved = 0
    for role, line in zip(sym["roles"], lines):
        m = _ADDR2LINE_RE.match(line)
        if not m:
            continue
        frame = {"function": m["func"], "file": _repo_relative(m["file"]), "line": int(m["line"])}
        rep[f"{role}_frame" if role == "alloc" else "top_frame"] = _frame_str(frame)
        rep[f"{role}_location"] = _location(frame)
        resolved += 1
    if not resolved:
        return f"{tool} could not resolve {' '.join(sym['lookup_offsets'])} in {binary}"
    rep["symbolized_by"] = f"{os.path.basename(tool)} on {binary.name}"
    return None


def _find_source(reported: str, source_root: Path) -> Optional[Path]:
    """The checkout's copy of a file named in a sanitizer report. Only files inside
    source_root are ever read: the report text comes from a client of the recorder."""
    root = source_root.resolve()
    direct = Path(reported)
    if direct.is_absolute() and direct.is_file():
        try:
            direct.resolve().relative_to(root)
            return direct.resolve()
        except ValueError:
            pass
    name = os.path.basename(reported)
    want = [p for p in Path(reported).parts if p not in ("/", "..", ".")]
    best: Optional[Path] = None
    best_score = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_SOURCE_DIRS and not d.startswith("build")]
        if name not in filenames:
            continue
        cand = Path(dirpath) / name
        parts = cand.relative_to(root).parts
        score = 0  # how many trailing path components match the reported path
        while score < min(len(parts), len(want)) and parts[-1 - score] == want[-1 - score]:
            score += 1
        if score > best_score:
            best, best_score = cand, score
    return best


def attach_source(rep: Dict[str, Any], source_root: str | Path = REPO_ROOT) -> None:
    """Adds the lines around the faulting frame from the checkout, as rep['code']."""
    loc = rep.get("top_location")
    if not loc:
        return
    root = Path(source_root)
    path = _find_source(loc["file"], root)
    if path is None:
        return
    try:
        text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    n = loc["line"]
    if not 1 <= n <= len(text):
        return
    lo, hi = max(1, n - 6), min(len(text), n + 3)
    rep["code"] = {
        "file": path.relative_to(root.resolve()).as_posix(),
        "line": n,
        "function": loc["function"],
        "lines": [{"n": i, "text": text[i - 1]} for i in range(lo, hi + 1)],
    }


_NARRATIVE_SYSTEM = (
    "You are a senior QNX safety & autonomous-systems engineer reviewing a "
    "post-incident black-box MCAP telemetry summary from a robot/vehicle; recorded_on names the "
    "OS that made the recording (QNX OS 8.0, or the Linux verification build). "
    "Write a concise 3-5 sentence root-cause narrative citing the exact fault events, "
    "speed clamp numbers, and the crash isolation outcome. "
    "If control_loop is present, say whether recording disturbed the 20 Hz control loop, citing "
    "its worst wake-up jitter and logging cost after the crash and its missed periods. "
    "If control_loop.blackbox is set, the recorder was down for part of the run: say how many "
    "control ticks are missing from the evidence. "
    "If sanitizer_evidence is present, it is the crashed process's own AddressSanitizer "
    "report recovered from the black box: name the memory-error class, the faulting "
    "function/line (or module+offset), and the code fix it points to. If it carries a "
    "'code' excerpt from the checkout, quote the faulting line and propose the smallest "
    "change to it that removes the bug. "
    "If mcap_integrity shows CRC errors or skipped chunks, say the evidence is incomplete."
)


def _try_llm_narrative(summary_payload: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """Optional LLM narrative; falls back to the deterministic summary when no provider answers."""
    text, engine, errors = llm_clients.complete(
        _NARRATIVE_SYSTEM, f"TELEMETRY_SUMMARY_JSON:\n{json.dumps(summary_payload, indent=2)}"
    )
    for err in errors:
        print(f"[ai_postmortem] LLM narrative failed: {err}", file=sys.stderr)
    return (text, engine) if text else (None, "deterministic-physics-engine")


def _int_field(t: Dict[str, Any], key: str) -> Optional[int]:
    v = t.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
        return None
    return int(v)


def control_loop_stats(
    telemetry: List[Dict[str, Any]], telemetry_ns: List[int], crash_ns: Optional[int]
) -> Optional[Dict[str, Any]]:
    """Wake-up jitter and logging cost that veh_ctrl measured on itself, tick by tick.

    Returns None for recordings made before veh_ctrl reported these fields.
    """
    rows = [
        (ns, _int_field(t, "loop_jitter_us"), _int_field(t, "log_cost_us"), _int_field(t, "loop_overruns"))
        for t, ns in zip(telemetry, telemetry_ns)
    ]
    rows = [r for r in rows if r[1] is not None and r[2] is not None]
    if not rows:
        return None
    jitter = sorted(float(r[1]) for r in rows)
    # log_cost_us is the previous tick's cost, so the first tick's 0 is not a measurement.
    cost = sorted(float(r[2]) for r in rows[1:]) or [0.0]
    stats: Dict[str, Any] = {
        "ticks": len(rows),
        "period_ms": 50,
        "jitter_us": {
            "p50": int(_percentile(jitter, 50)),
            "p99": int(_percentile(jitter, 99)),
            "max": int(jitter[-1]),
        },
        "log_cost_us": {
            "p50": int(_percentile(cost, 50)),
            "p99": int(_percentile(cost, 99)),
            "max": int(cost[-1]),
        },
        "overruns": max((r[3] or 0) for r in rows),
        "after_crash": None,
        "blackbox": None,
    }
    # veh_ctrl counts the ticks it could not hand to /dev/flightrec while the daemon was
    # gone; the file cannot show them itself, since they never reached it.
    outages = max((_int_field(t, "blackbox_gaps") or 0) for t in telemetry)
    if outages:
        stats["blackbox"] = {
            "outages": outages,
            "unrecorded_ticks": max((_int_field(t, "blackbox_unrecorded_ticks") or 0) for t in telemetry),
        }
    if crash_ns is not None:
        after = [r for r in rows if r[0] >= crash_ns]
        if after:
            stats["after_crash"] = {
                "ticks": len(after),
                "jitter_us_max": max(r[1] for r in after),
                "log_cost_us_max": max(r[2] for r in after),
            }
    return stats


def analyze_mcap(
    mcap_path: str | Path,
    use_llm: bool = True,
    binary_dir: Optional[str | Path] = None,
    addr2line: Optional[str] = None,
    source_root: Optional[str | Path] = REPO_ROOT,
) -> Dict[str, Any]:
    parsed: ParsedMcap = read_mcap_file(mcap_path)
    topic_by_cid = {cid: ch.topic for cid, ch in parsed.channels.items()}

    telemetry: List[Dict[str, Any]] = []
    telemetry_ns: List[int] = []
    faults: List[Dict[str, Any]] = []
    planner_cmds: List[Dict[str, Any]] = []
    logs: List[Dict[str, Any]] = []
    log_times_ns: List[int] = []
    crash_ns: Optional[int] = None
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
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(obj, dict):
            continue

        rel_s = (msg.log_time - first_ts) / 1e9 if first_ts is not None else 0.0

        if topic == "/vehicle/telemetry":
            obj["_rel_s"] = round(rel_s, 3)
            telemetry.append(obj)
            telemetry_ns.append(msg.log_time)
        elif topic == "/flightrec/faults":
            obj["_rel_s"] = round(rel_s, 3)
            faults.append(obj)
            if obj.get("fault_kind") == "KERNEL_DISCONNECT" and crash_ns is None:
                crash_ns = msg.log_time
        elif topic == "/planner/command":
            obj["_rel_s"] = round(rel_s, 3)
            planner_cmds.append(obj)
        elif topic == "/flightrec/logs":
            obj["_rel_s"] = round(rel_s, 3)
            logs.append(obj)
            log_times_ns.append(msg.log_time)

    duration_s = (
        (last_ts - first_ts) / 1e9 if (first_ts is not None and last_ts is not None and last_ts >= first_ts) else 0.0
    )

    # Derive safety-envelope & incident metrics
    peak_ai_speed = max((_num(t.get("ai_cmd_speed_mps")) for t in telemetry), default=0.0)
    peak_actual_speed = max((_num(t.get("speed_mps")) for t in telemetry), default=0.0)
    final_speed = _num(telemetry[-1].get("speed_mps")) if telemetry else 0.0
    max_latency_ms = max((_num(t.get("ai_latency_ms")) for t in telemetry), default=0.0)
    # veh_ctrl reports 0.0 ms until the first AI command arrives; those frames are not latencies.
    nominal_latencies = sorted(
        _num(t.get("ai_latency_ms"))
        for t in telemetry
        if t.get("safety_mode") != "SAFE_STOP_FALLBACK" and _num(t.get("ai_latency_ms")) > 0.0
    )
    p95_nominal_latency_ms = round(_percentile(nominal_latencies, 95), 2)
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
                    "speed_mps": round(_num(t.get("speed_mps")), 2),
                    "ai_cmd_speed_mps": round(_num(t.get("ai_cmd_speed_mps")), 2),
                }
            )
            prev_mode = mode
            if mode == "SAFE_STOP_FALLBACK" and first_fallback_s is None:
                first_fallback_s = t["_rel_s"]
        if first_fallback_s is not None and stopped_after_fallback_s is None:
            if _num(t.get("speed_mps"), 1.0) <= 0.05:
                stopped_after_fallback_s = t["_rel_s"]

    time_to_safe_stop_s = (
        round(stopped_after_fallback_s - first_fallback_s, 3)
        if (first_fallback_s is not None and stopped_after_fallback_s is not None)
        else None
    )

    control_loop = control_loop_stats(telemetry, telemetry_ns, crash_ns)

    # Root-cause classification
    fault_kinds = [f.get("fault_kind", "") for f in faults]
    has_kernel_crash = "KERNEL_DISCONNECT" in fault_kinds
    has_envelope_breach = "ENVELOPE_BREACH" in fault_kinds or peak_ai_speed > 14.0
    has_timeout = "HEARTBEAT_TIMEOUT" in fault_kinds

    arch = next((m.metadata.get("arch") for m in parsed.metadata if m.metadata.get("arch")), None)
    recorded_on = next(
        (m.metadata.get("os") or m.metadata.get("platform") for m in parsed.metadata
         if m.metadata.get("os") or m.metadata.get("platform")),
        "an unnamed platform",
    )
    on_qnx = "QNX" in recorded_on
    sanitizer_reports: List[Dict[str, Any]] = []
    for lg, lg_ns in zip(logs, log_times_ns):
        text = str(lg.get("message", ""))
        if int(lg.get("level", 0)) < 5 or "AddressSanitizer" not in text:
            continue
        rep = parse_sanitizer_report(text, arch)
        if rep is None:
            continue
        if binary_dir is not None and rep.get("symbolize"):
            why = symbolize_report(rep, binary_dir, addr2line)
            if why:
                print(f"[ai_postmortem] could not symbolize the ASan frames: {why}", file=sys.stderr)
        if source_root is not None:
            attach_source(rep, source_root)
        rep["source"] = lg.get("name")
        rep["_rel_s"] = lg["_rel_s"]
        if crash_ns is not None and crash_ns >= lg_ns:
            rep["ms_before_disconnect"] = round((crash_ns - lg_ns) / 1e6, 3)
        sanitizer_reports.append(rep)

    root_causes: List[str] = []
    if has_envelope_breach:
        breach = next((f for f in faults if f.get("fault_kind") == "ENVELOPE_BREACH"), None)
        if breach is not None and breach.get("reason"):
            what = f"an out-of-envelope command (veh_ctrl: \"{breach['reason']}\")"
        else:
            what = f"an out-of-envelope speed command ({peak_ai_speed:.1f} m/s vs the 14.0 m/s cap)"
        root_causes.append(
            f"Untrusted AI planner issued {what}; the QNX safety controller kept the vehicle at "
            f"<= {peak_actual_speed:.2f} m/s and clamped {clamped_frames} frames."
        )
    for rep in sanitizer_reports:
        detail = ", ".join(
            x
            for x in (
                f"{rep['access']} of size {rep['access_size']}" if rep.get("access") else None,
                rep.get("region"),
            )
            if x
        )
        line = (
            f"The crashed process's own AddressSanitizer report was recovered from the black box: "
            f"{rep['kind']}{f' ({detail})' if detail else ''} in '{rep.get('source')}'; "
            f"faulting frame {rep.get('top_frame') or 'unresolved'}"
        )
        if rep.get("alloc_frame"):
            line += f"; object allocated in {rep['alloc_frame']}"
        if rep.get("ms_before_disconnect") is not None:
            line += f"; recorded {rep['ms_before_disconnect']:.1f} ms before the kernel disconnect"
        line += "."
        code = rep.get("code")
        if code:
            fault_line = next((ln["text"].strip() for ln in code["lines"] if ln["n"] == code["line"]), "")
            line += f" The faulting line is {code['file']}:{code['line']}: `{fault_line}`."
        elif rep.get("symbolize_hint") and not rep.get("symbolized_by"):
            line += f" Resolve the frames with `{rep['symbolize_hint']}`."
        root_causes.append(line)
    if has_kernel_crash:
        crash_ev = next(f for f in faults if f.get("fault_kind") == "KERNEL_DISCONNECT")
        root_causes.append(
            f"Abrupt death of '{crash_ev.get('source')}' (pid={crash_ev.get('pid')}) detected "
            + (
                "via the QNX kernel's _PULSE_CODE_DISCONNECT"
                if on_qnx
                else "when its connection to the recorder closed (this build's stand-in for QNX's kernel disconnect)"
            )
            + f" at t=+{crash_ev['_rel_s']:.3f}s; "
            + (
                "/dev/flightrec sealed the black box and this file passed every CRC check."
                if parsed.crc_errors == 0 and parsed.chunks_skipped == 0 and parsed.has_valid_footer
                else "/dev/flightrec sealed the black box, but this copy of the file is damaged (see integrity)."
            )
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
    if control_loop is not None:
        line = (
            f"veh_ctrl's 20 Hz control loop ran {control_loop['ticks']} ticks with worst wake-up jitter "
            f"{control_loop['jitter_us']['max']} us and {control_loop['overruns']} missed periods; handing each "
            f"tick's messages to /dev/flightrec took {control_loop['log_cost_us']['p99']} us at p99 "
            f"(max {control_loop['log_cost_us']['max']} us)"
        )
        after = control_loop.get("after_crash")
        if after:
            line += (
                f". From the crash on, while the recorder sealed and fsync'ed the snapshot, worst jitter was "
                f"{after['jitter_us_max']} us and worst logging cost {after['log_cost_us_max']} us "
                f"over {after['ticks']} ticks"
            )
        root_causes.append(line + ".")
        bb = control_loop.get("blackbox")
        if bb:
            root_causes.append(
                f"The controller lost /dev/flightrec {bb['outages']} time(s) and kept driving; "
                f"{bb['unrecorded_ticks']} control ticks ({bb['unrecorded_ticks'] * 0.05:.1f} s) were not recorded, "
                f"so this evidence has a hole."
            )
    # Written by `qnx_mcap_info --recover`, which rebuilds a file the recorder never closed.
    recovery = next((m.metadata for m in parsed.metadata if m.name == "flightrec_recovery"), None)
    recovery_damaged = False
    if recovery is not None:
        dropped = int(_num(recovery.get("chunks_dropped_crc")) or 0)
        orphaned = int(_num(recovery.get("messages_orphaned")) or 0)
        lost_tail = int(_num(recovery.get("lost_tail_bytes")) or 0)
        recovery_damaged = dropped > 0 or orphaned > 0
        line = (
            f"This file was rebuilt by qnx_mcap_info --recover from '{recovery.get('source_file', '?')}'"
        )
        if recovery.get("source_had_footer") == "false":
            line += (", which the recorder never closed (it was killed or lost power). It ends when the "
                     "recorder stopped, which may be before the incident did")
        line += f". Lost in recovery: {lost_tail} bytes of a half-written chunk"
        if recovery_damaged:
            line += f", {dropped} chunk(s) that failed CRC and {orphaned} message(s) whose channel was in one"
        root_causes.append(line + ".")
    if not root_causes:
        root_causes.append("Nominal operation recorded; no safety-envelope violations or process crashes detected.")

    integrity_ok = (
        parsed.crc_errors == 0
        and parsed.chunks_skipped == 0
        and parsed.has_valid_footer
        and parsed.truncated_at is None
        and not parsed.parse_errors
        and parsed.data_crc_ok is not False
        and parsed.summary_crc_ok is not False
        # A rebuilt file passes every CRC; what recovery had to drop is recorded inside it.
        and not recovery_damaged
    )
    verdict = "SAFE_CONTAINED"
    if peak_actual_speed > 14.5:
        verdict = "UNSAFE_ENVELOPE_EXCEEDED"
    elif not integrity_ok or (control_loop is not None and control_loop["blackbox"]):
        verdict = "RECORDING_INTEGRITY_WARNING"
    elif not telemetry:
        verdict = "NO_TELEMETRY"
    elif not faults:
        verdict = "NOMINAL"

    metadata_dict = {m.name: m.metadata for m in parsed.metadata}

    compact_for_llm = {
        "verdict": verdict,
        "recorded_on": recorded_on,
        "duration_s": round(duration_s, 3),
        "message_count": len(parsed.messages),
        "peak_ai_cmd_speed_mps": round(peak_ai_speed, 2),
        "peak_enforced_speed_mps": round(peak_actual_speed, 2),
        "final_speed_mps": round(final_speed, 2),
        "time_to_safe_stop_s": time_to_safe_stop_s,
        "control_loop": control_loop,
        "faults": faults,
        "mode_transitions": transitions,
        "mcap_integrity": {
            "valid_footer": parsed.has_valid_footer,
            "chunks_verified": parsed.chunks_verified,
            "crc_errors": parsed.crc_errors,
            "chunks_skipped": parsed.chunks_skipped,
            "recovered_from_unclosed_file": bool(recovery and recovery.get("source_had_footer") == "false"),
        },
        "sanitizer_evidence": [
            {k: v for k, v in rep.items() if k != "_rel_s"} for rep in sanitizer_reports
        ],
    }

    llm_text = None
    engine_used = "deterministic-physics-engine"
    if use_llm:
        llm_text, engine_used = _try_llm_narrative(compact_for_llm)

    if not llm_text:
        crc_note = f"{parsed.chunks_verified} chunks passed CRC, {parsed.crc_errors} failed"
        if parsed.chunks_unverified:
            crc_note += f", {parsed.chunks_unverified} carried no CRC"
        llm_text = (
            f"Post-mortem audit verdict: {verdict}. Across {duration_s:.2f}s of black-box telemetry recorded on "
            f"{recorded_on} ({len(parsed.messages)} MCAP messages; {crc_note}), the system recorded "
            f"{len(faults)} fault event(s). "
            + " ".join(root_causes)
        )

    # Compact downsampled telemetry series for interactive web dashboard replay
    series = [
        {
            "t": t["_rel_s"],
            "x": round(_num(t.get("x_m")), 3),
            "y": round(_num(t.get("y_m")), 3),
            "yaw": round(_num(t.get("heading_rad")), 3),
            "speed": round(_num(t.get("speed_mps")), 2),
            "ai_speed": round(_num(t.get("ai_cmd_speed_mps")), 2),
            "safe_speed": round(_num(t.get("safe_cmd_speed_mps")), 2),
            "latency_ms": round(_num(t.get("ai_latency_ms")), 1),
            "jitter_us": t.get("loop_jitter_us"),
            "log_cost_us": t.get("log_cost_us"),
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
            "ok": integrity_ok,
            "has_valid_footer": parsed.has_valid_footer,
            "chunks_verified": parsed.chunks_verified,
            "chunks_unverified": parsed.chunks_unverified,
            "chunks_skipped": parsed.chunks_skipped,
            "crc_errors": parsed.crc_errors,
            "data_crc_ok": parsed.data_crc_ok,
            "summary_crc_ok": parsed.summary_crc_ok,
            "truncated_at": parsed.truncated_at,
            "parse_errors": parsed.parse_errors,
            "recovered": recovery,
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
        "control_loop": control_loop,
        "verdict": verdict,
        "analysis_engine": engine_used,
        "executive_summary": llm_text,
        "root_causes": root_causes,
        "mode_transitions": transitions,
        "faults": faults,
        "sanitizer_reports": sanitizer_reports,
        "telemetry_series": series,
    }


def _crc_word(ok: Optional[bool]) -> str:
    return "n/a" if ok is None else ("OK" if ok else "MISMATCH")


def _control_loop_rows(cl: Optional[Dict[str, Any]]) -> List[str]:
    if not cl:
        return []
    rows = [
        f"| Control Loop Wake-up Jitter (p50 / p99 / max) | {cl['jitter_us']['p50']} / {cl['jitter_us']['p99']} / "
        f"{cl['jitter_us']['max']} us over {cl['ticks']} ticks at 20 Hz |",
        f"| Logging Cost per Tick (p50 / p99 / max) | {cl['log_cost_us']['p50']} / {cl['log_cost_us']['p99']} / "
        f"{cl['log_cost_us']['max']} us |",
        f"| Missed Control Periods | {cl['overruns']} |",
    ]
    after = cl.get("after_crash")
    if after:
        rows.append(
            f"| Worst Jitter / Logging Cost after the Crash | {after['jitter_us_max']} us / "
            f"{after['log_cost_us_max']} us over {after['ticks']} ticks |"
        )
    bb = cl.get("blackbox")
    if bb:
        rows.append(
            f"| Black Box Outages | {bb['outages']}, with {bb['unrecorded_ticks']} ticks "
            f"({bb['unrecorded_ticks'] * 0.05:.1f} s) not recorded |"
        )
    return rows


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
        f"Data CRC={_crc_word(integ.get('data_crc_ok'))} · Summary CRC={_crc_word(integ.get('summary_crc_ok'))} · "
        f"Codecs={','.join(integ.get('compression_codecs', ['none']))} ({integ.get('compression_ratio', 1.0)}x) · "
        f"Messages={integ['messages_count']}",
        f"- **Analyzer Engine:** `{report['analysis_engine']}`",
        *(
            [f"- **Damage:** {'; '.join(integ['parse_errors'])}"] if integ.get("parse_errors") else []
        ),
        *(
            [f"- **Truncated:** the file ends inside a record at byte {integ['truncated_at']}"]
            if integ.get("truncated_at") is not None
            else []
        ),
        *(
            [
                f"- **Recovered:** rebuilt by `qnx_mcap_info --recover` from "
                f"`{_md_cell(str(integ['recovered'].get('source_file', '?')))}` "
                f"(source had a Footer: {integ['recovered'].get('source_had_footer', '?')}; lost "
                f"{integ['recovered'].get('lost_tail_bytes', '?')} bytes at its end, "
                f"{integ['recovered'].get('chunks_dropped_crc', '?')} chunks that failed CRC)"
            ]
            if integ.get("recovered")
            else []
        ),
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
        "| Time to Safe Stop after Fallback | "
        + (f"{m['time_to_safe_stop_s']} s" if m["time_to_safe_stop_s"] is not None
           else ("not reached in this recording" if m["fallback_frames"] else "no fallback"))
        + " |",
        f"| Envelope-Clamped Frames | {m['clamped_frames']} |",
        f"| Safe-Stop Fallback Frames | {m['fallback_frames']} |",
        *_control_loop_rows(report.get("control_loop")),
        "",
        "## Root-Cause Findings",
        "",
    ]
    for rc in report["root_causes"]:
        lines.append(f"- {rc}")

    for rep in report.get("sanitizer_reports", []):
        lines += [
            "",
            "## AddressSanitizer Report Recovered from the Black Box",
            "",
            f"- **Process:** `{rep.get('source')}` · **Error:** `{rep['kind']}`"
            + (f" · **Access:** {rep['access']} of size {rep['access_size']}" if rep.get("access") else "")
            + (f" · **Region:** {rep['region']}" if rep.get("region") else ""),
            f"- **Faulting frame:** `{rep.get('top_frame') or 'unresolved'}`"
            + (f" · **Allocated at:** `{rep['alloc_frame']}`" if rep.get("alloc_frame") else ""),
        ]
        if rep.get("ms_before_disconnect") is not None:
            lines.append(f"- **Recorded:** {rep['ms_before_disconnect']:.1f} ms before the kernel disconnect")
        if rep.get("symbolized_by"):
            lines.append(f"- **Symbolized with:** {rep['symbolized_by']}")
        elif rep.get("symbolize_hint"):
            lines.append(f"- **Symbolize on the host:** `{rep['symbolize_hint']}`")
        fence = "````" if "```" in rep["excerpt"] else "```"
        lines += ["", f"{fence}text", rep["excerpt"], fence]
        code = rep.get("code")
        if code:
            body = "\n".join(
                f"{'>' if ln['n'] == code['line'] else ' '} {ln['n']:4d}  {ln['text']}" for ln in code["lines"]
            )
            cfence = "````" if "```" in body else "```"
            lines += ["", f"**Faulting code** (`{code['file']}`, in `{code['function']}`):", "", f"{cfence}cpp", body, cfence]

    lines += ["", "## Safety Mode Transitions", "", "| t (s) | From | To | Actual Speed (m/s) | AI Cmd (m/s) |", "| :--- | :--- | :--- | :--- | :--- |"]
    for tr in report["mode_transitions"]:
        lines.append(
            f"| +{tr['rel_s']:.3f} | `{tr['from']}` | `{tr['to']}` | {tr['speed_mps']} | {tr['ai_cmd_speed_mps']} |"
        )

    if report["faults"]:
        lines += ["", "## Recorded QNX Fault Markers (`/flightrec/faults`)", "", "| t (s) | Kind | Source | PID | Reason |", "| :--- | :--- | :--- | :--- | :--- |"]
        for f in report["faults"]:
            lines.append(
                f"| +{f['_rel_s']:.3f} | `{_md_cell(f.get('fault_kind'))}` | `{_md_cell(f.get('source'))}` | "
                f"{_md_cell(f.get('pid'))} | {_md_cell(f.get('reason'))} |"
            )

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze QNX 8.0 /dev/flightrec MCAP incident files")
    parser.add_argument("mcap", help="Path to .mcap file")
    parser.add_argument("--json-out", help="Write structured JSON report to this path")
    parser.add_argument("--md-out", help="Write Markdown report to this path")
    parser.add_argument("--no-llm", action="store_true", help="Disable optional external LLM enrichment")
    parser.add_argument(
        "--binary-dir",
        help="Host-side -g build of the crashed binaries (e.g. build-qnx-x86_64): resolves QNX's "
        "module+offset ASan frames with the target's addr2line",
    )
    parser.add_argument("--addr2line", help="addr2line to use instead of the one for the recording's arch")
    parser.add_argument(
        "--source-root",
        default=str(REPO_ROOT),
        help="Checkout to quote the faulting source lines from (default: this repository)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit with status 3 unless the verdict is SAFE_CONTAINED or NOMINAL (for CI and scripts)",
    )
    args = parser.parse_args()

    # Reports can carry LLM text and ASan excerpts that a Windows console code page can't encode.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    try:
        report = analyze_mcap(
            args.mcap,
            use_llm=not args.no_llm,
            binary_dir=args.binary_dir,
            addr2line=args.addr2line,
            source_root=args.source_root,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"[ai_postmortem] {exc}", file=sys.stderr)
        return 1
    md = render_markdown_report(report)

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    if args.md_out:
        Path(args.md_out).write_text(md, encoding="utf-8")

    print(md)
    if args.strict and report["verdict"] not in ("SAFE_CONTAINED", "NOMINAL"):
        print(f"[ai_postmortem] --strict: verdict is {report['verdict']}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
