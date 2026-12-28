# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Schema-less lossless binary wire codec for Protobuf, gRPC-web, gRPC-web-text, and MessagePack."""
from __future__ import annotations

import base64
import struct
from typing import Any


class LosslessWireError(ValueError):
    """Raised when binary wire bytes cannot be decoded and re-encoded losslessly."""


_MAX_PROTO_DEPTH = 16
_MAX_MSGPACK_DEPTH = 32


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    end = len(buf)
    while pos < end:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 63:
            raise LosslessWireError("Varint overflow")
    raise LosslessWireError("Truncated varint")


def _write_varint(value: int) -> bytes:
    if value < 0 or value >= (1 << 64):
        raise LosslessWireError(f"Varint out of uint64 range: {value}")
    out = bytearray()
    while True:
        chunk = value & 0x7F
        value >>= 7
        if value:
            out.append(chunk | 0x80)
        else:
            out.append(chunk)
            return bytes(out)


def _is_clean_text(raw: bytes) -> bool:
    if not raw:
        return True
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    for ch in text:
        code = ord(ch)
        if code < 32 and ch not in ("\t", "\n", "\r"):
            return False
        if code == 127:
            return False
    return True


def read_protobuf(buf: bytes, *, _depth: int = 0) -> list[dict[str, Any]]:
    """Decode raw protobuf wire bytes into a schema-less tagged AST without a .proto file."""
    if _depth > _MAX_PROTO_DEPTH:
        raise LosslessWireError("Protobuf nesting depth exceeded")
    pos = 0
    end = len(buf)
    fields: list[dict[str, Any]] = []
    while pos < end:
        tag, pos = _read_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if field_num <= 0 or field_num > 536870911:
            raise LosslessWireError(f"Invalid protobuf field number: {field_num}")
        if wire_type == 0:
            val, pos = _read_varint(buf, pos)
            fields.append({"n": field_num, "int": val})
        elif wire_type == 1:
            if pos + 8 > end:
                raise LosslessWireError("Truncated 64-bit field")
            fields.append({"n": field_num, "x64": buf[pos:pos + 8].hex()})
            pos += 8
        elif wire_type == 2:
            length, pos = _read_varint(buf, pos)
            if pos + length > end:
                raise LosslessWireError("Truncated length-delimited field")
            chunk = buf[pos:pos + length]
            pos += length
            if _is_clean_text(chunk):
                fields.append({"n": field_num, "text": chunk.decode("utf-8")})
            else:
                nested: list[dict[str, Any]] | None = None
                if chunk and _depth < _MAX_PROTO_DEPTH:
                    try:
                        cand = read_protobuf(chunk, _depth=_depth + 1)
                        if cand and write_protobuf(cand) == chunk:
                            nested = cand
                    except LosslessWireError:
                        nested = None
                if nested is not None:
                    fields.append({"n": field_num, "msg": nested})
                else:
                    fields.append({"n": field_num, "b64": base64.b64encode(chunk).decode("ascii")})
        elif wire_type == 5:
            if pos + 4 > end:
                raise LosslessWireError("Truncated 32-bit field")
            fields.append({"n": field_num, "x32": buf[pos:pos + 4].hex()})
            pos += 4
        else:
            raise LosslessWireError(f"Unsupported protobuf wire type: {wire_type}")
    return fields


def write_protobuf(fields: list[dict[str, Any]]) -> bytes:
    """Re-encode a schema-less protobuf tagged AST back into exact wire bytes."""
    if not isinstance(fields, list):
        raise LosslessWireError("Protobuf AST must be a list of field objects")
    out = bytearray()
    for item in fields:
        if not isinstance(item, dict) or "n" not in item:
            raise LosslessWireError("Invalid protobuf field entry")
        field_num = int(item["n"])
        if field_num <= 0:
            raise LosslessWireError(f"Invalid field number: {field_num}")
        if "int" in item:
            out.extend(_write_varint((field_num << 3) | 0))
            out.extend(_write_varint(int(item["int"])))
        elif "x64" in item:
            raw = bytes.fromhex(str(item["x64"]))
            if len(raw) != 8:
                raise LosslessWireError("x64 field must be 8 bytes")
            out.extend(_write_varint((field_num << 3) | 1))
            out.extend(raw)
        elif "text" in item:
            raw = str(item["text"]).encode("utf-8")
            out.extend(_write_varint((field_num << 3) | 2))
            out.extend(_write_varint(len(raw)))
            out.extend(raw)
        elif "msg" in item:
            raw = write_protobuf(item["msg"])
            out.extend(_write_varint((field_num << 3) | 2))
            out.extend(_write_varint(len(raw)))
            out.extend(raw)
        elif "b64" in item:
            raw = base64.b64decode(str(item["b64"]), validate=True)
            out.extend(_write_varint((field_num << 3) | 2))
            out.extend(_write_varint(len(raw)))
            out.extend(raw)
        elif "x32" in item:
            raw = bytes.fromhex(str(item["x32"]))
            if len(raw) != 4:
                raise LosslessWireError("x32 field must be 4 bytes")
            out.extend(_write_varint((field_num << 3) | 5))
            out.extend(raw)
        else:
            raise LosslessWireError(f"Unknown protobuf field encoding: {sorted(item)}")
    return bytes(out)


def read_grpc_web(buf: bytes) -> dict[str, Any]:
    """Decode uncompressed gRPC-web frames (1-byte flag + 4-byte length + payload)."""
    pos = 0
    end = len(buf)
    if end < 5:
        raise LosslessWireError("Truncated gRPC-web frame")
    frames: list[dict[str, Any]] = []
    while pos < end:
        if pos + 5 > end:
            raise LosslessWireError("Truncated gRPC-web frame header")
        flags = buf[pos]
        length = struct.unpack_from(">I", buf, pos + 1)[0]
        pos += 5
        if pos + length > end:
            raise LosslessWireError("Truncated gRPC-web frame body")
        payload = buf[pos:pos + length]
        pos += length
        if flags & 0x01:
            raise LosslessWireError("Compressed gRPC-web frame left opaque")
        if flags & 0x80:
            frames.append({"flags": flags, "trailers": payload.decode("utf-8")})
        else:
            frames.append({"flags": flags, "msg": read_protobuf(payload)})
    return {"format": "grpc-web", "frames": frames}


def write_grpc_web(ast: dict[str, Any]) -> bytes:
    """Encode a gRPC-web AST back to exact framed wire bytes."""
    frames = ast.get("frames")
    if not isinstance(frames, list):
        raise LosslessWireError("gRPC-web AST requires 'frames' list")
    out = bytearray()
    for frame in frames:
        flags = int(frame["flags"])
        if "trailers" in frame:
            payload = str(frame["trailers"]).encode("utf-8")
        elif "msg" in frame:
            payload = write_protobuf(frame["msg"])
        else:
            raise LosslessWireError("gRPC-web frame requires 'msg' or 'trailers'")
        out.append(flags & 0xFF)
        out.extend(struct.pack(">I", len(payload)))
        out.extend(payload)
    return bytes(out)


def read_grpc_web_text(data: bytes | str) -> dict[str, Any]:
    text = data.decode("ascii") if isinstance(data, (bytes, bytearray)) else str(data)
    raw = base64.b64decode(text.strip(), validate=True)
    ast = read_grpc_web(raw)
    ast["format"] = "grpc-web-text"
    return ast


def write_grpc_web_text(ast: dict[str, Any]) -> bytes:
    raw = write_grpc_web(ast)
    return base64.b64encode(raw)


def _mp_read(buf: bytes, pos: int, depth: int) -> tuple[Any, int]:
    if depth > _MAX_MSGPACK_DEPTH:
        raise LosslessWireError("MessagePack nesting depth exceeded")
    if pos >= len(buf):
        raise LosslessWireError("Truncated MessagePack stream")
    b = buf[pos]
    pos += 1
    if b <= 0x7F:
        return b, pos
    if b >= 0xE0:
        return b - 0x100, pos
    if 0x80 <= b <= 0x8F:
        return _mp_read_map(buf, pos, b & 0x0F, depth + 1)
    if 0x90 <= b <= 0x9F:
        return _mp_read_array(buf, pos, b & 0x0F, depth + 1)
    if 0xA0 <= b <= 0xBF:
        n = b & 0x1F
        return _mp_read_str(buf, pos, n)
    if b == 0xC0:
        return None, pos
    if b == 0xC2:
        return False, pos
    if b == 0xC3:
        return True, pos
    if b == 0xC4:
        n, pos = _mp_unpack(buf, pos, ">B")
        return _mp_read_bin(buf, pos, n)
    if b == 0xC5:
        n, pos = _mp_unpack(buf, pos, ">H")
        return _mp_read_bin(buf, pos, n)
    if b == 0xC6:
        n, pos = _mp_unpack(buf, pos, ">I")
        return _mp_read_bin(buf, pos, n)
    if b == 0xCA:
        val, pos = _mp_unpack(buf, pos, ">f")
        return {"__mp_f32__": val}, pos
    if b == 0xCB:
        return _mp_unpack(buf, pos, ">d")
    if b == 0xCC:
        return _mp_unpack(buf, pos, ">B")
    if b == 0xCD:
        return _mp_unpack(buf, pos, ">H")
    if b == 0xCE:
        return _mp_unpack(buf, pos, ">I")
    if b == 0xCF:
        return _mp_unpack(buf, pos, ">Q")
    if b == 0xD0:
        return _mp_unpack(buf, pos, ">b")
    if b == 0xD1:
        return _mp_unpack(buf, pos, ">h")
    if b == 0xD2:
        return _mp_unpack(buf, pos, ">i")
    if b == 0xD3:
        return _mp_unpack(buf, pos, ">q")
    if b == 0xD9:
        n, pos = _mp_unpack(buf, pos, ">B")
        return _mp_read_str(buf, pos, n)
    if b == 0xDA:
        n, pos = _mp_unpack(buf, pos, ">H")
        return _mp_read_str(buf, pos, n)
    if b == 0xDB:
        n, pos = _mp_unpack(buf, pos, ">I")
        return _mp_read_str(buf, pos, n)
    if b == 0xDC:
        n, pos = _mp_unpack(buf, pos, ">H")
        return _mp_read_array(buf, pos, n, depth + 1)
    if b == 0xDD:
        n, pos = _mp_unpack(buf, pos, ">I")
        return _mp_read_array(buf, pos, n, depth + 1)
    if b == 0xDE:
        n, pos = _mp_unpack(buf, pos, ">H")
        return _mp_read_map(buf, pos, n, depth + 1)
    if b == 0xDF:
        n, pos = _mp_unpack(buf, pos, ">I")
        return _mp_read_map(buf, pos, n, depth + 1)
    if b in (0xD4, 0xD5, 0xD6, 0xD7, 0xD8):
        size = 1 << (b - 0xD4)
        ext_type, pos = _mp_unpack(buf, pos, ">b")
        raw, pos = _mp_slice(buf, pos, size)
        return {"__mp_ext__": ext_type, "b64": base64.b64encode(raw).decode("ascii")}, pos
    if b in (0xC7, 0xC8, 0xC9):
        fmt = {0xC7: ">B", 0xC8: ">H", 0xC9: ">I"}[b]
        size, pos = _mp_unpack(buf, pos, fmt)
        ext_type, pos = _mp_unpack(buf, pos, ">b")
        raw, pos = _mp_slice(buf, pos, size)
        return {"__mp_ext__": ext_type, "b64": base64.b64encode(raw).decode("ascii")}, pos
    raise LosslessWireError(f"Unsupported MessagePack tag: 0x{b:02x}")


def _mp_unpack(buf: bytes, pos: int, fmt: str) -> tuple[Any, int]:
    size = struct.calcsize(fmt)
    if pos + size > len(buf):
        raise LosslessWireError("Truncated MessagePack scalar")
    return struct.unpack_from(fmt, buf, pos)[0], pos + size


def _mp_slice(buf: bytes, pos: int, n: int) -> tuple[bytes, int]:
    if pos + n > len(buf):
        raise LosslessWireError("Truncated MessagePack bytes")
    return buf[pos:pos + n], pos + n


def _mp_read_str(buf: bytes, pos: int, n: int) -> tuple[str, int]:
    raw, pos = _mp_slice(buf, pos, n)
    try:
        return raw.decode("utf-8"), pos
    except UnicodeDecodeError as exc:
        raise LosslessWireError("Invalid UTF-8 in MessagePack string") from exc


def _mp_read_bin(buf: bytes, pos: int, n: int) -> tuple[dict[str, str], int]:
    raw, pos = _mp_slice(buf, pos, n)
    return {"__mp_bin__": base64.b64encode(raw).decode("ascii")}, pos


def _mp_read_array(buf: bytes, pos: int, n: int, depth: int) -> tuple[list[Any], int]:
    items = []
    for _ in range(n):
        item, pos = _mp_read(buf, pos, depth)
        items.append(item)
    return items, pos


def _mp_read_map(buf: bytes, pos: int, n: int, depth: int) -> tuple[dict[str, Any], int]:
    out: dict[str, Any] = {}
    for _ in range(n):
        key, pos = _mp_read(buf, pos, depth)
        if not isinstance(key, str):
            raise LosslessWireError("Non-string MessagePack map key left opaque")
        if key in out:
            raise LosslessWireError("Duplicate MessagePack map key left opaque")
        val, pos = _mp_read(buf, pos, depth)
        out[key] = val
    return out, pos


def read_msgpack(buf: bytes) -> Any:
    val, pos = _mp_read(buf, 0, 0)
    if pos != len(buf):
        raise LosslessWireError("Trailing bytes after MessagePack value")
    return val


def write_msgpack(val: Any) -> bytes:
    out = bytearray()
    _mp_write(val, out)
    return bytes(out)


def _mp_write(val: Any, out: bytearray) -> None:
    if val is None:
        out.append(0xC0)
    elif isinstance(val, bool):
        out.append(0xC3 if val else 0xC2)
    elif isinstance(val, int):
        if 0 <= val <= 0x7F:
            out.append(val)
        elif -32 <= val < 0:
            out.append(val & 0xFF)
        elif 0 <= val <= 0xFF:
            out.extend(struct.pack(">BB", 0xCC, val))
        elif 0 <= val <= 0xFFFF:
            out.extend(struct.pack(">BH", 0xCD, val))
        elif 0 <= val <= 0xFFFFFFFF:
            out.extend(struct.pack(">BI", 0xCE, val))
        elif 0 <= val <= 0xFFFFFFFFFFFFFFFF:
            out.extend(struct.pack(">BQ", 0xCF, val))
        elif -128 <= val < 0:
            out.extend(struct.pack(">Bb", 0xD0, val))
        elif -32768 <= val < 0:
            out.extend(struct.pack(">Bh", 0xD1, val))
        elif -2147483648 <= val < 0:
            out.extend(struct.pack(">Bi", 0xD2, val))
        elif -9223372036854775808 <= val < 0:
            out.extend(struct.pack(">Bq", 0xD3, val))
        else:
            raise LosslessWireError("Integer out of MessagePack range")
    elif isinstance(val, float):
        out.extend(struct.pack(">Bd", 0xCB, val))
    elif isinstance(val, str):
        raw = val.encode("utf-8")
        n = len(raw)
        if n <= 31:
            out.append(0xA0 | n)
        elif n <= 0xFF:
            out.extend(struct.pack(">BB", 0xD9, n))
        elif n <= 0xFFFF:
            out.extend(struct.pack(">BH", 0xDA, n))
        else:
            out.extend(struct.pack(">BI", 0xDB, n))
        out.extend(raw)
    elif isinstance(val, list):
        n = len(val)
        if n <= 15:
            out.append(0x90 | n)
        elif n <= 0xFFFF:
            out.extend(struct.pack(">BH", 0xDC, n))
        else:
            out.extend(struct.pack(">BI", 0xDD, n))
        for item in val:
            _mp_write(item, out)
    elif isinstance(val, dict):
        if len(val) == 1 and "__mp_bin__" in val:
            raw = base64.b64decode(str(val["__mp_bin__"]), validate=True)
            n = len(raw)
            if n <= 0xFF:
                out.extend(struct.pack(">BB", 0xC4, n))
            elif n <= 0xFFFF:
                out.extend(struct.pack(">BH", 0xC5, n))
            else:
                out.extend(struct.pack(">BI", 0xC6, n))
            out.extend(raw)
            return
        if len(val) == 1 and "__mp_f32__" in val:
            out.extend(struct.pack(">Bf", 0xCA, float(val["__mp_f32__"])))
            return
        if len(val) == 2 and "__mp_ext__" in val and "b64" in val:
            raw = base64.b64decode(str(val["b64"]), validate=True)
            ext_type = int(val["__mp_ext__"])
            n = len(raw)
            fixed = {1: 0xD4, 2: 0xD5, 4: 0xD6, 8: 0xD7, 16: 0xD8}
            if n in fixed:
                out.extend(struct.pack(">Bb", fixed[n], ext_type))
            elif n <= 0xFF:
                out.extend(struct.pack(">BBb", 0xC7, n, ext_type))
            elif n <= 0xFFFF:
                out.extend(struct.pack(">BHb", 0xC8, n, ext_type))
            else:
                out.extend(struct.pack(">BIb", 0xC9, n, ext_type))
            out.extend(raw)
            return
        n = len(val)
        if n <= 15:
            out.append(0x80 | n)
        elif n <= 0xFFFF:
            out.extend(struct.pack(">BH", 0xDE, n))
        else:
            out.extend(struct.pack(">BI", 0xDF, n))
        for k, v in val.items():
            _mp_write(str(k), out)
            _mp_write(v, out)
    else:
        raise LosslessWireError(f"Unsupported MessagePack type: {type(val).__name__}")


def detect_wire_format(content_type: str) -> str | None:
    ct = str(content_type or "").split(";", 1)[0].strip().lower()
    if ct in ("application/grpc-web-text", "application/grpc-web-text+proto"):
        return "grpc-web-text"
    if ct in ("application/grpc-web", "application/grpc-web+proto"):
        return "grpc-web"
    if ct in ("application/x-protobuf", "application/protobuf", "application/vnd.google.protobuf"):
        return "protobuf"
    if ct in ("application/msgpack", "application/x-msgpack", "application/vnd.msgpack"):
        return "msgpack"
    return None


def decode_wire(fmt: str, data: bytes | str) -> Any:
    """Decode binary wire bytes with strict byte-for-byte lossless round-trip verification."""
    raw = data.encode("ascii") if isinstance(data, str) else bytes(data)
    if fmt == "protobuf":
        ast = read_protobuf(raw)
        if write_protobuf(ast) != raw:
            raise LosslessWireError("Protobuf round-trip mismatch; leaving opaque")
        return ast
    if fmt == "grpc-web":
        ast = read_grpc_web(raw)
        if write_grpc_web(ast) != raw:
            raise LosslessWireError("gRPC-web round-trip mismatch; leaving opaque")
        return ast
    if fmt == "grpc-web-text":
        ast = read_grpc_web_text(raw)
        if write_grpc_web_text(ast) != raw.strip():
            raise LosslessWireError("gRPC-web-text round-trip mismatch; leaving opaque")
        return ast
    if fmt == "msgpack":
        ast = read_msgpack(raw)
        if write_msgpack(ast) != raw:
            raise LosslessWireError("MessagePack round-trip mismatch; leaving opaque")
        return ast
    raise LosslessWireError(f"Unsupported wire format: {fmt}")


def encode_wire(fmt: str, ast: Any) -> bytes:
    if fmt == "protobuf":
        return write_protobuf(ast)
    if fmt == "grpc-web":
        return write_grpc_web(ast)
    if fmt == "grpc-web-text":
        return write_grpc_web_text(ast)
    if fmt == "msgpack":
        return write_msgpack(ast)
    raise LosslessWireError(f"Unsupported wire format: {fmt}")


def try_decode_wire(fmt: str, data: bytes | str) -> Any | None:
    """Boundary helper: returns lossless AST or None if payload must remain opaque."""
    try:
        return decode_wire(fmt, data)
    except (LosslessWireError, ValueError, UnicodeError):
        return None
