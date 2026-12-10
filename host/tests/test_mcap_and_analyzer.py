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

from ai_postmortem import analyze_mcap, render_markdown_report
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


if __name__ == "__main__":
    unittest.main()
