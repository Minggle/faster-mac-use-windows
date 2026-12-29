# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""[4.7] Time/size-bounded Myers line diff & zero-dep RGBA pixel screenshot diff.

- `myers_diff_bounded`: exact shortest-edit-script Myers diff with 50ms / 20k-line /
  512KB bounds; falls back cleanly to `{mode: "full"}` instead of degraded hunks.
- `diff_screenshots`: byte-identical fast path (0 decode overhead), else RGBA pixel
  comparison highlighting changed pixels in red over dimmed grayscale. Uses Pillow
  when available and falls back to a pure-stdlib PNG codec for 8-bit RGB/RGBA PNGs.
"""
from __future__ import annotations

from pathlib import Path
import struct
import time
from typing import Any
import zlib

DEFAULT_MYERS_MAX_MS = 50.0
DEFAULT_MYERS_MAX_LINES = 20_000
DEFAULT_MYERS_MAX_BYTES = 524_288


def myers_diff_bounded(
    old_lines: list[str],
    new_lines: list[str],
    *,
    max_ms: float = DEFAULT_MYERS_MAX_MS,
    max_lines: int = DEFAULT_MYERS_MAX_LINES,
    max_bytes: int = DEFAULT_MYERS_MAX_BYTES,
) -> dict[str, Any]:
    """Compute exact Myers line hunks within strict time/line/byte budgets."""
    t0 = time.perf_counter()
    if old_lines == new_lines:
        return {"mode": "unchanged", "hunks": [], "added": 0, "removed": 0, "ms": round((time.perf_counter() - t0) * 1000.0, 3)}

    total_lines = len(old_lines) + len(new_lines)
    total_bytes = sum(len(s.encode("utf-8")) for s in old_lines) + sum(len(s.encode("utf-8")) for s in new_lines)
    if total_lines > max_lines or total_bytes > max_bytes:
        return {
            "mode": "full",
            "fallback_reason": "size_bound_exceeded",
            "lines": list(new_lines),
            "ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    n, m = len(old_lines), len(new_lines)
    max_d = n + m
    deadline = t0 + max(0.001, float(max_ms) / 1000.0)
    v: dict[int, int] = {1: 0}
    trace: list[dict[int, int]] = []

    found_d: int | None = None
    for d in range(max_d + 1):
        if d % 16 == 0 and time.perf_counter() > deadline:
            return {
                "mode": "full",
                "fallback_reason": "time_bound_exceeded",
                "lines": list(new_lines),
                "ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }
        trace.append(dict(v))
        for k in range(-d, d + 1, 2):
            if k == -d or (k != d and v.get(k - 1, -1) < v.get(k + 1, -1)):
                x = v.get(k + 1, 0)
            else:
                x = v.get(k - 1, 0) + 1
            y = x - k
            while x < n and y < m and old_lines[x] == new_lines[y]:
                x += 1
                y += 1
            v[k] = x
            if x >= n and y >= m:
                found_d = d
                break
        if found_d is not None:
            break

    if found_d is None:
        return {
            "mode": "full",
            "fallback_reason": "edit_script_incomplete",
            "lines": list(new_lines),
            "ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    # Backtrack shortest edit script
    ops: list[tuple[str, str]] = []
    x, y = n, m
    for d in range(found_d, 0, -1):
        prev_v = trace[d]
        k = x - y
        if k == -d or (k != d and prev_v.get(k - 1, -1) < prev_v.get(k + 1, -1)):
            prev_k = k + 1
        else:
            prev_k = k - 1
        prev_x = prev_v.get(prev_k, 0)
        prev_y = prev_x - prev_k
        while x > prev_x and y > prev_y:
            ops.append(("=", old_lines[x - 1]))
            x -= 1
            y -= 1
        if x == prev_x:
            ops.append(("+", new_lines[y - 1]))
            y -= 1
        else:
            ops.append(("-", old_lines[x - 1]))
            x -= 1
    while x > 0 and y > 0:
        ops.append(("=", old_lines[x - 1]))
        x -= 1
        y -= 1
    ops.reverse()

    # Group non-equal ops into compact hunks
    hunks: list[dict[str, Any]] = []
    cur_hunk: list[str] = []
    old_idx = 0
    new_idx = 0
    hunk_old_start = 0
    hunk_new_start = 0
    added = 0
    removed = 0
    for tag, line in ops:
        if tag == "=":
            if cur_hunk:
                hunks.append({"old_start": hunk_old_start, "new_start": hunk_new_start, "lines": cur_hunk})
                cur_hunk = []
            old_idx += 1
            new_idx += 1
        else:
            if not cur_hunk:
                hunk_old_start = old_idx
                hunk_new_start = new_idx
            cur_hunk.append(f"{tag} {line}")
            if tag == "+":
                added += 1
                new_idx += 1
            else:
                removed += 1
                old_idx += 1
    if cur_hunk:
        hunks.append({"old_start": hunk_old_start, "new_start": hunk_new_start, "lines": cur_hunk})

    return {
        "mode": "diff",
        "hunks": hunks,
        "added": added,
        "removed": removed,
        "ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }


# --- Pure-stdlib PNG RGBA decoder/encoder fallback (when Pillow is absent) ----------------------

_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)


def _decode_png_rgba_stdlib(raw: bytes) -> tuple[int, int, bytearray]:
    if not raw.startswith(_PNG_SIG):
        raise ValueError("Unsupported image format (install Pillow for non-PNG images)")
    pos = 8
    width = height = bit_depth = color_type = 0
    idat = bytearray()
    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos:pos + 8])
        data = raw[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type = struct.unpack(">IIBB", data[:10])
        elif ctype == b"IDAT":
            idat.extend(data)
        elif ctype == b"IEND":
            break
    if bit_depth != 8 or color_type not in (2, 6):
        raise ValueError(f"Stdlib PNG decoder supports 8-bit RGB/RGBA only (got depth={bit_depth}, color={color_type})")
    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    decompressed = zlib.decompress(bytes(idat))
    rgba = bytearray(width * height * 4)
    prev_row = bytearray(stride)
    idx = 0
    for y in range(height):
        ftype = decompressed[idx]
        idx += 1
        row = bytearray(decompressed[idx:idx + stride])
        idx += stride
        for x in range(stride):
            a = row[x - bpp] if x >= bpp else 0
            b = prev_row[x]
            c = prev_row[x - bpp] if x >= bpp else 0
            if ftype == 1:
                row[x] = (row[x] + a) & 0xFF
            elif ftype == 2:
                row[x] = (row[x] + b) & 0xFF
            elif ftype == 3:
                row[x] = (row[x] + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                row[x] = (row[x] + _paeth(a, b, c)) & 0xFF
        prev_row = row
        out_off = y * width * 4
        if bpp == 4:
            rgba[out_off:out_off + width * 4] = row
        else:
            for px in range(width):
                rgba[out_off + px * 4:out_off + px * 4 + 4] = bytes((row[px * 3], row[px * 3 + 1], row[px * 3 + 2], 255))
    return width, height, rgba


def _encode_png_rgba_stdlib(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw_rows = bytearray()
    stride = width * 4
    for y in range(height):
        raw_rows.append(0)
        raw_rows.extend(rgba[y * stride:(y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return _PNG_SIG + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw_rows), 6)) + _chunk(b"IEND", b"")


def _load_rgba(path: Path) -> tuple[int, int, bytearray]:
    try:
        from PIL import Image

        with Image.open(path) as img:
            conv = img.convert("RGBA")
            return conv.width, conv.height, bytearray(conv.tobytes())
    except ImportError:
        return _decode_png_rgba_stdlib(path.read_bytes())


def _save_rgba(path: Path, width: int, height: int, rgba: bytearray) -> None:
    try:
        from PIL import Image

        Image.frombytes("RGBA", (width, height), bytes(rgba)).save(path)
    except ImportError:
        path.write_bytes(_encode_png_rgba_stdlib(width, height, rgba))


def diff_screenshots(
    before_path: Path | str,
    after_path: Path | str,
    *,
    out_path: Path | str | None = None,
    threshold: int = 10,
) -> dict[str, Any]:
    """Compare two screenshots with byte-identical fast path + red-over-grayscale pixel diff."""
    t0 = time.perf_counter()
    p1 = Path(before_path).expanduser().resolve()
    p2 = Path(after_path).expanduser().resolve()
    if not p1.is_file():
        raise FileNotFoundError(f"Before screenshot not found: {p1}")
    if not p2.is_file():
        raise FileNotFoundError(f"After screenshot not found: {p2}")

    b1 = p1.read_bytes()
    b2 = p2.read_bytes()
    if b1 == b2:
        return {
            "ok": True,
            "identical": True,
            "fast_path": "byte_identical",
            "changed_pixels": 0,
            "diff_pct": 0.0,
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    w1, h1, px1 = _load_rgba(p1)
    w2, h2, px2 = _load_rgba(p2)
    width, height = max(w1, w2), max(h1, h2)
    total = width * height
    changed = 0
    min_x, min_y, max_x, max_y = width, height, -1, -1
    diff_buf = bytearray(width * height * 4) if out_path is not None else None
    thresh = max(0, int(threshold))

    for y in range(height):
        for x in range(width):
            in1 = x < w1 and y < h1
            in2 = x < w2 and y < h2
            if in1 and in2:
                o1 = (y * w1 + x) * 4
                o2 = (y * w2 + x) * 4
                r1, g1, bl1, a1 = px1[o1], px1[o1 + 1], px1[o1 + 2], px1[o1 + 3]
                r2, g2, bl2, a2 = px2[o2], px2[o2 + 1], px2[o2 + 2], px2[o2 + 3]
                delta = max(abs(r1 - r2), abs(g1 - g2), abs(bl1 - bl2), abs(a1 - a2))
                is_diff = delta > thresh
                lum = int(0.299 * r2 + 0.587 * g2 + 0.114 * bl2)
            else:
                is_diff = True
                lum = 60
            if is_diff:
                changed += 1
                if x < min_x:
                    min_x = x
                if y < min_y:
                    min_y = y
                if x > max_x:
                    max_x = x
                if y > max_y:
                    max_y = y
            if diff_buf is not None:
                do = (y * width + x) * 4
                if is_diff:
                    diff_buf[do:do + 4] = b"\xe6\x28\x28\xff"  # bright red highlight
                else:
                    dim = max(0, min(255, int(lum * 0.45)))
                    diff_buf[do:do + 4] = bytes((dim, dim, dim, 255))

    saved_diff = ""
    if out_path is not None and diff_buf is not None:
        dest = Path(out_path).expanduser().resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        _save_rgba(dest, width, height, diff_buf)
        saved_diff = str(dest)

    bbox = [min_x, min_y, max_x - min_x + 1, max_y - min_y + 1] if changed > 0 else None
    return {
        "ok": True,
        "identical": changed == 0,
        "fast_path": "",
        "width": width,
        "height": height,
        "size_mismatch": (w1, h1) != (w2, h2),
        "changed_pixels": changed,
        "total_pixels": total,
        "diff_pct": round((changed / max(total, 1)) * 100.0, 4),
        "bbox": bbox,
        "diff_path": saved_diff,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
