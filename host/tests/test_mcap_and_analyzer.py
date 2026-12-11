"""Automated end-to-end tests for qnx-mcap recordings, Foxglove bridge, and AI Post-Mortem."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import struct
import sys
import unittest
from pathlib import Path

HOST_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOST_DIR))

from ai_postmortem import analyze_mcap, parse_sanitizer_report, render_markdown_report
from llm_planner import AI_CMD_MAGIC, interpret_prompt, pack_ai_udp_cmd
from foxglove_bridge import (
    FoxgloveBridgeServer,
    OP_BINARY_MESSAGE_DATA,
    encode_foxglove_binary_message,
    encode_ws_frame,
    read_ws_frame,
)
from mcap_reader_pure import MCAP_MAGIC, read_mcap_file


class TestQnxMcapAndPostmortem(unittest.TestCase):
    def _find_smoke_dir(self) -> Path:
        env_dir = os.environ.get("FLIGHTREC_TEST_DIR", "/tmp/flightrec_smoke")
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
        self.assertGreaterEqual(rep["ms_before_disconnect"], 0.0)

        md = render_markdown_report(report)
        self.assertIn("AddressSanitizer Report Recovered from the Black Box", md)


if __name__ == "__main__":
    unittest.main()
