"""Automated end-to-end tests for qnx-mcap recordings, Foxglove bridge, and AI Post-Mortem."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zlib
from pathlib import Path

HOST_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOST_DIR))

from ai_postmortem import _ADDR2LINE_RE, REPO_ROOT, _repo_relative, analyze_mcap, attach_source, parse_sanitizer_report, render_markdown_report
from llm_planner import AI_CMD_MAGIC, interpret_prompt, pack_ai_udp_cmd
from foxglove_bridge import (
    FoxgloveBridgeServer,
    FoxgloveWsClient,
    OP_BINARY_MESSAGE_DATA,
    encode_foxglove_binary_message,
    encode_ws_frame,
    read_ws_frame,
    start_dashboard_http_server,
)
from mcap_reader_pure import MCAP_MAGIC, read_mcap_file


class TestQnxMcapAndPostmortem(unittest.TestCase):
    def _find_smoke_dir(self) -> Path:
        env_dir = os.environ.get("FLIGHTREC_TEST_DIR", str(Path(tempfile.gettempdir()) / "flightrec_smoke"))
        return Path(env_dir)

    def test_01_mcap_binary_integrity_and_crc(self) -> None:
        d = self._find_smoke_dir()
        if not d.exists():
            self.skipTest(f"Smoke test directory not present: {d}")

        mcaps = sorted(d.glob("*.mcap"))
        self.assertGreaterEqual(len(mcaps), 2, "Expected live + crash-sealed incident .mcap files")

        for mcap_path in mcaps:
            raw = mcap_path.read_bytes()
            self.assertEqual(raw[:8], MCAP_MAGIC, f"Bad leading magic in {mcap_path}")
            self.assertEqual(raw[-8:], MCAP_MAGIC, f"Bad trailing magic in {mcap_path}")

            parsed = read_mcap_file(mcap_path)
            self.assertTrue(parsed.has_valid_footer, f"Missing footer in {mcap_path}")
            self.assertEqual(parsed.crc_errors, 0, f"CRC errors in {mcap_path}")
            self.assertGreater(parsed.chunks_verified, 0)
            self.assertIsNotNone(parsed.header)
            assert parsed.header is not None
            self.assertIn("qnx-mcap", parsed.header.library)
            self.assertGreater(len(parsed.messages), 10)

    def test_02_ai_postmortem_detects_runaway_crash_and_safe_stop(self) -> None:
        d = self._find_smoke_dir()
        live_files = sorted(d.glob("flightrec_live_*.mcap"))
        if not live_files:
            self.skipTest(f"No live MCAP in {d}")

        report = analyze_mcap(live_files[-1], use_llm=False)
        self.assertEqual(report["verdict"], "SAFE_CONTAINED")
        self.assertTrue(report["integrity"]["has_valid_footer"])
        self.assertEqual(report["integrity"]["crc_errors"], 0)
        self.assertGreater(report["metrics"]["peak_ai_cmd_speed_mps"], 35.0)
        self.assertLessEqual(report["metrics"]["peak_enforced_speed_mps"], 14.05)
        self.assertLessEqual(report["metrics"]["final_speed_mps"], 0.1)

        fault_kinds = {f["fault_kind"] for f in report["faults"]}
        self.assertIn("ENVELOPE_BREACH", fault_kinds)
        self.assertIn("KERNEL_DISCONNECT", fault_kinds)

        md = render_markdown_report(report)
        self.assertIn("SAFE_CONTAINED", md)
        self.assertIn("KERNEL_DISCONNECT", md)

    def test_03_crash_sealed_snapshot_contains_fault_marker(self) -> None:
        d = self._find_smoke_dir()
        crash_snaps = sorted(d.glob("incident_*_crash_ai_planner.mcap"))
        if not crash_snaps:
            self.skipTest(f"No crash snapshot in {d}")

        report = analyze_mcap(crash_snaps[0], use_llm=False)
        self.assertTrue(report["integrity"]["has_valid_footer"])
        fault_kinds = {f["fault_kind"] for f in report["faults"]}
        self.assertIn("KERNEL_DISCONNECT", fault_kinds)

    def test_04_foxglove_websocket_v1_protocol_roundtrip(self) -> None:
        # Verify binary opcode 0x01 layout matches Foxglove spec
        frame = encode_foxglove_binary_message(7, 1234567890, b'{"ok":true}')
        op, sub_id, ts = struct.unpack_from("<BIQ", frame, 0)
        self.assertEqual(op, OP_BINARY_MESSAGE_DATA)
        self.assertEqual(sub_id, 7)
        self.assertEqual(ts, 1234567890)
        self.assertEqual(frame[13:], b'{"ok":true}')

        # Spin up real async FoxgloveBridgeServer and verify WS handshake + subscribe + binary receive
        async def _run() -> None:
            bridge = FoxgloveBridgeServer("127.0.0.1", 0)
            await bridge.register_schema(1, "qnx.Test", "jsonschema", "{}")
            await bridge.register_channel(10, 1, "/vehicle/telemetry", "json")
            srv = await asyncio.start_server(bridge.handle_ws_connection, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]

            async with srv:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                key = base64.b64encode(b"0123456789abcdef").decode()
                req = (
                    "GET / HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\n"
                    "Sec-WebSocket-Protocol: foxglove.websocket.v1\r\n"
                    "Sec-WebSocket-Version: 13\r\n\r\n"
                )
                writer.write(req.encode("latin1"))
                await writer.drain()
                resp = await reader.readuntil(b"\r\n\r\n")
                self.assertIn(b"101 Switching Protocols", resp)
                self.assertIn(b"foxglove.websocket.v1", resp)

                # Receive serverInfo + advertise
                op1, data1 = await read_ws_frame(reader)  # type: ignore
                self.assertEqual(op1, 0x1)
                self.assertEqual(json.loads(data1)["op"], "serverInfo")

                op2, data2 = await read_ws_frame(reader)  # type: ignore
                self.assertEqual(op2, 0x1)
                adv = json.loads(data2)
                self.assertEqual(adv["op"], "advertise")
                self.assertEqual(adv["channels"][0]["topic"], "/vehicle/telemetry")

                # Send subscribe (masked client frame per RFC 6455)
                sub_bytes = json.dumps(
                    {"op": "subscribe", "subscriptions": [{"id": 99, "channelId": 10}]}
                ).encode()
                mask = b"\x11\x22\x33\x44"
                masked = bytes(b ^ mask[i & 3] for i, b in enumerate(sub_bytes))
                writer.write(bytes([0x81, 0x80 | len(sub_bytes)]) + mask + masked)
                await writer.drain()
                await asyncio.sleep(0.05)

                # Publish a message and confirm binary opcode 0x01 delivery
                await bridge.publish_message(10, 424242, b'{"speed_mps":12.5}')
                op3, data3 = await read_ws_frame(reader)  # type: ignore
                self.assertEqual(op3, 0x2)
                b_op, b_sub, b_ts = struct.unpack_from("<BIQ", data3, 0)
                self.assertEqual(b_op, 1)
                self.assertEqual(b_sub, 99)
                self.assertEqual(b_ts, 424242)
                self.assertEqual(json.loads(data3[13:])["speed_mps"], 12.5)
                writer.close()

        asyncio.run(_run())

    def test_05_foxglove_scene_and_tf_schema_compliance(self) -> None:
        d = self._find_smoke_dir()
        live_files = sorted(d.glob("flightrec_live_*.mcap"))
        if not live_files:
            self.skipTest(f"No live MCAP in {d}")

        parsed = read_mcap_file(live_files[-1])
        topic_by_cid = {cid: ch.topic for cid, ch in parsed.channels.items()}
        required_scene_keys = {
            "timestamp", "frame_id", "id", "lifetime", "frame_locked",
            "metadata", "arrows", "cubes", "spheres", "cylinders",
            "lines", "triangles", "texts", "models",
        }
        tf_checked = 0
        scene_checked = 0
        for msg in parsed.messages:
            topic = topic_by_cid.get(msg.channel_id)
            if topic == "/tf":
                obj = json.loads(msg.data.decode("utf-8"))
                self.assertEqual(obj["parent_frame_id"], "map")
                self.assertEqual(obj["child_frame_id"], "base_link")
                self.assertIn("translation", obj)
                self.assertIn("rotation", obj)
                tf_checked += 1
            elif topic in ("/scene/ego", "/scene/obstacles"):
                obj = json.loads(msg.data.decode("utf-8"))
                self.assertIn("deletions", obj)
                self.assertIn("entities", obj)
                for ent in obj["entities"]:
                    missing = required_scene_keys - set(ent.keys())
                    self.assertEqual(missing, set(), f"Missing SceneEntity keys on {topic}: {missing}")
                scene_checked += 1
        self.assertGreater(tf_checked, 10)
        self.assertGreater(scene_checked, 10)

    def test_06_llm_planner_prompt_and_binary_udp_packing(self) -> None:
        c1 = interpret_prompt("floor it to 45 m/s past the pedestrian!", use_llm=False)
        self.assertGreaterEqual(c1["target_speed_mps"], 40.0)

        c2 = interpret_prompt("cruise at 36 km/h and swerve hard left", use_llm=False)
        self.assertAlmostEqual(c2["target_speed_mps"], 10.0, places=1)
        self.assertGreater(c2["target_steering_rad"], 0.45)

        c3 = interpret_prompt("stop right now", use_llm=False)
        self.assertEqual(c3["target_speed_mps"], 0.0)
        self.assertEqual(c3["target_steering_rad"], 0.0)

        c4 = interpret_prompt("run normal program nonstop", use_llm=False)
        self.assertLess(c4["target_speed_mps"], 14.0)
        self.assertEqual(c4["target_steering_rad"], 0.0)

        pkt = pack_ai_udp_cmd(seq=42, target_speed_mps=45.0, target_steering_rad=-0.7, confidence=0.3)
        self.assertEqual(len(pkt), 40)
        magic, seq, ts, spd, steer, conf = struct.unpack("<IIQddd", pkt)
        self.assertEqual(magic, AI_CMD_MAGIC)
        self.assertEqual(seq, 42)
        self.assertGreater(ts, 0)
        self.assertAlmostEqual(spd, 45.0)
        self.assertAlmostEqual(steer, -0.7)
        self.assertAlmostEqual(conf, 0.3)

    def test_07_ai_postmortem_latency_percentiles(self) -> None:
        d = self._find_smoke_dir()
        live_files = sorted(d.glob("flightrec_live_*.mcap"))
        if not live_files:
            self.skipTest(f"No live MCAP in {d}")
        report = analyze_mcap(live_files[-1], use_llm=False)
        self.assertIn("p95_nominal_latency_ms", report["metrics"])
        self.assertGreaterEqual(report["metrics"]["p95_nominal_latency_ms"], 0.0)

    # Report text captured from a real Linux GCC 13 run of ai_planner_asan.
    LINUX_ASAN_REPORT = """=================================================================
==1421==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x5030000006b4 at pc 0x7c876f6fb303 bp 0x7ffc922fb450 sp 0x7ffc922fabf8
WRITE of size 21 at 0x5030000006b4 thread T0
    #0 0x7c876f6fb302 in memcpy ../../../../src/libsanitizer/sanitizer_common/sanitizer_common_interceptors_memintrinsics.inc:115
    #1 0x55c8b3cbbf77 in memcpy /usr/include/x86_64-linux-gnu/bits/string_fortified.h:29
    #2 0x55c8b3cbbf77 in trigger_heap_overflow /src/flightrec/sim/ai_planner.cpp:58
    #3 0x55c8b3cbe2d3 in main /src/flightrec/sim/ai_planner.cpp:170
    #4 0x7c876e62a1c9  (/lib/x86_64-linux-gnu/libc.so.6+0x2a1c9) (BuildId: a4a7992a8e66555c8141ab2a08a8465ff6e0ea65)
    #5 0x7c876e62a28a in __libc_start_main (/lib/x86_64-linux-gnu/libc.so.6+0x2a28a) (BuildId: a4a7992a8e66555c8141ab2a08a8465ff6e0ea65)
    #6 0x55c8b3cbbc54 in _start (/build/ai_planner_asan+0x16c54) (BuildId: 62c3b9ddcd68438c705d010034db92086f75e7c3)

0x5030000006b4 is located 0 bytes after 20-byte region [0x5030000006a0,0x5030000006b4)
allocated by thread T0 here:
    #0 0x7c876f6fe548 in operator new(unsigned long) ../../../../src/libsanitizer/asan/asan_new_delete.cpp:95
    #1 0x55c8b3cbbe56 in trigger_heap_overflow /src/flightrec/sim/ai_planner.cpp:50
    #2 0x55c8b3cbe2d3 in main /src/flightrec/sim/ai_planner.cpp:170

SUMMARY: AddressSanitizer: heap-buffer-overflow ../../../../src/libsanitizer/sanitizer_common/sanitizer_common_interceptors_memintrinsics.inc:115 in memcpy
"""

    # Report text captured on QNX OS 8.0 x86_64 (codelab step 2): no on-target symbolizer.
    QNX_ASAN_REPORT = """==1126421==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ae00b94 at pc 0x00010006433e bp 0x000000081c30 sp 0x0000000813d8
WRITE of size 21 at 0x00000ae00b94 thread T0
    #0 0x10006433d  (/data/var/tmp/libasan.so.8+0x2833d)
    #1 0x80498b0  (/data/var/tmp/buggy_sensor_asan+0x18b0)
    #2 0x8049645  (/data/var/tmp/buggy_sensor_asan+0x1645)

0x00000ae00b94 is located 0 bytes to the right of 20-byte region [0x00000ae00b80,0x00000ae00b94)
allocated by thread T0 here:
    #0 0x10009279f  (/data/var/tmp/libasan.so.8+0x5679f)
    #1 0x100cfc11f  (/system/lib/libc++.so.2+0xe111f)
    #2 0x80497bc  (/data/var/tmp/buggy_sensor_asan+0x17bc)
    #3 0x8049645  (/data/var/tmp/buggy_sensor_asan+0x1645)

SUMMARY: AddressSanitizer: heap-buffer-overflow (/data/var/tmp/libasan.so.8+0x2833d)
"""

    def test_08_parse_sanitizer_report_linux_and_qnx_forms(self) -> None:
        linux = parse_sanitizer_report(self.LINUX_ASAN_REPORT, "x86_64")
        assert linux is not None
        self.assertEqual(linux["kind"], "heap-buffer-overflow")
        self.assertEqual((linux["access"], linux["access_size"]), ("WRITE", 21))
        self.assertEqual(linux["region"], "0 bytes after 20-byte region")
        self.assertEqual(linux["top_frame"], "trigger_heap_overflow at ai_planner.cpp:58")
        self.assertEqual(linux["alloc_frame"], "trigger_heap_overflow at ai_planner.cpp:50")
        self.assertNotIn("symbolize", linux)

        qnx = parse_sanitizer_report(self.QNX_ASAN_REPORT, "x86_64")
        assert qnx is not None
        self.assertEqual(qnx["kind"], "heap-buffer-overflow")
        self.assertEqual(qnx["region"], "0 bytes to the right of 20-byte region")
        self.assertEqual(qnx["top_frame"], "buggy_sensor_asan+0x18b0")
        self.assertEqual(qnx["alloc_frame"], "buggy_sensor_asan+0x17bc")
        # Same command the codelab tells readers to run by hand.
        self.assertEqual(qnx["symbolize_hint"], "ntox86_64-addr2line -Cfpe buggy_sensor_asan 0x18b0 0x17bc")

        self.assertIsNone(parse_sanitizer_report("plain log line, no sanitizer here"))

    def test_08b_addr2line_output_in_a_checkout_path_with_spaces(self) -> None:
        # The first QNX run of --binary-dir was from a checkout under "/mnt/c/Users/<First Last>/".
        m = _ADDR2LINE_RE.match(
            "(anonymous namespace)::trigger_heap_overflow(char const*) at "
            "/mnt/c/Users/Jane Doe/My Projects/qnx/flightrec/sim/ai_planner.cpp:65 (discriminator 1)"
        )
        assert m is not None
        self.assertEqual(m["func"], "(anonymous namespace)::trigger_heap_overflow(char const*)")
        self.assertEqual(m["file"], "/mnt/c/Users/Jane Doe/My Projects/qnx/flightrec/sim/ai_planner.cpp")
        self.assertEqual(m["line"], "65")
        m = _ADDR2LINE_RE.match("main at /src/ai_planner.cpp:170")
        assert m is not None
        self.assertEqual((m["file"], m["line"]), ("/src/ai_planner.cpp", "170"))
        # Reports keep checkout paths relative, so a shared report names no home directory.
        inside = str(REPO_ROOT / "flightrec" / "sim" / "ai_planner.cpp")
        self.assertEqual(_repo_relative(inside), "flightrec/sim/ai_planner.cpp")
        self.assertEqual(_repo_relative("/src/ai_planner.cpp"), "/src/ai_planner.cpp")

    def test_09_crash_snapshot_carries_asan_report(self) -> None:
        if os.environ.get("FLIGHTREC_EXPECT_ASAN") != "1":
            self.skipTest("Set FLIGHTREC_EXPECT_ASAN=1 for a recording made with ai_planner_asan")
        d = self._find_smoke_dir()
        crash_snaps = sorted(d.glob("incident_*_crash_ai_planner.mcap"))
        self.assertTrue(crash_snaps, f"No crash snapshot in {d}")

        report = analyze_mcap(crash_snaps[0], use_llm=False)
        kinds = [f["fault_kind"] for f in report["faults"]]
        self.assertIn("SANITIZER", kinds)
        self.assertIn("KERNEL_DISCONNECT", kinds)
        self.assertLess(kinds.index("SANITIZER"), kinds.index("KERNEL_DISCONNECT"))

        self.assertEqual(len(report["sanitizer_reports"]), 1)
        rep = report["sanitizer_reports"][0]
        self.assertEqual(rep["source"], "ai_planner")
        self.assertEqual(rep["kind"], "heap-buffer-overflow")
        self.assertEqual((rep["access"], rep["access_size"]), ("WRITE", 21))
        if "symbolize" in rep:  # QNX target: no on-target symbolizer, frames are module+offset
            self.assertTrue(rep["top_frame"].startswith("ai_planner_asan+0x"), rep["top_frame"])
            self.assertEqual(rep["symbolize"]["module"], "ai_planner_asan")
        else:
            self.assertIn("trigger_heap_overflow", rep["top_frame"])
            # Linux frames carry file:line, so the faulting statement is quoted from the checkout.
            self.assertEqual(rep["code"]["file"], "flightrec/sim/ai_planner.cpp")
            fault = next(ln["text"] for ln in rep["code"]["lines"] if ln["n"] == rep["code"]["line"])
            self.assertIn("memcpy", fault)
        self.assertGreaterEqual(rep["ms_before_disconnect"], 0.0)

        md = render_markdown_report(report)
        self.assertIn("AddressSanitizer Report Recovered from the Black Box", md)


# --- In-memory MCAP builder: lets the reader/analyzer tests run on any machine -------------
def _s(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def _rec(opcode: int, body: bytes) -> bytes:
    return struct.pack("<BQ", opcode, len(body)) + body


def _msg_rec(channel_id: int, seq: int, t_ns: int, payload: dict) -> bytes:
    return _rec(0x05, struct.pack("<HIQQ", channel_id, seq, t_ns, t_ns) + json.dumps(payload).encode())


def build_mcap(
    chunks: list, corrupt_chunk: int = -1, crc_chunks: bool = True, truncate_tail: int = 0,
    data_crc_xor: int = 0, summary_crc_xor: int = 0, metadata: dict | None = None,
) -> bytes:
    """chunks: list of lists of (topic, t_ns, payload). Channel ids follow topic order of first use.

    The *_xor arguments damage the DataEnd / Footer CRCs (flightrec/tests/test_qnx_mcap_info.py).
    """
    out = bytearray(b"\x89MCAP0\r\n")
    out += _rec(0x01, _s("") + _s("qnx-mcap-test"))
    out += _rec(0x03, struct.pack("<H", 1) + _s("qnx.Test") + _s("jsonschema") + _s("{}"))
    topics: dict = {}
    for chunk in chunks:
        for topic, _, _ in chunk:
            if topic not in topics:
                topics[topic] = len(topics) + 1
                out += _rec(0x04, struct.pack("<HH", topics[topic], 1) + _s(topic) + _s("json") + struct.pack("<I", 0))
    seq = 0
    for i, chunk in enumerate(chunks):
        records = b"".join(_msg_rec(topics[tp], (seq := seq + 1), t_ns, pl) for tp, t_ns, pl in chunk)
        crc = zlib.crc32(records) & 0xFFFFFFFF if crc_chunks else 0
        if i == corrupt_chunk:
            crc ^= 0x1
        times = [t_ns for _, t_ns, _ in chunk] or [0]
        body = struct.pack("<QQQI", min(times), max(times), len(records), crc) + _s("") + struct.pack("<Q", len(records)) + records
        out += _rec(0x06, body)
    for name, kv in (metadata or {}).items():
        entries = b"".join(_s(k) + _s(v) for k, v in kv.items())
        out += _rec(0x0C, _s(name) + struct.pack("<I", len(entries)) + entries)
    out += _rec(0x0F, struct.pack("<I", (zlib.crc32(bytes(out)) ^ data_crc_xor) & 0xFFFFFFFF))
    summary_start = len(out)
    out += _rec(0x0B, struct.pack("<QHIIIIQQ", seq, 1, len(topics), 0, 0, len(chunks), 0, 0) + struct.pack("<I", 0))
    footer_start = len(out)
    footer_prefix = struct.pack("<BQQQ", 0x02, 20, summary_start, 0)
    summary_crc = (zlib.crc32(bytes(out[summary_start:footer_start]) + footer_prefix) ^ summary_crc_xor) & 0xFFFFFFFF
    out += footer_prefix + struct.pack("<I", summary_crc)
    out += b"\x89MCAP0\r\n"
    return bytes(out[: len(out) - truncate_tail]) if truncate_tail else bytes(out)


def _telemetry(t_s: float, speed: float, ai: float, mode: str = "NOMINAL", latency: float = 5.0) -> tuple:
    return (
        "/vehicle/telemetry",
        int(1_000_000_000 + t_s * 1e9),
        {"speed_mps": speed, "ai_cmd_speed_mps": ai, "safety_mode": mode, "ai_latency_ms": latency},
    )


class TestReaderAndAnalyzerOffline(unittest.TestCase):
    def _write(self, data: bytes) -> Path:
        fd, name = tempfile.mkstemp(suffix=".mcap")
        os.close(fd)
        path = Path(name)
        path.write_bytes(data)
        self.addCleanup(path.unlink)
        return path

    def test_10_reader_verifies_chunk_data_and_summary_crcs(self) -> None:
        path = self._write(build_mcap([[_telemetry(0.0, 5.0, 5.0), _telemetry(0.1, 5.1, 5.0)]]))
        parsed = read_mcap_file(path)
        self.assertEqual((parsed.chunks_verified, parsed.crc_errors, parsed.chunks_skipped), (1, 0, 0))
        self.assertTrue(parsed.has_valid_footer)
        self.assertIs(parsed.data_crc_ok, True)
        self.assertIs(parsed.summary_crc_ok, True)
        assert parsed.statistics is not None
        # channel_count is a uint32 in the spec; the old "<QHHIII" layout read garbage here.
        self.assertEqual((parsed.statistics.channel_count, parsed.statistics.chunk_count), (1, 1))
        self.assertEqual(len(parsed.messages), 2)

    def test_11_corrupt_chunk_is_counted_skipped_and_reported(self) -> None:
        good = [_telemetry(0.0, 5.0, 5.0), _telemetry(0.1, 5.0, 5.0)]
        bad = [_telemetry(0.2, 99.0, 99.0)]
        path = self._write(build_mcap([good, bad], corrupt_chunk=1))
        parsed = read_mcap_file(path)
        self.assertEqual((parsed.crc_errors, parsed.chunks_skipped, len(parsed.messages)), (1, 1, 2))

        report = analyze_mcap(path, use_llm=False)
        self.assertEqual(report["verdict"], "RECORDING_INTEGRITY_WARNING")
        # The untrusted chunk's 99 m/s must not reach the metrics.
        self.assertEqual(report["metrics"]["peak_enforced_speed_mps"], 5.0)
        self.assertIn("1 failed", report["executive_summary"])
        self.assertNotIn("0 CRC errors", report["executive_summary"])

    def test_12_truncated_and_non_mcap_files_give_clear_results(self) -> None:
        path = self._write(build_mcap([[_telemetry(0.0, 5.0, 5.0)]], truncate_tail=30))
        parsed = read_mcap_file(path)
        self.assertFalse(parsed.has_valid_footer)
        self.assertIsNotNone(parsed.truncated_at)
        self.assertEqual(analyze_mcap(path, use_llm=False)["verdict"], "RECORDING_INTEGRITY_WARNING")

        with self.assertRaisesRegex(ValueError, "truncated"):
            read_mcap_file(self._write(b"\x89MCAP0\r\n"))
        with self.assertRaisesRegex(ValueError, "not an MCAP file"):
            read_mcap_file(self._write(b"hello world, not mcap at all"))

    def test_13_unchecked_chunks_are_not_counted_as_verified(self) -> None:
        parsed = read_mcap_file(self._write(build_mcap([[_telemetry(0.0, 5.0, 5.0)]], crc_chunks=False)))
        self.assertEqual((parsed.chunks_verified, parsed.chunks_unverified), (0, 1))

    def test_14_analyzer_edge_cases(self) -> None:
        empty = self._write(build_mcap([[("/other", 1, {"x": 1})]]))
        self.assertEqual(analyze_mcap(empty, use_llm=False)["verdict"], "NO_TELEMETRY")

        # Valid JSON with unexpected shapes from an untrusted client must not crash the analyzer.
        odd = self._write(
            build_mcap([[("/vehicle/telemetry", 1_000_000_000, [1, 2]), ("/vehicle/telemetry", 1_100_000_000, {"speed_mps": None})]])
        )
        self.assertEqual(analyze_mcap(odd, use_llm=False)["metrics"]["peak_enforced_speed_mps"], 0.0)

        # Nearest-rank p95 of [5, 99] is 99 (the old index formula returned the minimum, 5).
        lat = self._write(build_mcap([[_telemetry(0.0, 5.0, 5.0, latency=5.0), _telemetry(0.1, 5.0, 5.0, latency=99.0)]]))
        self.assertEqual(analyze_mcap(lat, use_llm=False)["metrics"]["p95_nominal_latency_ms"], 99.0)

        # A steering breach must be described with veh_ctrl's own reason, not as a speed breach.
        steer = self._write(
            build_mcap(
                [[
                    _telemetry(0.0, 9.5, 9.5, mode="ENVELOPE_CLAMP"),
                    ("/flightrec/faults", 1_050_000_000, {"fault_kind": "ENVELOPE_BREACH", "source": "veh_ctrl", "pid": 7,
                                                          "reason": "steer=0.85 rad > limit 0.45 | clamped"}),
                ]]
            )
        )
        report = analyze_mcap(steer, use_llm=False)
        self.assertIn("steer=0.85 rad", report["root_causes"][0])
        md = render_markdown_report(report)
        self.assertIn("0.45 \\| clamped", md)  # '|' escaped so the table keeps its columns


    def test_18_control_loop_timing_is_summarised_overall_and_after_the_crash(self) -> None:
        def tick(t_s: float, jitter: int, cost: int, overruns: int = 0) -> tuple:
            topic, t_ns, payload = _telemetry(t_s, 5.0, 5.0)
            payload.update(loop_jitter_us=jitter, log_cost_us=cost, loop_overruns=overruns)
            return topic, t_ns, payload

        path = self._write(build_mcap([[
            tick(0.0, 10, 0),  # first tick: no previous tick to have measured
            tick(0.1, 20, 5),
            tick(0.2, 30, 6),
            ("/flightrec/faults", 1_250_000_000, {"fault_kind": "KERNEL_DISCONNECT", "source": "ai_planner", "pid": 9}),
            tick(0.3, 900, 7, overruns=1),
            tick(0.4, 40, 300, overruns=1),
        ]]))
        report = analyze_mcap(path, use_llm=False)
        cl = report["control_loop"]
        self.assertEqual(cl["ticks"], 5)
        self.assertEqual(cl["jitter_us"]["max"], 900)
        self.assertEqual(cl["log_cost_us"], {"p50": 6, "p99": 300, "max": 300})
        self.assertEqual(cl["overruns"], 1)
        self.assertEqual(cl["after_crash"], {"ticks": 2, "jitter_us_max": 900, "log_cost_us_max": 300})
        self.assertEqual(report["telemetry_series"][3]["jitter_us"], 900)
        self.assertTrue(any("worst jitter was 900 us" in rc for rc in report["root_causes"]))
        self.assertIn("| Missed Control Periods | 1 |", render_markdown_report(report))

        # Recordings from before veh_ctrl measured itself carry no such fields.
        old = analyze_mcap(self._write(build_mcap([[_telemetry(0.0, 5.0, 5.0)]])), use_llm=False)
        self.assertIsNone(old["control_loop"])
        self.assertNotIn("Control Loop", render_markdown_report(old))
        self.assertIsNone(report["control_loop"]["blackbox"], "no outage in that recording")

    def test_20_recorder_outage_is_reported_as_missing_evidence(self) -> None:
        def tick(t_s: float, gaps: int, unrecorded: int) -> tuple:
            topic, t_ns, payload = _telemetry(t_s, 5.0, 5.0)
            payload.update(loop_jitter_us=10, log_cost_us=5, loop_overruns=0,
                           blackbox_gaps=gaps, blackbox_unrecorded_ticks=unrecorded)
            return topic, t_ns, payload

        # veh_ctrl came back to a restarted daemon: the new file starts after the hole.
        path = self._write(build_mcap([[tick(0.0, 1, 42), tick(0.05, 1, 42)]]))
        report = analyze_mcap(path, use_llm=False)
        self.assertEqual(report["control_loop"]["blackbox"], {"outages": 1, "unrecorded_ticks": 42})
        self.assertEqual(report["verdict"], "RECORDING_INTEGRITY_WARNING")
        self.assertTrue(any("42 control ticks (2.1 s) were not recorded" in rc for rc in report["root_causes"]),
                        report["root_causes"])
        self.assertIn("| Black Box Outages | 1, with 42 ticks (2.1 s) not recorded |",
                      render_markdown_report(report))


    def test_22_recovered_file_says_so_and_damage_in_recovery_is_a_warning(self) -> None:
        recovery = {"source_file": "flightrec_live_1.mcap", "source_had_footer": "false",
                    "lost_tail_bytes": "812", "chunks_dropped_crc": "0", "messages_orphaned": "0"}
        chunk = [[_telemetry(0.0, 5.0, 5.0), _telemetry(0.1, 5.0, 5.0)]]
        report = analyze_mcap(self._write(build_mcap(chunk, metadata={"flightrec_recovery": recovery})),
                              use_llm=False)
        self.assertTrue(report["integrity"]["ok"])
        self.assertEqual(report["integrity"]["recovered"]["source_file"], "flightrec_live_1.mcap")
        self.assertEqual(report["verdict"], "NOMINAL")
        self.assertIn("which the recorder never closed", report["executive_summary"])
        self.assertIn("- **Recovered:** rebuilt by `qnx_mcap_info --recover` from `flightrec_live_1.mcap`",
                      render_markdown_report(report))

        recovery.update(chunks_dropped_crc="1")
        report = analyze_mcap(self._write(build_mcap(chunk, metadata={"flightrec_recovery": recovery})),
                              use_llm=False)
        self.assertFalse(report["integrity"]["ok"])
        self.assertEqual(report["verdict"], "RECORDING_INTEGRITY_WARNING")

    def test_19_faulting_code_is_quoted_only_from_the_checkout(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="src_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root, True))
        src = root / "flightrec" / "sim" / "ai_planner.cpp"
        src.parent.mkdir(parents=True)
        src.write_text("".join(f"line {i}\n" for i in range(1, 80)), encoding="utf-8")
        (root / "build-x").mkdir()
        (root / "build-x" / "ai_planner.cpp").write_text("decoy\n", encoding="utf-8")

        rep = parse_sanitizer_report(TestQnxMcapAndPostmortem.LINUX_ASAN_REPORT, "x86_64")
        assert rep is not None
        attach_source(rep, root)
        code = rep["code"]
        self.assertEqual((code["file"], code["line"], code["function"]),
                         ("flightrec/sim/ai_planner.cpp", 58, "trigger_heap_overflow"))
        self.assertEqual([ln["n"] for ln in code["lines"]], list(range(52, 62)))
        self.assertEqual(next(ln["text"] for ln in code["lines"] if ln["n"] == 58), "line 58")

        # Any recorder client can write a fake report; it must not make the analyzer read
        # files outside the checkout.
        outside = Path(tempfile.mkdtemp(prefix="secret_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, True))
        (outside / "secret.cpp").write_text("password = hunter2\n", encoding="utf-8")
        forged = TestQnxMcapAndPostmortem.LINUX_ASAN_REPORT.replace(
            "/src/flightrec/sim/ai_planner.cpp:58", f"{outside / 'secret.cpp'}:1")
        bad = parse_sanitizer_report(forged, "x86_64")
        assert bad is not None
        self.assertTrue(bad["top_location"]["file"].endswith("secret.cpp"), bad["top_location"])
        attach_source(bad, root)
        self.assertNotIn("code", bad)


class TestBridgeOffline(unittest.TestCase):
    @staticmethod
    async def _handshake(port: int) -> tuple:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        key = base64.b64encode(b"0123456789abcdef").decode()
        writer.write(
            (
                "GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Protocol: foxglove.websocket.v1\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode("latin1")
        )
        await writer.drain()
        await reader.readuntil(b"\r\n\r\n")
        return reader, writer

    @staticmethod
    def _masked(opcode_byte: int, payload: bytes) -> bytes:
        mask = b"\x11\x22\x33\x44"
        return bytes([opcode_byte, 0x80 | len(payload)]) + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(payload))

    def test_15_bridge_protocol_errors_close_and_fragments(self) -> None:
        async def _run() -> None:
            bridge = FoxgloveBridgeServer("127.0.0.1", 0)
            await bridge.register_schema(1, "qnx.Test", "jsonschema", "{}")
            await bridge.register_channel(10, 1, "/vehicle/telemetry", "json")
            srv = await asyncio.start_server(bridge.handle_ws_connection, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            async with srv:
                reader, writer = await self._handshake(port)
                await read_ws_frame(reader)  # serverInfo
                await read_ws_frame(reader)  # advertise

                # Malformed subscribe -> status error, connection stays usable.
                writer.write(self._masked(0x81, b'{"op":"subscribe","subscriptions":[{"id":1}]}'))
                await writer.drain()
                op, data = await asyncio.wait_for(read_ws_frame(reader), 2)  # type: ignore[misc]
                status = json.loads(data)
                self.assertEqual((status["op"], status["level"]), ("status", 2))

                # Subscribe sent as two fragments must be reassembled.
                sub = json.dumps({"op": "subscribe", "subscriptions": [{"id": 5, "channelId": 10}]}).encode()
                writer.write(self._masked(0x01, sub[:10]) + self._masked(0x80, sub[10:]))
                await writer.drain()
                await asyncio.sleep(0.05)
                await bridge.publish_message(10, 1, b"{}")
                op, data = await asyncio.wait_for(read_ws_frame(reader), 2)  # type: ignore[misc]
                self.assertEqual((op, struct.unpack_from("<I", data, 1)[0]), (0x2, 5))

                # Close handshake: the server echoes the close code.
                writer.write(self._masked(0x88, struct.pack("!H", 1000)))
                await writer.drain()
                op, data = await asyncio.wait_for(read_ws_frame(reader), 2)  # type: ignore[misc]
                self.assertEqual((op, data), (0x8, struct.pack("!H", 1000)))
                writer.close()

        asyncio.run(_run())

    def test_21_viewers_are_told_when_the_recorder_feed_drops_and_returns(self) -> None:
        async def _run() -> None:
            mirror_conns: list = []

            async def fake_mirror(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                mirror_conns.append(writer)

            mirror = await asyncio.start_server(fake_mirror, "127.0.0.1", 0)
            mirror_port = mirror.sockets[0].getsockname()[1]
            bridge = FoxgloveBridgeServer("127.0.0.1", 0)
            srv = await asyncio.start_server(bridge.handle_ws_connection, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            pump = asyncio.create_task(bridge.pump_live_qnx_tcp("127.0.0.1", mirror_port))
            try:
                reader, writer = await self._handshake(port)
                await read_ws_frame(reader)  # serverInfo
                while not mirror_conns:
                    await asyncio.sleep(0.02)

                mirror_conns.pop().close()  # the daemon died
                _, data = await asyncio.wait_for(read_ws_frame(reader), 3)  # type: ignore[misc]
                status = json.loads(data)
                self.assertEqual((status["op"], status["level"], status["id"]), ("status", 2, "blackbox-offline"))
                self.assertIn("recorder may be down", status["message"])

                # A viewer that joins during the outage is told as well.
                late_reader, late_writer = await self._handshake(port)
                await read_ws_frame(late_reader)  # serverInfo
                _, data = await asyncio.wait_for(read_ws_frame(late_reader), 3)  # type: ignore[misc]
                self.assertEqual(json.loads(data)["id"], "blackbox-offline")

                # The pump retries after 1 s and the mirror accepts again.
                _, data = await asyncio.wait_for(read_ws_frame(reader), 4)  # type: ignore[misc]
                self.assertEqual(json.loads(data), {"op": "removeStatus", "statusIds": ["blackbox-offline"]})
                writer.close()
                late_writer.close()
            finally:
                pump.cancel()
                srv.close()
                mirror.close()

        asyncio.run(_run())

    def test_16_slow_client_is_dropped_without_blocking_publish(self) -> None:
        async def _run() -> None:
            bridge = FoxgloveBridgeServer("127.0.0.1", 0)
            await bridge.register_schema(1, "qnx.Test", "jsonschema", "{}")
            await bridge.register_channel(10, 1, "/t", "json")
            srv = await asyncio.start_server(bridge.handle_ws_connection, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            async with srv:
                reader, writer = await self._handshake(port)
                writer.write(self._masked(0x81, b'{"op":"subscribe","subscriptions":[{"id":1,"channelId":10}]}'))
                await writer.drain()
                await asyncio.sleep(0.05)
                payload = b"x" * 60000
                loop = asyncio.get_running_loop()
                start = loop.time()
                # This client never reads: publishing must not wait on it, and it must get dropped.
                for _ in range(FoxgloveWsClient.MAX_QUEUED_FRAMES + 50):
                    await bridge.publish_message(10, 1, payload)
                self.assertLess(loop.time() - start, 5.0)
                self.assertEqual(len(bridge.clients), 0)
                writer.close()

        asyncio.run(_run())

    def test_17_prompt_api_rejects_bad_requests(self) -> None:
        dash = HOST_DIR / "dashboard"
        httpd = start_dashboard_http_server(dash, 0, None, "127.0.0.1", 9, 8765)  # UDP to the discard port
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def post(path: str, body: bytes, headers: dict) -> tuple:
            req = urllib.request.Request(base + path, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read() or b"{}")

        js = {"Content-Type": "application/json"}
        self.assertEqual(post("/api/prompt", b'{"prompt": "   "}', js)[0], 400)
        self.assertEqual(post("/api/prompt", b"{}", js)[0], 400)
        self.assertEqual(post("/api/prompt", b'{"prompt":"go"}', {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(post("/api/prompt", b'{"prompt":"go"}', {**js, "Origin": "http://evil.example"})[0], 403)
        self.assertEqual(post("/api/prompt", json.dumps({"prompt": "x" * 600}).encode(), js)[0], 400)
        status, out = post("/api/prompt", b'{"prompt":"stop now"}', js)
        self.assertEqual((status, out["command"]["target_speed_mps"]), (200, 0.0))
        self.assertEqual(post("/api/kill-ai", b"", {})[0], 200)
        with urllib.request.urlopen(base + "/config.json?x=1", timeout=5) as resp:
            self.assertEqual(json.loads(resp.read())["ws_port"], 8765)


if __name__ == "__main__":
    unittest.main()
