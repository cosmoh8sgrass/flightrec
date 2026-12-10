"""Pure-Python MCAP v0 binary specification reader & verifier (zero dependencies).

Implements the official MCAP specification (https://mcap.dev/spec):
  - 8-byte header & footer magic verification (\\x89MCAP0\\r\\n)
  - Header, Schema, Channel, Message, Chunk (none/lz4/zstd), Metadata,
    Attachment, Statistics, DataEnd, and Footer record decoding
  - IEEE CRC32 verification on uncompressed chunk payloads
"""

from __future__ import annotations

import dataclasses
import shutil
import struct
import subprocess
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

MCAP_MAGIC = b"\x89MCAP0\r\n"

OP_HEADER = 0x01
OP_FOOTER = 0x02
OP_SCHEMA = 0x03
OP_CHANNEL = 0x04
OP_MESSAGE = 0x05
OP_CHUNK = 0x06
OP_MESSAGE_INDEX = 0x07
OP_CHUNK_INDEX = 0x08
OP_ATTACHMENT = 0x09
OP_ATTACHMENT_INDEX = 0x0A
OP_STATISTICS = 0x0B
OP_METADATA = 0x0C
OP_METADATA_INDEX = 0x0D
OP_SUMMARY_OFFSET = 0x0E
OP_DATA_END = 0x0F


@dataclasses.dataclass
class McapHeader:
    profile: str
    library: str


@dataclasses.dataclass
class McapSchema:
    id: int
    name: str
    encoding: str
    data: bytes


@dataclasses.dataclass
class McapChannel:
    id: int
    schema_id: int
    topic: str
    message_encoding: str
    metadata: Dict[str, str]


@dataclasses.dataclass
class McapMessage:
    channel_id: int
    sequence: int
    log_time: int
    publish_time: int
    data: bytes


@dataclasses.dataclass
class McapMetadata:
    name: str
    metadata: Dict[str, str]


@dataclasses.dataclass
class McapStatistics:
    message_count: int
    schema_count: int
    channel_count: int
    attachment_count: int
    metadata_count: int
    chunk_count: int
    message_start_time: int
    message_end_time: int


@dataclasses.dataclass
class ParsedMcap:
    path: str
    file_size: int
    header: Optional[McapHeader]
    has_valid_footer: bool
    chunks_verified: int
    crc_errors: int
    compression_codecs: List[str]
    compressed_chunk_bytes: int
    uncompressed_chunk_bytes: int
    schemas: Dict[int, McapSchema]
    channels: Dict[int, McapChannel]
    messages: List[McapMessage]
    metadata: List[McapMetadata]
    statistics: Optional[McapStatistics]


def _read_str(buf: bytes, off: int) -> Tuple[str, int]:
    (length,) = struct.unpack_from("<I", buf, off)
    off += 4
    s = buf[off : off + length].decode("utf-8", errors="replace")
    return s, off + length


def _read_bytes(buf: bytes, off: int) -> Tuple[bytes, int]:
    (length,) = struct.unpack_from("<I", buf, off)
    off += 4
    return buf[off : off + length], off + length


def _read_map(buf: bytes, off: int) -> Tuple[Dict[str, str], int]:
    (byte_len,) = struct.unpack_from("<I", buf, off)
    off += 4
    end = off + byte_len
    out: Dict[str, str] = {}
    while off < end:
        k, off = _read_str(buf, off)
        v, off = _read_str(buf, off)
        out[k] = v
    return out, end


def _decompress_chunk(compression: str, raw: bytes, uncompressed_size: int) -> bytes:
    if compression in ("", "none"):
        return raw
    if compression == "lz4":
        try:
            import lz4.frame  # type: ignore

            return lz4.frame.decompress(raw)
        except ImportError:
            lz4_bin = shutil.which("lz4")
            if lz4_bin:
                proc = subprocess.run([lz4_bin, "-d", "-c"], input=raw, capture_output=True, check=True)
                return proc.stdout
            raise RuntimeError("LZ4 chunk encountered: install `pip install lz4` or system `lz4` CLI")
    if compression == "zstd":
        try:
            import zstandard  # type: ignore

            return zstandard.ZstdDecompressor().decompress(raw, max_output_size=uncompressed_size)
        except ImportError:
            zstd_bin = shutil.which("zstd")
            if zstd_bin:
                proc = subprocess.run([zstd_bin, "-d", "-c"], input=raw, capture_output=True, check=True)
                return proc.stdout
            raise RuntimeError("Zstd chunk encountered: install `pip install zstandard` or system `zstd` CLI")
    raise ValueError(f"Unsupported MCAP chunk compression: {compression!r}")


def _parse_records(
    buf: bytes,
    start: int,
    end: int,
    schemas: Dict[int, McapSchema],
    channels: Dict[int, McapChannel],
    messages: List[McapMessage],
    metadata_list: List[McapMetadata],
    state: Dict[str, Any],
) -> None:
    off = start
    while off + 9 <= end:
        opcode = buf[off]
        (rec_len,) = struct.unpack_from("<Q", buf, off + 1)
        off += 9
        if off + rec_len > end:
            break
        body = buf[off : off + rec_len]
        off += rec_len

        if opcode == OP_HEADER:
            profile, p = _read_str(body, 0)
            library, _ = _read_str(body, p)
            state["header"] = McapHeader(profile=profile, library=library)
        elif opcode == OP_SCHEMA:
            (sid,) = struct.unpack_from("<H", body, 0)
            name, p = _read_str(body, 2)
            enc, p = _read_str(body, p)
            data, _ = _read_bytes(body, p)
            schemas[sid] = McapSchema(id=sid, name=name, encoding=enc, data=data)
        elif opcode == OP_CHANNEL:
            (cid, sid) = struct.unpack_from("<HH", body, 0)
            topic, p = _read_str(body, 4)
            enc, p = _read_str(body, p)
            meta, _ = _read_map(body, p)
            channels[cid] = McapChannel(
                id=cid, schema_id=sid, topic=topic, message_encoding=enc, metadata=meta
            )
        elif opcode == OP_MESSAGE:
            cid, seq, log_time, pub_time = struct.unpack_from("<HIQQ", body, 0)
            messages.append(
                McapMessage(
                    channel_id=cid,
                    sequence=seq,
                    log_time=log_time,
                    publish_time=pub_time,
                    data=body[22:],
                )
            )
        elif opcode == OP_CHUNK:
            _, _, uncomp_size, uncomp_crc = struct.unpack_from("<QQQI", body, 0)
            comp_name, p = _read_str(body, 28)
            (rec_bytes_len,) = struct.unpack_from("<Q", body, p)
            p += 8
            raw_chunk = body[p : p + rec_bytes_len]
            state["codecs"].add(comp_name or "none")
            state["comp_bytes"] += len(raw_chunk)
            state["uncomp_bytes"] += uncomp_size
            uncomp = _decompress_chunk(comp_name, raw_chunk, uncomp_size)
            if uncomp_crc != 0:
                calc_crc = zlib.crc32(uncomp) & 0xFFFFFFFF
                if calc_crc == uncomp_crc:
                    state["chunks_verified"] += 1
                else:
                    state["crc_errors"] += 1
            else:
                state["chunks_verified"] += 1
            _parse_records(uncomp, 0, len(uncomp), schemas, channels, messages, metadata_list, state)
        elif opcode == OP_METADATA:
            name, p = _read_str(body, 0)
            meta, _ = _read_map(body, p)
            metadata_list.append(McapMetadata(name=name, metadata=meta))
        elif opcode == OP_STATISTICS:
            (
                msg_cnt,
                sch_cnt,
                ch_cnt,
                att_cnt,
                meta_cnt,
                chk_cnt,
                t_start,
                t_end,
            ) = struct.unpack_from("<QHHIIIQQ", body, 0)
            state["statistics"] = McapStatistics(
                message_count=msg_cnt,
                schema_count=sch_cnt,
                channel_count=ch_cnt,
                attachment_count=att_cnt,
                metadata_count=meta_cnt,
                chunk_count=chk_cnt,
                message_start_time=t_start,
                message_end_time=t_end,
            )
        elif opcode == OP_FOOTER:
            state["has_footer_record"] = True


def read_mcap_file(path: str | Path) -> ParsedMcap:
    p = Path(path)
    raw = p.read_bytes()
    if len(raw) < 16 or raw[:8] != MCAP_MAGIC:
        raise ValueError(f"{p}: missing leading MCAP v0 magic header")

    has_trailing_magic = raw[-8:] == MCAP_MAGIC
    end = len(raw) - 8 if has_trailing_magic else len(raw)

    schemas: Dict[int, McapSchema] = {}
    channels: Dict[int, McapChannel] = {}
    messages: List[McapMessage] = []
    metadata_list: List[McapMetadata] = []
    state: Dict[str, Any] = {
        "header": None,
        "chunks_verified": 0,
        "crc_errors": 0,
        "codecs": set(),
        "comp_bytes": 0,
        "uncomp_bytes": 0,
        "statistics": None,
        "has_footer_record": False,
    }

    _parse_records(raw, 8, end, schemas, channels, messages, metadata_list, state)

    return ParsedMcap(
        path=str(p),
        file_size=len(raw),
        header=state["header"],
        has_valid_footer=bool(has_trailing_magic and state["has_footer_record"]),
        chunks_verified=state["chunks_verified"],
        crc_errors=state["crc_errors"],
        compression_codecs=sorted(state["codecs"]) or ["none"],
        compressed_chunk_bytes=state["comp_bytes"],
        uncompressed_chunk_bytes=state["uncomp_bytes"],
        schemas=schemas,
        channels=channels,
        messages=messages,
        metadata=metadata_list,
        statistics=state["statistics"],
    )
