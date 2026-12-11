"""Pure-Python MCAP v0 binary specification reader & verifier (zero dependencies).

Implements the official MCAP specification (https://mcap.dev/spec):
  - 8-byte header & footer magic verification (\\x89MCAP0\\r\\n)
  - Header, Schema, Channel, Message, Chunk (none/lz4/zstd), Metadata,
    Attachment, Statistics, DataEnd, and Footer record decoding
  - IEEE CRC32 verification of each chunk, the data section (DataEnd) and the
    summary section (Footer); chunks that fail are counted and their records are
    not trusted
  - truncated or corrupt files are parsed up to the damage and the damage is
    reported, so a half-written crash snapshot can still be analyzed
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
    # Chunks whose writer left uncompressed_crc = 0 ("not computed"), so nothing was checked.
    chunks_unverified: int = 0
    # Chunks whose records were dropped because the CRC failed or decompression failed.
    chunks_skipped: int = 0
    # None when the file does not carry that CRC (writer disabled it or the record is missing).
    data_crc_ok: Optional[bool] = None
    summary_crc_ok: Optional[bool] = None
    # Byte offset of the first record that runs past the end of the file, if any.
    truncated_at: Optional[int] = None
    parse_errors: List[str] = dataclasses.field(default_factory=list)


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


class MissingCodecError(RuntimeError):
    """No LZ4/Zstd decoder is installed; an environment problem, not file corruption."""


class ChunkDecodeError(ValueError):
    """A chunk's compressed bytes could not be decoded (the file is damaged)."""


def _decompress_chunk(compression: str, raw: bytes, uncompressed_size: int) -> bytes:
    if compression in ("", "none"):
        return raw
    if compression == "lz4":
        try:
            import lz4.frame  # type: ignore
        except ImportError:
            return _decompress_with_cli("lz4", raw, "`pip install lz4` or the system `lz4` CLI")
        try:
            return lz4.frame.decompress(raw)
        except Exception as exc:  # lz4 raises RuntimeError for bad frames
            raise ChunkDecodeError(f"lz4: {exc}") from exc
    if compression == "zstd":
        try:
            import zstandard  # type: ignore
        except ImportError:
            return _decompress_with_cli("zstd", raw, "`pip install zstandard` or the system `zstd` CLI")
        try:
            return zstandard.ZstdDecompressor().decompress(raw, max_output_size=uncompressed_size)
        except zstandard.ZstdError as exc:
            raise ChunkDecodeError(f"zstd: {exc}") from exc
    raise ChunkDecodeError(f"unsupported chunk compression {compression!r}")


def _decompress_with_cli(tool: str, raw: bytes, install_hint: str) -> bytes:
    exe = shutil.which(tool)
    if not exe:
        raise MissingCodecError(f"{tool.upper()} chunk encountered: install {install_hint}")
    proc = subprocess.run([exe, "-d", "-c"], input=raw, capture_output=True)
    if proc.returncode != 0:
        raise ChunkDecodeError(f"{tool}: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout


def _parse_records(
    buf: bytes,
    start: int,
    end: int,
    schemas: Dict[int, McapSchema],
    channels: Dict[int, McapChannel],
    messages: List[McapMessage],
    metadata_list: List[McapMetadata],
    state: Dict[str, Any],
    top_level: bool = True,
) -> None:
    off = start
    while off + 9 <= end:
        rec_start = off
        opcode = buf[off]
        (rec_len,) = struct.unpack_from("<Q", buf, off + 1)
        off += 9
        if off + rec_len > end:
            if top_level:
                state["truncated_at"] = rec_start
            else:
                state["parse_errors"].append(f"record op {opcode:#04x} overruns its chunk")
            return
        body = buf[off : off + rec_len]
        off += rec_len
        try:
            _parse_one(opcode, body, rec_start, buf, schemas, channels, messages, metadata_list, state, top_level)
        except (struct.error, IndexError) as exc:
            where = f"offset {rec_start}" if top_level else "inside a chunk"
            state["parse_errors"].append(f"corrupt record op {opcode:#04x} at {where}: {exc}")
            return
    if off < end:
        # Fewer bytes left than a record header: the file (or chunk) was cut mid-record.
        if top_level:
            state["truncated_at"] = off
        else:
            state["parse_errors"].append(f"{end - off} stray bytes at the end of a chunk")


def _parse_one(
    opcode: int,
    body: bytes,
    rec_start: int,
    buf: bytes,
    schemas: Dict[int, McapSchema],
    channels: Dict[int, McapChannel],
    messages: List[McapMessage],
    metadata_list: List[McapMetadata],
    state: Dict[str, Any],
    top_level: bool,
) -> None:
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
        channels[cid] = McapChannel(id=cid, schema_id=sid, topic=topic, message_encoding=enc, metadata=meta)
    elif opcode == OP_MESSAGE:
        cid, seq, log_time, pub_time = struct.unpack_from("<HIQQ", body, 0)
        messages.append(
            McapMessage(channel_id=cid, sequence=seq, log_time=log_time, publish_time=pub_time, data=body[22:])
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
        try:
            uncomp = _decompress_chunk(comp_name, raw_chunk, uncomp_size)
        except ChunkDecodeError as exc:
            state["chunks_skipped"] += 1
            state["parse_errors"].append(f"chunk at offset {rec_start} could not be decoded ({exc})")
            return
        if uncomp_crc == 0:
            state["chunks_unverified"] += 1
        elif zlib.crc32(uncomp) & 0xFFFFFFFF == uncomp_crc:
            state["chunks_verified"] += 1
        else:
            # A chunk that fails its CRC is not trusted: its records are not added.
            state["crc_errors"] += 1
            state["chunks_skipped"] += 1
            return
        _parse_records(uncomp, 0, len(uncomp), schemas, channels, messages, metadata_list, state, top_level=False)
    elif opcode == OP_METADATA:
        name, p = _read_str(body, 0)
        meta, _ = _read_map(body, p)
        metadata_list.append(McapMetadata(name=name, metadata=meta))
    elif opcode == OP_STATISTICS:
        (msg_cnt, sch_cnt, ch_cnt, att_cnt, meta_cnt, chk_cnt, t_start, t_end) = struct.unpack_from(
            "<QHIIIIQQ", body, 0
        )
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
    elif opcode == OP_DATA_END and top_level:
        (data_crc,) = struct.unpack_from("<I", body, 0)
        if data_crc != 0:
            # Covers every byte from the leading magic up to the DataEnd record.
            state["data_crc_ok"] = (zlib.crc32(buf[:rec_start]) & 0xFFFFFFFF) == data_crc
    elif opcode == OP_FOOTER and top_level:
        state["has_footer_record"] = True
        summary_start, _summary_offset_start, summary_crc = struct.unpack_from("<QQI", body, 0)
        if summary_crc != 0:
            # Covers the summary section (if any) through the footer's summary_offset_start field.
            crc_from = summary_start if summary_start else rec_start
            crc_to = rec_start + 9 + 16
            state["summary_crc_ok"] = (zlib.crc32(buf[crc_from:crc_to]) & 0xFFFFFFFF) == summary_crc


def read_mcap_file(path: str | Path) -> ParsedMcap:
    p = Path(path)
    raw = p.read_bytes()
    if raw[:8] != MCAP_MAGIC:
        raise ValueError(f"{p}: not an MCAP file (missing the leading MCAP0 magic)")
    if len(raw) < 16:
        raise ValueError(f"{p}: file truncated ({len(raw)} bytes, only the magic is present)")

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
        "chunks_unverified": 0,
        "chunks_skipped": 0,
        "data_crc_ok": None,
        "summary_crc_ok": None,
        "truncated_at": None,
        "parse_errors": [],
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
        chunks_unverified=state["chunks_unverified"],
        chunks_skipped=state["chunks_skipped"],
        data_crc_ok=state["data_crc_ok"],
        summary_crc_ok=state["summary_crc_ok"],
        truncated_at=state["truncated_at"],
        parse_errors=state["parse_errors"],
    )
