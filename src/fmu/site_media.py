# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""[3.4] First-class SSE streaming endpoints + safe binary/media/article downloads.

- Bounded `text/event-stream` (SSE) parsing and T1 streaming replay without hanging.
- Pre-redirect binary file download (`response.format: "file"`) strictly confined
  inside a caller-supplied output directory (never agent-chosen arbitrary paths).
- Concurrent media batch downloader + clean HTML-to-GFM-Markdown article saver.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
from typing import Any, Iterable
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

DEFAULT_SSE_MAX_EVENTS = 200
DEFAULT_SSE_MAX_BYTES = 262_144
DEFAULT_SSE_TIMEOUT_S = 15.0
DEFAULT_FILE_MAX_BYTES = 50 * 1024 * 1024


def parse_sse_lines(
    lines: Iterable[str],
    *,
    max_events: int = DEFAULT_SSE_MAX_EVENTS,
    max_bytes: int = DEFAULT_SSE_MAX_BYTES,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Parse SSE text lines into bounded structured events with truncation reason."""
    events: list[dict[str, Any]] = []
    cur_event: str | None = None
    cur_id: str | None = None
    cur_data: list[str] = []
    total_bytes = 0
    truncated = False
    truncation_reason = ""

    def _flush() -> bool:
        nonlocal cur_event, cur_id, cur_data, truncated, truncation_reason
        if not cur_data and cur_event is None and cur_id is None:
            return True
        if len(events) >= max_events:
            truncated = True
            truncation_reason = "max_events"
            return False
        raw_data = "\n".join(cur_data)
        entry: dict[str, Any] = {"event": cur_event or "message", "data": raw_data}
        if cur_id is not None:
            entry["id"] = cur_id
        stripped = raw_data.strip()
        if stripped and stripped != "[DONE]" and stripped[0] in "{[":
            try:
                entry["json"] = json.loads(stripped)
            except ValueError:
                pass
        events.append(entry)
        cur_event = None
        cur_id = None
        cur_data = []
        return True

    for raw_line in lines:
        if deadline is not None and time.monotonic() >= deadline:
            truncated = True
            truncation_reason = "timeout"
            break
        line_bytes = len(raw_line.encode("utf-8", errors="replace"))
        if total_bytes + line_bytes > max_bytes:
            truncated = True
            truncation_reason = "max_bytes"
            break
        total_bytes += line_bytes
        line = raw_line.rstrip("\r\n")
        if not line:
            if not _flush():
                break
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "event":
            cur_event = value
        elif field == "id":
            cur_id = value
        elif field == "data":
            cur_data.append(value)

    if not truncated:
        _flush()
    return {
        "events": events,
        "count": len(events),
        "bytes": total_bytes,
        "truncated": truncated,
        "truncation_reason": truncation_reason,
    }


def execute_sse_tier1(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: Any = None,
    max_events: int = DEFAULT_SSE_MAX_EVENTS,
    max_bytes: int = DEFAULT_SSE_MAX_BYTES,
    timeout_s: float = DEFAULT_SSE_TIMEOUT_S,
) -> dict[str, Any]:
    """Stream an HTTP SSE endpoint at T1 with strict event, byte, and time caps."""
    t0 = time.perf_counter()
    req_headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
    if headers:
        req_headers.update({str(k): str(v) for k, v in headers.items()})
    payload_bytes: bytes | None = None
    if body is not None and method.upper() not in ("GET", "HEAD"):
        if isinstance(body, (bytes, bytearray)):
            payload_bytes = bytes(body)
        elif isinstance(body, str):
            payload_bytes = body.encode("utf-8")
        else:
            payload_bytes = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")

    req = Request(url, data=payload_bytes, headers=req_headers, method=method.upper())
    deadline = time.monotonic() + max(0.5, float(timeout_s))
    with urlopen(req, timeout=max(1.0, float(timeout_s))) as resp:
        status = int(getattr(resp, "status", 200) or 200)
        ct = str(resp.headers.get("Content-Type") or "")
        resp_headers = {k.lower(): v for k, v in resp.headers.items() if k.lower() != "set-cookie"}

        def _iter_lines() -> Iterable[str]:
            while time.monotonic() < deadline:
                chunk = resp.readline(16384)
                if not chunk:
                    break
                yield chunk.decode("utf-8", errors="replace")

        parsed = parse_sse_lines(
            _iter_lines(),
            max_events=max_events,
            max_bytes=max_bytes,
            deadline=deadline,
        )
    return {
        "ok": 200 <= status < 300,
        "status": status,
        "url": url,
        "content_type": ct,
        "headers": resp_headers,
        "format": "sse",
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "client": "http_sse",
        **parsed,
    }


def _safe_filename(name: str, fallback: str = "download.bin") -> str:
    base = Path(name).name.strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._")
    return cleaned[:160] if cleaned else fallback


def _filename_from_response(url: str, content_disposition: str = "", content_type: str = "") -> str:
    if content_disposition:
        m = re.search(r'filename="?([^";\r\n]+)"?', content_disposition, re.I)
        if m:
            return _safe_filename(m.group(1))
    path_name = Path(urlparse(url).path).name
    if path_name and "." in path_name:
        return _safe_filename(path_name)
    ext_map = {
        "application/pdf": ".pdf",
        "text/csv": ".csv",
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "video/mp4": ".mp4",
        "application/json": ".json",
        "text/markdown": ".md",
    }
    ct = content_type.split(";")[0].strip().lower()
    ext = ext_map.get(ct, ".bin")
    stem = _safe_filename(path_name or "download", "download")
    return f"{stem}{ext}" if not stem.endswith(ext) else stem


def safe_output_path(out_dir: Path | str, filename: str) -> Path:
    """Resolve `filename` strictly inside caller-controlled `out_dir`."""
    root = Path(out_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    safe_name = _safe_filename(filename)
    dest = (root / safe_name).resolve()
    if not dest.is_relative_to(root):
        raise ValueError(f"Output path escapes output directory: {filename!r}")
    return dest


def download_file_tier1(
    url: str,
    out_dir: Path | str,
    *,
    filename: str | None = None,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: Any = None,
    max_bytes: int = DEFAULT_FILE_MAX_BYTES,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Download a binary file from its pre-redirect URL into `out_dir` safely."""
    t0 = time.perf_counter()
    req_headers = {str(k): str(v) for k, v in (headers or {}).items()}
    payload_bytes: bytes | None = None
    if body is not None and method.upper() not in ("GET", "HEAD"):
        payload_bytes = body if isinstance(body, bytes) else (
            body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
        )
    req = Request(url, data=payload_bytes, headers=req_headers, method=method.upper())
    hasher = hashlib.sha256()
    total = 0
    with urlopen(req, timeout=max(1.0, float(timeout_s))) as resp:
        status = int(getattr(resp, "status", 200) or 200)
        final_url = str(resp.geturl() or url)
        ct = str(resp.headers.get("Content-Type") or "")
        cd = str(resp.headers.get("Content-Disposition") or "")
        chosen_name = _safe_filename(filename) if filename else _filename_from_response(final_url, cd, ct)
        dest = safe_output_path(out_dir, chosen_name)
        with dest.open("wb") as fh:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    fh.close()
                    dest.unlink(missing_ok=True)
                    raise ValueError(f"Download exceeded max_bytes ({max_bytes})")
                hasher.update(chunk)
                fh.write(chunk)
    return {
        "ok": 200 <= status < 300,
        "status": status,
        "source_url": url,
        "final_url": final_url,
        "path": str(dest),
        "filename": dest.name,
        "bytes": total,
        "sha256": hasher.hexdigest(),
        "content_type": ct,
        "format": "file",
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def download_media_batch(
    urls: list[str],
    out_dir: Path | str,
    *,
    headers: dict[str, str] | None = None,
    concurrency: int = 4,
    max_bytes_each: int = DEFAULT_FILE_MAX_BYTES,
) -> dict[str, Any]:
    """Download multiple media files concurrently into `out_dir`."""
    t0 = time.perf_counter()
    workers = max(1, min(8, int(concurrency)))

    def _one(idx_url: tuple[int, str]) -> dict[str, Any]:
        idx, u = idx_url
        try:
            res = download_file_tier1(u, out_dir, headers=headers, max_bytes=max_bytes_each)
            res["index"] = idx
            return res
        except (OSError, ValueError) as exc:
            return {"ok": False, "index": idx, "source_url": u, "error": str(exc)}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        items = list(pool.map(_one, enumerate(urls)))
    return {
        "ok": all(item.get("ok") for item in items),
        "count": len(items),
        "succeeded": sum(1 for item in items if item.get("ok")),
        "failed": sum(1 for item in items if not item.get("ok")),
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "items": items,
    }


class _HtmlToMarkdownParser(HTMLParser):
    """Minimal zero-dep HTML-to-GFM-Markdown converter for clean article content."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "footer", "aside", "iframe"})

    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._skip_depth = 0
        self._chunks: list[str] = []
        self._link_href: str | None = None
        self._link_text: list[str] = []
        self.images: list[str] = []
        self._in_pre = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._chunks.append(f"\n\n{'#' * int(t[1])} ")
        elif t in ("p", "div", "section", "article", "blockquote"):
            prefix = "\n\n> " if t == "blockquote" else "\n\n"
            self._chunks.append(prefix)
        elif t == "br":
            self._chunks.append("  \n")
        elif t == "li":
            self._chunks.append("\n- ")
        elif t == "pre":
            self._in_pre = True
            self._chunks.append("\n\n```\n")
        elif t == "code" and not self._in_pre:
            self._chunks.append("`")
        elif t in ("strong", "b"):
            self._chunks.append("**")
        elif t in ("em", "i"):
            self._chunks.append("*")
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("javascript:", "#")):
                self._link_href = urljoin(self.base_url, href) if self.base_url else href
                self._link_text = []
        elif t == "img":
            src = attr_map.get("src", "").strip()
            if src and not src.startswith("data:"):
                full = urljoin(self.base_url, src) if self.base_url else src
                alt = attr_map.get("alt", "").strip()
                self.images.append(full)
                self._chunks.append(f"![{alt}]({full})")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if t == "pre":
            self._in_pre = False
            self._chunks.append("\n```\n\n")
        elif t == "code" and not self._in_pre:
            self._chunks.append("`")
        elif t in ("strong", "b"):
            self._chunks.append("**")
        elif t in ("em", "i"):
            self._chunks.append("*")
        elif t == "a" and self._link_href is not None:
            label = "".join(self._link_text).strip() or self._link_href
            self._chunks.append(f"[{label}]({self._link_href})")
            self._link_href = None
            self._link_text = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        text = data if self._in_pre else re.sub(r"\s+", " ", data)
        if self._link_href is not None:
            self._link_text.append(text)
        else:
            self._chunks.append(text)

    def markdown(self) -> str:
        raw = html.unescape("".join(self._chunks))
        raw = re.sub(r"[ \t]+\n", "\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def html_to_markdown(html_text: str, *, base_url: str = "") -> tuple[str, list[str]]:
    """Convert HTML fragment to clean GFM Markdown plus extracted image URLs."""
    parser = _HtmlToMarkdownParser(base_url=base_url)
    parser.feed(html_text)
    parser.close()
    return parser.markdown(), list(dict.fromkeys(parser.images))


def save_article_markdown(
    html_text: str,
    out_dir: Path | str,
    *,
    filename: str = "article.md",
    base_url: str = "",
    download_images: bool = False,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Convert clean article HTML to GFM Markdown and optionally hydrate images locally."""
    md, images = html_to_markdown(html_text, base_url=base_url)
    hydrated: list[dict[str, Any]] = []
    if download_images and images:
        assets_dir = Path(out_dir).expanduser().resolve() / "assets"
        batch = download_media_batch(images, assets_dir, headers=headers)
        for item in batch["items"]:
            if item.get("ok"):
                rel = f"assets/{item['filename']}"
                md = md.replace(f"]({item['source_url']})", f"]({rel})")
                hydrated.append(item)
    dest = safe_output_path(out_dir, filename)
    dest.write_text(md + "\n", encoding="utf-8")
    return {
        "ok": True,
        "path": str(dest),
        "bytes": dest.stat().st_size,
        "images_found": len(images),
        "images_hydrated": len(hydrated),
        "markdown": md,
    }
