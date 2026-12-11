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
import struct
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Dict, Optional, Set, Tuple

from llm_planner import UdpCommandStreamer, interpret_prompt
from mcap_reader_pure import read_mcap_file

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_BINARY_MESSAGE_DATA = 0x01
OFFLINE_STATUS_ID = "blackbox-offline"


def encode_foxglove_binary_message(sub_id: int, timestamp_ns: int, payload: bytes) -> bytes:
    """Official foxglove.websocket.v1 binary Message Data frame (opcode 0x01)."""
    return struct.pack("<BIQ", OP_BINARY_MESSAGE_DATA, sub_id, timestamp_ns) + payload


def encode_ws_frame(payload: bytes, is_binary: bool, opcode: Optional[int] = None) -> bytes:
    first = 0x80 | (opcode if opcode is not None else (0x2 if is_binary else 0x1))
    length = len(payload)
    if length < 126:
        header = bytes([first, length])
    elif length < 65536:
        header = struct.pack("!BBH", first, 126, length)
    else:
        header = struct.pack("!BBQ", first, 127, length)
    return header + payload


# Control messages from Foxglove/Lichtblick are small JSON; anything larger is a bug or abuse.
MAX_WS_MESSAGE_BYTES = 1 << 20


def _unmask(data: bytes, mask_key: bytes) -> bytes:
    # XOR as one big integer instead of a per-byte Python loop that would stall the event loop.
    n = len(data)
    if n == 0:
        return data
    key = (mask_key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(key, "little")).to_bytes(n, "little")


async def read_ws_frame(
    reader: asyncio.StreamReader, max_size: int = MAX_WS_MESSAGE_BYTES
) -> Optional[Tuple[int, bytes]]:
    """Reads one complete WebSocket message (reassembling fragments).

    Returns (opcode, payload), or None when the peer closed the stream, sent an oversized
    message, or broke the framing. Control frames (close/ping/pong) are returned as-is.
    """
    message_opcode: Optional[int] = None
    parts: list[bytes] = []
    total = 0
    try:
        while True:
            hdr = await reader.readexactly(2)
            fin = (hdr[0] & 0x80) != 0
            opcode = hdr[0] & 0x0F
            masked = (hdr[1] & 0x80) != 0
            length = hdr[1] & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", await reader.readexactly(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", await reader.readexactly(8))
            if total + length > max_size:
                return None
            mask_key = await reader.readexactly(4) if masked else b""
            data = await reader.readexactly(length)
            if masked:
                data = _unmask(data, mask_key)
            if opcode >= 0x8:  # control frames are never fragmented and may interleave
                return opcode, data
            if opcode != 0x0:
                if message_opcode is not None:
                    return None  # new data frame before the previous message finished
                message_opcode = opcode
            elif message_opcode is None:
                return None  # continuation without a start frame
            parts.append(data)
            total += length
            if fin:
                return message_opcode, b"".join(parts)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None


class FoxgloveWsClient:
    # Frames queued for a client that stopped reading. Past this it is dropped, so one stalled
    # viewer can't freeze replay or the live QNX stream for everyone else.
    MAX_QUEUED_FRAMES = 4096

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        # channel_id -> subscription_id
        self.subscriptions: Dict[int, int] = {}
        self.queue: "asyncio.Queue[Optional[bytes]]" = asyncio.Queue(maxsize=self.MAX_QUEUED_FRAMES)
        self.closed = False
        self._sender = asyncio.ensure_future(self._send_loop())

    async def _send_loop(self) -> None:
        try:
            while True:
                frame = await self.queue.get()
                if frame is None:
                    break
                self.writer.write(frame)
                await self.writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            self.close()

    def enqueue(self, frame: bytes) -> bool:
        if self.closed:
            return False
        try:
            self.queue.put_nowait(frame)
            return True
        except asyncio.QueueFull:
            peer = self.writer.get_extra_info("peername")
            print(f"[foxglove_bridge] Dropping slow WebSocket client {peer}: {self.MAX_QUEUED_FRAMES} frames queued")
            self.close()
            return False

    def send_json_nowait(self, obj: dict) -> bool:
        return self.enqueue(encode_ws_frame(json.dumps(obj).encode("utf-8"), is_binary=False))

    async def send_json(self, obj: dict) -> None:
        self.send_json_nowait(obj)

    async def send_binary(self, payload: bytes) -> None:
        self.enqueue(encode_ws_frame(payload, is_binary=True))

    async def finish(self) -> None:
        """Flushes what is queued (e.g. a close frame), then closes the socket."""
        if not self.closed:
            try:
                self.queue.put_nowait(None)
                await asyncio.wait_for(asyncio.shield(self._sender), timeout=1.0)
            except (asyncio.QueueFull, asyncio.TimeoutError, asyncio.CancelledError):
                pass
        self.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._sender.cancel()
        self.writer.close()


class FoxgloveBridgeServer:
    def __init__(self, ws_host: str = "127.0.0.1", ws_port: int = 8765) -> None:
        self.ws_host = ws_host
        self.ws_port = ws_port
        self.schemas: Dict[int, dict] = {}
        self.channels: Dict[int, dict] = {}
        self.clients: Set[FoxgloveWsClient] = set()
        # foxglove.websocket.v1 "status" shown while the recorder's live feed is down, so a
        # viewer that joins during the outage sees it too.
        self.offline_status: Optional[dict] = None

    async def set_recorder_offline(self, message: Optional[str]) -> None:
        if message is None:
            if self.offline_status is not None:
                self.offline_status = None
                await self._broadcast_json({"op": "removeStatus", "statusIds": [OFFLINE_STATUS_ID]})
            return
        if self.offline_status is not None:
            return  # once per outage: Foxglove lists every status it receives
        self.offline_status = {"op": "status", "level": 2, "id": OFFLINE_STATUS_ID, "message": message}
        await self._broadcast_json(self.offline_status)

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
        await self._broadcast_json({"op": "advertise", "channels": [self._channel_advertisement(ch)]})

    async def publish_message(self, channel_id: int, timestamp_ns: int, payload: bytes) -> None:
        for client in list(self.clients):
            sub_id = client.subscriptions.get(channel_id)
            if sub_id is None:
                continue
            if not client.enqueue(
                encode_ws_frame(encode_foxglove_binary_message(sub_id, timestamp_ns, payload), is_binary=True)
            ):
                self.clients.discard(client)

    async def _broadcast_json(self, obj: dict) -> None:
        for client in list(self.clients):
            if not client.send_json_nowait(obj):
                self.clients.discard(client)

    @staticmethod
    async def _reject_handshake(writer: asyncio.StreamWriter, status: str, extra: str = "") -> None:
        writer.write(f"HTTP/1.1 {status}\r\n{extra}Content-Length: 0\r\nConnection: close\r\n\r\n".encode("latin1"))
        try:
            await writer.drain()
        except ConnectionError:
            pass
        writer.close()

    def _handle_control_message(self, client: FoxgloveWsClient, payload: bytes) -> None:
        try:
            msg = json.loads(payload.decode("utf-8"))
            if not isinstance(msg, dict):
                raise ValueError("expected a JSON object")
            op = msg.get("op")
            if op == "subscribe":
                subs = [(int(s["channelId"]), int(s["id"])) for s in msg.get("subscriptions", [])]
                for cid, sid in subs:
                    if cid not in self.channels:
                        raise ValueError(f"unknown channelId {cid}")
                client.subscriptions.update(subs)
            elif op == "unsubscribe":
                sub_ids = {int(x) for x in msg.get("subscriptionIds", [])}
                client.subscriptions = {cid: sid for cid, sid in client.subscriptions.items() if sid not in sub_ids}
            else:
                raise ValueError(f"unsupported op {op!r}")
        except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
            # foxglove.websocket.v1 "status" op; level 2 = error. Keeps the connection open.
            client.send_json_nowait({"op": "status", "level": 2, "message": f"bad request: {exc}"})

    async def handle_ws_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            header_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return

        headers: Dict[str, str] = {}
        for line in header_bytes.decode("latin1").split("\r\n")[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        ws_key = headers.get("sec-websocket-key")
        if not ws_key or "websocket" not in headers.get("upgrade", "").lower():
            await self._reject_handshake(writer, "400 Bad Request")
            return
        if headers.get("sec-websocket-version") != "13":
            await self._reject_handshake(writer, "426 Upgrade Required", "Sec-WebSocket-Version: 13\r\n")
            return

        accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode()).digest()).decode()
        offered = [p.strip() for p in headers.get("sec-websocket-protocol", "").split(",")]
        proto_header = "Sec-WebSocket-Protocol: foxglove.websocket.v1\r\n" if "foxglove.websocket.v1" in offered else ""

        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n"
            f"{proto_header}\r\n"
        )
        writer.write(resp.encode("latin1"))
        try:
            await writer.drain()
        except ConnectionError:
            writer.close()
            return

        client = FoxgloveWsClient(reader, writer)
        # serverInfo and the current advertise go out before the client joins the broadcast set,
        # so a channel registered concurrently can't reach it first or twice.
        client.send_json_nowait(
            {
                "op": "serverInfo",
                "name": "QNX 8.0 /dev/flightrec Foxglove Bridge",
                "capabilities": [],
                "supportedEncodings": ["json"],
                "metadata": {"os": "QNX OS 8.0", "port": "qnx-mcap/1.0"},
            }
        )
        if self.channels:
            client.send_json_nowait(
                {"op": "advertise", "channels": [self._channel_advertisement(ch) for ch in self.channels.values()]}
            )
        if self.offline_status is not None:
            client.send_json_nowait(self.offline_status)
        self.clients.add(client)

        try:
            while not client.closed:
                frame = await read_ws_frame(reader)
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 0x8:  # close: echo the status code back, per RFC 6455 section 5.5.1
                    client.enqueue(encode_ws_frame(payload[:2], is_binary=False, opcode=0x8))
                    break
                if opcode == 0x9:  # ping -> pong
                    client.enqueue(encode_ws_frame(payload[:125], is_binary=False, opcode=0xA))
                    continue
                if opcode == 0x1:
                    self._handle_control_message(client, payload)
        finally:
            self.clients.discard(client)
            await client.finish()

    async def pump_live_qnx_tcp(self, host: str, port: int) -> None:
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port, limit=MAX_WS_MESSAGE_BYTES)
            except OSError as exc:
                print(f"[foxglove_bridge] QNX mirror {host}:{port} not reachable ({exc}); retrying in 1 s")
                await self.set_recorder_offline(
                    f"no live feed from /dev/flightrec at {host}:{port} ({exc}); the recorder may be down. Retrying every 1 s."
                )
                await asyncio.sleep(1.0)
                continue
            print(f"[foxglove_bridge] Connected to QNX /dev/flightrec mirror at {host}:{port}")
            await self.set_recorder_offline(None)
            bad_events = 0
            reason = "QNX side closed the connection"
            try:
                while True:
                    line = await reader.readline()
                    if not line:
                        break
                    try:
                        await self._apply_live_event(json.loads(line.decode("utf-8")))
                    except (ValueError, KeyError, TypeError) as exc:
                        bad_events += 1
                        if bad_events <= 5:
                            print(f"[foxglove_bridge] Skipping malformed live event ({exc})")
            except (ConnectionError, asyncio.LimitOverrunError, ValueError) as exc:
                reason = str(exc) or type(exc).__name__
            finally:
                writer.close()
            print(f"[foxglove_bridge] Live mirror disconnected: {reason}; {bad_events} malformed events skipped")
            await self.set_recorder_offline(
                f"lost the live feed from /dev/flightrec at {host}:{port} ({reason}); the recorder may be down. "
                "Retrying every 1 s."
            )
            await asyncio.sleep(1.0)

    async def _apply_live_event(self, evt: dict) -> None:
        etype = evt.get("type")
        if etype == "schema":
            await self.register_schema(int(evt["id"]), evt["name"], evt["encoding"], evt["data"])
        elif etype == "channel":
            await self.register_channel(int(evt["id"]), int(evt["schema_id"]), evt["topic"], evt["encoding"])
        elif etype == "message":
            payload = json.dumps(evt["payload"]).encode("utf-8")
            await self.publish_message(int(evt["channel_id"]), int(evt["log_time_ns"]), payload)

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
        if not msgs:
            return
        first_ts = msgs[0].log_time
        while True:
            # Re-base each pass on the wall clock so timestamps keep increasing across loops;
            # resending the original times would make viewers draw pass 2 on top of pass 1.
            base_ns = time.time_ns()
            prev_ts = None
            for msg in msgs:
                if prev_ts is not None and msg.log_time > prev_ts:
                    dt = min((msg.log_time - prev_ts) / 1e9, 0.25)
                    if dt > 0:
                        await asyncio.sleep(dt)
                prev_ts = msg.log_time
                await self.publish_message(msg.channel_id, base_ns + (msg.log_time - first_ts), msg.data)
            if not loop:
                break
            await asyncio.sleep(1.0)


MAX_PROMPT_CHARS = 500


def start_dashboard_http_server(
    dashboard_dir: Path,
    http_port: int,
    report_json: Optional[Path],
    qnx_host: str = "127.0.0.1",
    qnx_udp_port: int = 15555,
    ws_port: int = 8765,
) -> http.server.ThreadingHTTPServer:
    udp_streamer = UdpCommandStreamer(qnx_host, qnx_udp_port)
    if report_json and not report_json.exists():
        print(f"[foxglove_bridge] WARNING: --report-json {report_json} does not exist; the dashboard will show no report")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(dashboard_dir), **kwargs)

        def _send_json(self, status: int, obj: dict) -> None:
            out = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/report.json":
                if report_json and report_json.exists():
                    data = report_json.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self._send_json(404, {"ok": False, "error": "no report: start the bridge with --report-json"})
                return
            if path == "/config.json":
                # Lets the dashboard reach the WebSocket on whatever port the bridge was started with.
                self._send_json(200, {"ws_port": ws_port})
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
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return

            path = urllib.parse.urlsplit(self.path).path
            if path == "/api/prompt":
                if "application/json" not in self.headers.get("Content-Type", "").lower():
                    self._send_json(415, {"ok": False, "error": "Content-Type must be application/json"})
                    return
                try:
                    req_obj = json.loads(raw.decode("utf-8"))
                    if not isinstance(req_obj, dict):
                        raise ValueError("body must be a JSON object")
                    prompt_text = str(req_obj.get("prompt", "")).strip()
                except (ValueError, UnicodeDecodeError) as exc:
                    self._send_json(400, {"ok": False, "error": f"bad JSON body: {exc}"})
                    return
                # An empty prompt must not start the vehicle with the parser's default cruise speed.
                if not prompt_text:
                    self._send_json(400, {"ok": False, "error": "prompt is empty"})
                    return
                if len(prompt_text) > MAX_PROMPT_CHARS:
                    self._send_json(400, {"ok": False, "error": f"prompt longer than {MAX_PROMPT_CHARS} characters"})
                    return
                try:
                    cmd = interpret_prompt(prompt_text, use_llm=True)
                    udp_streamer.set_command(cmd)
                except Exception as exc:  # a bug on our side, not a bad request
                    self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                    return
                self._send_json(200, {"ok": True, "command": cmd})
                return
            if path == "/api/kill-ai":
                udp_streamer.kill_stream()
                self._send_json(200, {"ok": True, "status": "stopped_udp_stream"})
                return
            self._send_json(404, {"ok": False, "error": "not found"})

        def log_message(self, format, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", http_port), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"[foxglove_bridge] Mission Control dashboard at http://127.0.0.1:{httpd.server_address[1]}")
    return httpd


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
            dash_dir, args.http_port, report_path, args.qnx_host, args.qnx_udp_port, args.ws_port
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
    if args.replay and not Path(args.replay).is_file():
        print(f"[foxglove_bridge] --replay file not found: {args.replay}")
        return 1
    try:
        asyncio.run(run_bridge(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
