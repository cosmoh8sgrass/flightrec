#!/usr/bin/env python3
"""Zero-dependency Foxglove WebSocket (`foxglove.websocket.v1`) & Dashboard Bridge.

Connects either:
  1. LIVE to QNX 8.0 /dev/flightrec TCP mirror (`--qnx-host 127.0.0.1 --qnx-port 9876`), OR
  2. REPLAY from any recorded `.mcap` file (`--replay incident.mcap`)

Exposes:
  - Official `foxglove.websocket.v1` server on `ws://127.0.0.1:8765`
    (connect directly from Foxglove Studio -> Open Connection -> Foxglove WebSocket!)
  - Built-in Mission Control Web Dashboard on `http://127.0.0.1:8080`
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import http.server
import json
import socketserver
import struct
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Set, Tuple

from llm_planner import UdpCommandStreamer, interpret_prompt
from mcap_reader_pure import read_mcap_file

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_BINARY_MESSAGE_DATA = 0x01


def encode_foxglove_binary_message(sub_id: int, timestamp_ns: int, payload: bytes) -> bytes:
    """Official foxglove.websocket.v1 binary Message Data frame (opcode 0x01)."""
    return struct.pack("<BIQ", OP_BINARY_MESSAGE_DATA, sub_id, timestamp_ns) + payload


def encode_ws_frame(payload: bytes, is_binary: bool) -> bytes:
    opcode = 0x82 if is_binary else 0x81
    length = len(payload)
    if length < 126:
        header = bytes([opcode, length])
    elif length < 65536:
        header = struct.pack("!BBH", opcode, 126, length)
    else:
        header = struct.pack("!BBQ", opcode, 127, length)
    return header + payload


async def read_ws_frame(reader: asyncio.StreamReader) -> Optional[Tuple[int, bytes]]:
    try:
        hdr = await reader.readexactly(2)
    except asyncio.IncompleteReadError:
        return None
    opcode = hdr[0] & 0x0F
    masked = (hdr[1] & 0x80) != 0
    length = hdr[1] & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", await reader.readexactly(2))
    elif length == 127:
        (length,) = struct.unpack("!Q", await reader.readexactly(8))
    mask_key = await reader.readexactly(4) if masked else b""
    data = bytearray(await reader.readexactly(length))
    if masked:
        for i in range(length):
            data[i] ^= mask_key[i & 3]
    return opcode, bytes(data)


class FoxgloveWsClient:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        # channel_id -> subscription_id
        self.subscriptions: Dict[int, int] = {}

    async def send_json(self, obj: dict) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.writer.write(encode_ws_frame(raw, is_binary=False))
        await self.writer.drain()

    async def send_binary(self, payload: bytes) -> None:
        self.writer.write(encode_ws_frame(payload, is_binary=True))
        await self.writer.drain()


class FoxgloveBridgeServer:
    def __init__(self, ws_host: str = "127.0.0.1", ws_port: int = 8765) -> None:
        self.ws_host = ws_host
        self.ws_port = ws_port
        self.schemas: Dict[int, dict] = {}
        self.channels: Dict[int, dict] = {}
        self.clients: Set[FoxgloveWsClient] = set()

    def _channel_advertisement(self, ch: dict) -> dict:
        sch = self.schemas.get(ch["schema_id"], {})
        return {
            "id": ch["id"],
            "topic": ch["topic"],
            "encoding": ch["encoding"],
            "schemaName": sch.get("name", "unknown"),
            "schema": sch.get("data", "{}"),
            "schemaEncoding": sch.get("encoding", "jsonschema"),
        }

    async def register_schema(self, schema_id: int, name: str, encoding: str, data: str) -> None:
        self.schemas[schema_id] = {
            "id": schema_id,
            "name": name,
            "encoding": encoding,
            "data": data,
        }

    async def register_channel(self, channel_id: int, schema_id: int, topic: str, encoding: str) -> None:
        ch = {"id": channel_id, "schema_id": schema_id, "topic": topic, "encoding": encoding}
        self.channels[channel_id] = ch
        adv = {"op": "advertise", "channels": [self._channel_advertisement(ch)]}
        await self._broadcast_json(adv)

    async def publish_message(self, channel_id: int, timestamp_ns: int, payload: bytes) -> None:
        dead: list[FoxgloveWsClient] = []
        for client in list(self.clients):
            sub_id = client.subscriptions.get(channel_id)
            if sub_id is None:
                continue
            try:
                frame = encode_foxglove_binary_message(sub_id, timestamp_ns, payload)
                await client.send_binary(frame)
            except Exception:
                dead.append(client)
        for d in dead:
            self.clients.discard(d)

    async def _broadcast_json(self, obj: dict) -> None:
        dead: list[FoxgloveWsClient] = []
        for client in list(self.clients):
            try:
                await client.send_json(obj)
            except Exception:
                dead.append(client)
        for d in dead:
            self.clients.discard(d)

    async def handle_ws_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            header_bytes = await reader.readuntil(b"\r\n\r\n")
        except Exception:
            writer.close()
            return

        headers: Dict[str, str] = {}
        for line in header_bytes.decode("latin1").split("\r\n")[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        ws_key = headers.get("sec-websocket-key")
        if not ws_key:
            writer.close()
            return

        accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode()).digest()).decode()
        proto_header = ""
        if "foxglove.websocket.v1" in headers.get("sec-websocket-protocol", ""):
            proto_header = "Sec-WebSocket-Protocol: foxglove.websocket.v1\r\n"

        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n"
            f"{proto_header}\r\n"
        )
        writer.write(resp.encode("latin1"))
        await writer.drain()

        client = FoxgloveWsClient(reader, writer)
        self.clients.add(client)

        try:
            await client.send_json(
                {
                    "op": "serverInfo",
                    "name": "QNX 8.0 /dev/flightrec Foxglove Bridge",
                    "capabilities": ["time"],
                    "supportedEncodings": ["json"],
                    "metadata": {"os": "QNX OS 8.0", "port": "qnx-mcap/1.0"},
                }
            )
            if self.channels:
                await client.send_json(
                    {
                        "op": "advertise",
                        "channels": [
                            self._channel_advertisement(ch) for ch in self.channels.values()
                        ],
                    }
                )

            while True:
                frame = await read_ws_frame(reader)
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 0x8:  # close
                    break
                if opcode == 0x9:  # ping -> pong
                    writer.write(bytes([0x8A, len(payload)]) + payload)
                    await writer.drain()
                    continue
                if opcode == 0x1:  # text JSON control frame
                    try:
                        msg = json.loads(payload.decode("utf-8"))
                    except Exception:
                        continue
                    op = msg.get("op")
                    if op == "subscribe":
                        for sub in msg.get("subscriptions", []):
                            client.subscriptions[int(sub["channelId"])] = int(sub["id"])
                    elif op == "unsubscribe":
                        sub_ids = {int(x) for x in msg.get("subscriptionIds", [])}
                        client.subscriptions = {
                            cid: sid
                            for cid, sid in client.subscriptions.items()
                            if sid not in sub_ids
                        }
        finally:
            self.clients.discard(client)
            writer.close()

    async def pump_live_qnx_tcp(self, host: str, port: int) -> None:
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port)
                print(f"[foxglove_bridge] Connected to QNX /dev/flightrec mirror at {host}:{port}")
                while True:
                    line = await reader.readline()
                    if not line:
                        break
                    try:
                        evt = json.loads(line.decode("utf-8"))
                    except Exception:
                        continue
                    etype = evt.get("type")
                    if etype == "schema":
                        await self.register_schema(
                            int(evt["id"]), evt["name"], evt["encoding"], evt["data"]
                        )
                    elif etype == "channel":
                        await self.register_channel(
                            int(evt["id"]), int(evt["schema_id"]), evt["topic"], evt["encoding"]
                        )
                    elif etype == "message":
                        payload = json.dumps(evt["payload"]).encode("utf-8")
                        await self.publish_message(
                            int(evt["channel_id"]), int(evt["log_time_ns"]), payload
                        )
                writer.close()
            except Exception:
                await asyncio.sleep(1.0)

    async def pump_replay_mcap(self, mcap_path: str, loop: bool = True) -> None:
        parsed = read_mcap_file(mcap_path)
        for sch in parsed.schemas.values():
            await self.register_schema(
                sch.id, sch.name, sch.encoding, sch.data.decode("utf-8", errors="replace")
            )
        for ch in parsed.channels.values():
            await self.register_channel(ch.id, ch.schema_id, ch.topic, ch.message_encoding)

        msgs = sorted(parsed.messages, key=lambda m: m.log_time)
        print(f"[foxglove_bridge] Replaying {len(msgs)} messages from {mcap_path} on ws://{self.ws_host}:{self.ws_port}")
        while True:
            prev_ts = None
            for msg in msgs:
                if prev_ts is not None and msg.log_time > prev_ts:
                    dt = min((msg.log_time - prev_ts) / 1e9, 0.25)
                    if dt > 0:
                        await asyncio.sleep(dt)
                prev_ts = msg.log_time
                await self.publish_message(msg.channel_id, msg.log_time, msg.data)
            if not loop:
                break
            await asyncio.sleep(1.0)


def start_dashboard_http_server(
    dashboard_dir: Path,
    http_port: int,
    report_json: Optional[Path],
    qnx_host: str = "127.0.0.1",
    qnx_udp_port: int = 15555,
) -> None:
    udp_streamer = UdpCommandStreamer(qnx_host, qnx_udp_port)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(dashboard_dir), **kwargs)

        def do_GET(self):
            if self.path == "/report.json" and report_json and report_json.exists():
                data = report_json.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            super().do_GET()

        def _origin_allowed(self) -> bool:
            origin = self.headers.get("Origin", "")
            if not origin:
                return True  # Non-browser CLI callers (curl / tests)
            allowed = {
                f"http://127.0.0.1:{http_port}",
                f"http://localhost:{http_port}",
            }
            return origin in allowed

        def do_POST(self):
            if not self._origin_allowed():
                self.send_response(403)
                self.end_headers()
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > 4096:
                    raise ValueError("Request body too large (max 4096 bytes)")
                raw = self.rfile.read(length) if length > 0 else b"{}"
            except Exception as exc:
                out = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
                return

            if self.path == "/api/prompt":
                ctype = self.headers.get("Content-Type", "")
                if "application/json" not in ctype.lower():
                    out = json.dumps({"ok": False, "error": "Content-Type must be application/json"}).encode("utf-8")
                    self.send_response(415)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                    return
                try:
                    req_obj = json.loads(raw.decode("utf-8"))
                    prompt_text = str(req_obj.get("prompt", "")).strip()
                    cmd = interpret_prompt(prompt_text, use_llm=True)
                    udp_streamer.set_command(cmd)
                    out = json.dumps({"ok": True, "command": cmd}).encode("utf-8")
                    self.send_response(200)
                except Exception as exc:
                    out = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
                    self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
                return
            if self.path == "/api/kill-ai":
                udp_streamer.kill_stream()
                out = json.dumps({"ok": True, "status": "stopped_udp_stream"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", http_port), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"[foxglove_bridge] Mission Control dashboard at http://127.0.0.1:{http_port}")


async def run_bridge(args: argparse.Namespace) -> None:
    bridge = FoxgloveBridgeServer(args.ws_host, args.ws_port)
    server = await asyncio.start_server(bridge.handle_ws_connection, args.ws_host, args.ws_port)
    print(
        f"[foxglove_bridge] Foxglove WebSocket (foxglove.websocket.v1) listening on "
        f"ws://{args.ws_host}:{args.ws_port}"
    )

    if args.http_port > 0:
        dash_dir = Path(__file__).parent / "dashboard"
        report_path = Path(args.report_json) if args.report_json else None
        start_dashboard_http_server(
            dash_dir, args.http_port, report_path, args.qnx_host, args.qnx_udp_port
        )

    async with server:
        if args.replay:
            await bridge.pump_replay_mcap(args.replay, loop=not args.once)
        else:
            await bridge.pump_live_qnx_tcp(args.qnx_host, args.qnx_port)


def main() -> int:
    parser = argparse.ArgumentParser(description="QNX 8.0 /dev/flightrec -> Foxglove Studio WebSocket Bridge")
    parser.add_argument("--qnx-host", default="127.0.0.1", help="QNX target / QEMU forwarded host")
    parser.add_argument("--qnx-port", type=int, default=9876, help="QNX /dev/flightrec live mirror TCP port")
    parser.add_argument("--qnx-udp-port", type=int, default=15555, help="QNX veh_ctrl UDP command port")
    parser.add_argument("--ws-host", default="127.0.0.1")
    parser.add_argument("--ws-port", type=int, default=8765, help="Foxglove Studio WebSocket port")
    parser.add_argument("--http-port", type=int, default=8080, help="Mission Control dashboard port (0=off)")
    parser.add_argument("--replay", help="Replay an .mcap file instead of connecting live to QNX")
    parser.add_argument("--report-json", help="Optional post-mortem report.json served to the dashboard")
    parser.add_argument("--once", action="store_true", help="Exit after one replay pass")
    args = parser.parse_args()
    try:
        asyncio.run(run_bridge(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
