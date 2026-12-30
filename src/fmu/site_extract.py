# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""[4.1] & [4.8] Goal-aware field projection, XSSI/embedded JSON extraction,
network shape indexing & filtering, and Readability-style clean article extraction.
"""
from __future__ import annotations

import html
from html.parser import HTMLParser
import json
import re
from typing import Any
from urllib.parse import urlparse

from fmu.site_media import html_to_markdown

# Standard anti-JSON-hijacking XSSI prefixes
_XSSI_PREFIXES = (
    ")]}',\n",
    ")]}',\r\n",
    ")]}'",
    "for (;;);",
    "for(;;);",
    "while(1);",
    "while (1);",
    "while (true);",
    "while(true);",
    "{}&&",
    "throw 1; < don't be evil' >",
)

# Business/semantic fields prioritized during automatic projection (NEVER stripped to counters only)
_PRIORITY_FIELDS = (
    "title", "name", "full_name", "headline", "subject", "summary", "description",
    "url", "html_url", "href", "link", "permalink", "slug",
    "author", "user", "username", "owner", "login", "by", "creator",
    "price", "amount", "currency", "rating", "score", "points", "stars", "stargazers_count",
    "comments", "num_comments", "replies", "views", "downloads",
    "created_at", "published", "published_at", "updated_at", "date", "timestamp",
    "status", "state", "category", "tags", "tag_name", "version", "language",
    "body", "text", "content", "excerpt", "snippet", "message",
    "id", "objectID", "key", "sku",
)

_PRIORITY_RANK = {name: idx for idx, name in enumerate(_PRIORITY_FIELDS)}
_NOISE_KEY_RE = re.compile(r"(?:^_|avatar|gravatar|thumbnail|icon|cursor|etag|trace_?id|request_?id|debug|__typename)", re.I)
_WORD_RE = re.compile(r"[a-z0-9]+")


def strip_xssi(text: str) -> str:
    """Strip common anti-JSON-hijacking XSSI prefixes before JSON parsing."""
    s = text.lstrip("\ufeff \t\r\n")
    for prefix in _XSSI_PREFIXES:
        if s.startswith(prefix):
            return s[len(prefix):].lstrip(" \t\r\n")
    return s


def parse_json_text(text: str) -> Any | None:
    """Strip XSSI prefixes and parse JSON; return None if not valid JSON."""
    cleaned = strip_xssi(text)
    if not cleaned or cleaned[0] not in "{[":
        return None
    try:
        return json.loads(cleaned)
    except ValueError:
        return None


_NEXT_DATA_RE = re.compile(
    r'<script[^>]*\bid=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
    re.I | re.DOTALL,
)
_JSON_LD_RE = re.compile(
    r'<script[^>]*\btype=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.I | re.DOTALL,
)
_INLINE_STATE_RE = re.compile(
    r'window\.__(?:NUXT|INITIAL_STATE|APOLLO_STATE)__\s*=\s*(\{.*?\});?\s*</script>',
    re.I | re.DOTALL,
)


def extract_embedded_json(html_text: str) -> list[dict[str, Any]]:
    """Extract structured JSON payloads from `__NEXT_DATA__`, JSON-LD, or inline SPA state."""
    results: list[dict[str, Any]] = []
    for match in _NEXT_DATA_RE.finditer(html_text):
        parsed = parse_json_text(match.group(1))
        if parsed is not None:
            results.append({"source": "__NEXT_DATA__", "data": parsed})
    for match in _JSON_LD_RE.finditer(html_text):
        parsed = parse_json_text(match.group(1))
        if parsed is not None:
            results.append({"source": "json-ld", "data": parsed})
    for match in _INLINE_STATE_RE.finditer(html_text):
        parsed = parse_json_text(match.group(1))
        if parsed is not None:
            results.append({"source": "inline_state", "data": parsed})
    return results


def _format_sample(value: Any, max_len: int = 64) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        compact = re.sub(r"\s+", " ", value).strip()
        return compact if len(compact) <= max_len else compact[: max_len - 1] + "…"
    if isinstance(value, list):
        return f"[{len(value)} items]"
    if isinstance(value, dict):
        return f"{{{len(value)} keys}}"
    return str(value)[:max_len]


def _flatten_record_paths(obj: dict[str, Any], prefix: str = "", depth: int = 0) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    if depth > 2:
        return out
    for k, v in obj.items():
        if not isinstance(k, str) or not k or len(k) > 64:
            continue
        path = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict) and depth < 2 and 0 < len(v) <= 12:
            # Keep shallow nested objects like `author.name`, `owner.login`, `price.amount`
            out.extend(_flatten_record_paths(v, path, depth + 1))
        elif isinstance(v, (str, int, float, bool)):
            out.append((path, v))
        elif isinstance(v, list) and v and all(isinstance(x, (str, int, float)) for x in v[:5]):
            out.append((path, v))
    return out


_SCHEMA_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")


def _find_primary_collection(payload: Any) -> tuple[str, list[dict[str, Any]] | None]:
    """Locate the primary list-of-records or keyed-map-of-records inside a payload."""
    if isinstance(payload, list):
        dicts = [x for x in payload if isinstance(x, dict)]
        return ("", dicts) if dicts else ("", None)
    if not isinstance(payload, dict):
        return "", None

    # If the root object itself already carries >=2 rich top-level semantic scalar fields
    # (e.g., an article summary or repo detail object), do not let a small nested keyed dict
    # like `content_urls: {desktop, mobile}` hijack the whole object as a collection.
    root_semantic_scalars = sum(
        1 for k, v in payload.items()
        if isinstance(k, str) and k.lower() in _PRIORITY_RANK and isinstance(v, (str, int, float)) and not isinstance(v, bool)
    )

    best_path = ""
    best_items: list[dict[str, Any]] | None = None
    best_score = -1

    def _visit(node: Any, path: str, depth: int) -> None:
        nonlocal best_path, best_items, best_score
        if depth > 4:
            return
        if isinstance(node, list) and node:
            dicts = [x for x in node if isinstance(x, dict)]
            if dicts:
                score = len(dicts) * 10 + len(dicts[0])
                if score > best_score:
                    best_score = score
                    best_path = path
                    best_items = dicts
        elif isinstance(node, dict):
            # Support `byId{}` / keyed dict maps of homogeneous record dicts
            vals = list(node.values())
            min_map_size = 4 if root_semantic_scalars >= 2 else 2
            if len(vals) >= min_map_size and all(isinstance(v, dict) for v in vals[:8]):
                shared = set(vals[0].keys()) & set(vals[1].keys())
                if len(shared) >= 2:
                    score = len(vals) * 8 + len(shared)
                    if score > best_score:
                        best_score = score
                        best_path = f"{path}{{}}" if path else "{}"
                        best_items = [v for v in vals if isinstance(v, dict)]
            for k, v in node.items():
                if isinstance(k, str) and _SCHEMA_KEY_RE.fullmatch(k):
                    sub = f"{path}.{k}" if path else k
                    _visit(v, sub, depth + 1)

    _visit(payload, "", 0)
    return best_path, best_items


def infer_fields(
    payload: Any,
    *,
    goal: str = "",
    query: str = "",
    max_fields: int = 8,
) -> dict[str, Any]:
    """Infer goal-aware semantic business fields + omitted `other_fields` catalog + value samples."""
    items_path, records = _find_primary_collection(payload)
    if records:
        sample_records = records[:10]
    elif isinstance(payload, dict):
        sample_records = [payload]
    else:
        return {"items_path": "", "selected_fields": [], "other_fields": [], "samples": {}}

    goal_toks = set(_WORD_RE.findall(f"{goal} {query}".lower()))
    query_lower = query.strip().lower()
    field_values: dict[str, list[Any]] = {}
    for rec in sample_records:
        for path, val in _flatten_record_paths(rec):
            field_values.setdefault(path, []).append(val)

    scored: list[tuple[int, int, str]] = []
    for path, vals in field_values.items():
        leaf = path.rsplit(".", 1)[-1].lower()
        if _NOISE_KEY_RE.search(path):
            continue
        non_empty = [v for v in vals if v not in (None, "", [], {})]
        if not non_empty:
            continue
        score = 0
        # 1. Goal/query keyword match
        path_toks = set(_WORD_RE.findall(path.lower()))
        if goal_toks & path_toks:
            score += 60
        # 2. Search-echo: value contains caller's query text
        if query_lower and any(isinstance(v, str) and query_lower in v.lower() for v in non_empty[:5]):
            score += 45
        # 3. Business/semantic priority
        if leaf in _PRIORITY_RANK:
            score += 50 - min(40, _PRIORITY_RANK[leaf])
        # 4. Favor readable strings & non-trivial scalars over bare IDs/booleans
        first = non_empty[0]
        if isinstance(first, str) and 2 <= len(first) <= 400:
            score += 18
        elif isinstance(first, (int, float)) and not isinstance(first, bool):
            score += 10
        # 5. Depth penalty so top-level fields beat deeply nested duplicates
        score -= path.count(".") * 6
        # 6. Coverage across sampled records
        score += int((len(non_empty) / max(len(sample_records), 1)) * 10)
        scored.append((-score, path.count("."), path))

    scored.sort()
    all_ranked = [path for _, _, path in scored]
    selected = all_ranked[: max(1, int(max_fields))]
    other = [p for p in field_values if p not in set(selected)]
    samples = {
        p: _format_sample(next((v for v in field_values[p] if v not in (None, "", [], {})), None))
        for p in selected
    }
    return {
        "items_path": items_path,
        "selected_fields": selected,
        "other_fields": other[:40],
        "samples": samples,
    }


def list_omitted_fields(payload: Any, selected_fields: list[str], *, items_path: str = "") -> list[str]:
    """Return available leaf field paths present in `payload` that were omitted by `selected_fields`."""
    selected = set(selected_fields)
    target = payload
    if items_path and items_path != "{}":
        clean_path = items_path[:-2] if items_path.endswith("{}") else items_path
        for part in clean_path.split("."):
            if not part:
                continue
            if isinstance(target, dict):
                target = target.get(part)
            else:
                target = None
                break
    sample: dict[str, Any] | None = None
    if isinstance(target, list):
        sample = next((x for x in target if isinstance(x, dict)), None)
    elif isinstance(target, dict):
        if items_path.endswith("{}"):
            sample = next((x for x in target.values() if isinstance(x, dict)), None)
        else:
            sample = target
    if not sample:
        return []
    found = [p for p, _ in _flatten_record_paths(sample)]
    return [p for p in found if p not in selected and not _NOISE_KEY_RE.search(p)][:40]


def outline_payload(payload: Any, *, max_chars: int = 2000) -> dict[str, Any]:
    """Zero-LLM compact structural scout of any JSON payload."""
    info = infer_fields(payload, max_fields=10)
    summary: dict[str, Any] = {
        "type": type(payload).__name__,
        "items_path": info["items_path"],
        "selected_fields": info["selected_fields"],
        "other_fields": info["other_fields"],
        "samples": info["samples"],
    }
    if isinstance(payload, list):
        summary["count"] = len(payload)
    elif isinstance(payload, dict):
        summary["top_keys"] = list(payload.keys())[:25]
    raw = json.dumps(summary, ensure_ascii=False)
    if len(raw) > max_chars:
        summary["other_fields"] = summary["other_fields"][:10]
    return summary


# --- [4.8] Network capture shape index & field lookup -------------------------------------------

def _type_tag(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    if isinstance(val, str):
        return "str"
    if isinstance(val, list):
        return f"list[{len(val)}]"
    if isinstance(val, dict):
        return f"obj[{len(val)}]"
    return type(val).__name__


def extract_json_shape(payload: Any, *, max_entries: int = 60, max_depth: int = 4) -> dict[str, str]:
    """Flatten a JSON value into a bounded `path -> type` shape map (never dumps raw bodies)."""
    shape: dict[str, str] = {}

    def _walk(node: Any, path: str, depth: int) -> None:
        if len(shape) >= max_entries or depth > max_depth:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                if len(shape) >= max_entries:
                    break
                sub = f"{path}.{k}" if path else str(k)
                if isinstance(v, (dict, list)):
                    shape[sub] = _type_tag(v)
                    _walk(v, sub, depth + 1)
                else:
                    shape[sub] = _type_tag(v)
        elif isinstance(node, list) and node:
            first = next((x for x in node if x is not None), None)
            if isinstance(first, dict):
                _walk(first, f"{path}[]" if path else "[]", depth + 1)
            elif first is not None and len(shape) < max_entries:
                shape[f"{path}[]" if path else "[]"] = _type_tag(first)

    _walk(payload, "", 0)
    return shape


def index_network_shapes(events: list[dict[str, Any]], *, max_chars: int = 2048) -> list[dict[str, Any]]:
    """Build compact shape index entries for captured network events (capped at `max_chars` per entry)."""
    indexed: list[dict[str, Any]] = []
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict):
            continue
        payload = ev.get("response_json")
        if payload is None and isinstance(ev.get("response_body"), str):
            payload = parse_json_text(ev["response_body"])
        if payload is None:
            continue
        shape = extract_json_shape(payload)
        encoded = json.dumps(shape, ensure_ascii=False)
        if len(encoded) > max_chars:
            trimmed: dict[str, str] = {}
            used = 2
            for k, v in shape.items():
                item_len = len(k) + len(v) + 8
                if used + item_len > max_chars:
                    break
                trimmed[k] = v
                used += item_len
            shape = trimmed
        parsed_url = urlparse(str(ev.get("url") or ""))
        indexed.append({
            "index": idx,
            "method": str(ev.get("method") or "GET").upper(),
            "host": parsed_url.hostname or "",
            "path": parsed_url.path or "/",
            "url": str(ev.get("url") or ""),
            "status": int(ev.get("status") or 0),
            "field_count": len(shape),
            "shape": shape,
        })
    return indexed


def filter_network_shapes(
    events: list[dict[str, Any]],
    fields: list[str] | str,
    *,
    max_chars: int = 2048,
) -> list[dict[str, Any]]:
    """Search captured network shapes by any-segment field names (e.g. `--filter 'author,text,likes'`)."""
    if isinstance(fields, str):
        needles = [tok.strip().lower() for tok in fields.split(",") if tok.strip()]
    else:
        needles = [str(tok).strip().lower() for tok in fields if str(tok).strip()]
    indexed = index_network_shapes(events, max_chars=max_chars)
    if not needles:
        return indexed

    matches: list[dict[str, Any]] = []
    for entry in indexed:
        segments: dict[str, list[str]] = {}
        for path in entry["shape"]:
            for seg in re.split(r"[.\[\]]+", path):
                seg_l = seg.lower()
                if seg_l:
                    segments.setdefault(seg_l, []).append(path)
        matched_fields: dict[str, list[str]] = {}
        for needle in needles:
            hit_paths: list[str] = []
            for seg_l, paths in segments.items():
                if needle == seg_l or needle in seg_l:
                    hit_paths.extend(paths)
            if hit_paths:
                matched_fields[needle] = sorted(set(hit_paths))[:6]
        if matched_fields:
            matches.append({
                **entry,
                "matched_fields": matched_fields,
                "match_score": len(matched_fields),
            })
    matches.sort(key=lambda m: (-m["match_score"], m["index"]))
    return matches


# --- [4.8] Readability-style clean article extraction -------------------------------------------

class _ReadabilityExtractor(HTMLParser):
    """Extract main readable article block by scoring text density and stripping boilerplate."""

    _DROP_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "footer", "aside", "form", "iframe", "button"})
    _BOILERPLATE_RE = re.compile(r"(?:nav|footer|sidebar|cookie|banner|modal|popup|advert|promo|menu|comment|share|related)", re.I)

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.byline = ""
        self._in_title = False
        self._drop_depth = 0
        self._stack: list[dict[str, Any]] = []
        self._candidates: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "meta":
            name = (attr_map.get("name") or attr_map.get("property") or "").lower()
            if name in ("author", "article:author") and attr_map.get("content") and not self.byline:
                self.byline = attr_map["content"].strip()
            if name in ("og:title", "twitter:title") and attr_map.get("content") and not self.title:
                self.title = attr_map["content"].strip()
            return
        if t == "title":
            self._in_title = True
            return
        cls_id = f"{attr_map.get('class', '')} {attr_map.get('id', '')}"
        if t in self._DROP_TAGS or (t in ("div", "section", "ul", "header") and self._BOILERPLATE_RE.search(cls_id) and t != "article"):
            self._drop_depth += 1
            return
        if self._drop_depth:
            return
        if t in ("article", "main", "section", "div", "body"):
            self._stack.append({"tag": t, "html": [], "text_len": 0, "link_len": 0, "p_count": 0, "in_a": False})
        if self._stack:
            raw_attrs = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in attr_map.items() if k in ("href", "src", "alt"))
            self._stack[-1]["html"].append(f"<{t}{raw_attrs}>")
            if t == "p":
                self._stack[-1]["p_count"] += 1
            if t == "a":
                self._stack[-1]["in_a"] = True

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
            return
        if self._drop_depth:
            if t in self._DROP_TAGS or t in ("div", "section", "ul", "header"):
                self._drop_depth = max(0, self._drop_depth - 1)
            return
        if not self._stack:
            return
        if t == "a":
            self._stack[-1]["in_a"] = False
        self._stack[-1]["html"].append(f"</{t}>")
        if t == self._stack[-1]["tag"]:
            block = self._stack.pop()
            self._candidates.append(block)
            if self._stack:
                parent = self._stack[-1]
                parent["html"].extend(block["html"])
                parent["text_len"] += block["text_len"]
                parent["link_len"] += block["link_len"]
                parent["p_count"] += block["p_count"]

    def handle_data(self, data: str) -> None:
        if self._in_title and not self.title:
            self.title = data.strip()
        if self._drop_depth or not self._stack:
            return
        text = re.sub(r"\s+", " ", data)
        if text.strip():
            top = self._stack[-1]
            top["html"].append(html.escape(text))
            top["text_len"] += len(text.strip())
            if top["in_a"]:
                top["link_len"] += len(text.strip())

    def best_html(self) -> str:
        best_score = -1.0
        best = ""
        for cand in self._candidates:
            tlen = cand["text_len"]
            if tlen < 40:
                continue
            link_density = cand["link_len"] / max(tlen, 1)
            bonus = 2.0 if cand["tag"] in ("article", "main") else 1.0
            score = (tlen * (1.0 - min(link_density, 0.85)) + cand["p_count"] * 40) * bonus
            if score > best_score:
                best_score = score
                best = "".join(cand["html"])
        return best


def extract_article_markdown(html_text: str, *, base_url: str = "", max_chars: int = 16000) -> dict[str, Any]:
    """Readability-style clean article extraction from raw HTML into compact Markdown."""
    parser = _ReadabilityExtractor()
    parser.feed(html_text)
    parser.close()
    best = parser.best_html() or html_text
    md, images = html_to_markdown(best, base_url=base_url)
    truncated = len(md) > max_chars
    if truncated:
        md = md[:max_chars] + "\n…"
    return {
        "title": parser.title,
        "byline": parser.byline,
        "markdown": md,
        "chars": len(md),
        "est_tokens": max(1, (len(md) + 3) // 4),
        "images": images[:20],
        "truncated": truncated,
    }


# --- Declarative HTML extraction (`json_ld`, `css`, `meta`, `text`, `article`) -------------------

class _HtmlNode:
    __slots__ = ("tag", "attrs", "children", "text_parts", "parent")

    def __init__(self, tag: str, attrs: dict[str, str], parent: _HtmlNode | None = None) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[_HtmlNode] = []
        self.text_parts: list[str] = []
        self.parent = parent

    def full_text(self) -> str:
        parts: list[str] = []

        def _collect(node: _HtmlNode) -> None:
            if node.tag in ("script", "style", "noscript", "template"):
                return
            for p in node.text_parts:
                parts.append(p)
            for child in node.children:
                _collect(child)

        _collect(self)
        return re.sub(r"\s+", " ", "".join(parts)).strip()


class _MiniDomBuilder(HTMLParser):
    _VOID_TAGS = frozenset({
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    })

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _HtmlNode("document", {})
        self.meta: dict[str, str] = {}
        self.title = ""
        self._stack: list[_HtmlNode] = [self.root]
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "meta":
            key = (attr_map.get("name") or attr_map.get("property") or "").strip()
            val = (attr_map.get("content") or "").strip()
            if key and val and key not in self.meta:
                self.meta[key] = val
        if t == "title":
            self._in_title = True
        parent = self._stack[-1]
        node = _HtmlNode(t, attr_map, parent=parent)
        parent.children.append(node)
        if t not in self._VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "meta":
            key = (attr_map.get("name") or attr_map.get("property") or "").strip()
            val = (attr_map.get("content") or "").strip()
            if key and val and key not in self.meta:
                self.meta[key] = val
        parent = self._stack[-1]
        parent.children.append(_HtmlNode(t, attr_map, parent=parent))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == t:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._in_title and not self.title and data.strip():
            self.title = re.sub(r"\s+", " ", data).strip()
        if self._stack:
            self._stack[-1].text_parts.append(data)


_SIMPLE_SEL_RE = re.compile(
    r"^(?P<tag>[a-zA-Z0-9_-]+|\*)?(?P<rest>(?:#[a-zA-Z0-9_-]+|\.[a-zA-Z0-9_-]+|\[[^]]+\])*)$"
)
_ATTR_PRED_RE = re.compile(
    r"\[\s*([a-zA-Z0-9_:-]+)\s*(?:(=|\*=|\^=|\$=)\s*(?:\"([^\"]*)\"|'([^']*)'|([^\]\s]+)))?\s*\]"
)


def _match_simple_selector(node: _HtmlNode, simple: str) -> bool:
    m = _SIMPLE_SEL_RE.fullmatch(simple.strip())
    if not m:
        return False
    tag = m.group("tag")
    if tag and tag != "*" and node.tag != tag.lower():
        return False
    rest = m.group("rest") or ""
    if not rest:
        return True
    # Check #id and .class outside [...]
    outside = _ATTR_PRED_RE.sub("", rest)
    for token in re.findall(r"[#.][a-zA-Z0-9_-]+", outside):
        if token.startswith("#"):
            if node.attrs.get("id") != token[1:]:
                return False
        elif token.startswith("."):
            classes = set(node.attrs.get("class", "").split())
            if token[1:] not in classes:
                return False
    for am in _ATTR_PRED_RE.finditer(rest):
        aname = am.group(1).lower()
        op = am.group(2)
        aval = am.group(3) if am.group(3) is not None else (am.group(4) if am.group(4) is not None else am.group(5))
        if aname not in node.attrs:
            return False
        if op is not None and aval is not None:
            actual = node.attrs[aname]
            if op == "=" and actual != aval:
                return False
            if op == "*=" and aval not in actual:
                return False
            if op == "^=" and not actual.startswith(aval):
                return False
            if op == "$=" and not actual.endswith(aval):
                return False
    return True


def _query_css_nodes(root: _HtmlNode, selector: str) -> list[_HtmlNode]:
    """Query `_HtmlNode` tree with basic CSS selectors (tag, #id, .class, [attr], A B, A > B, comma)."""
    all_nodes: list[_HtmlNode] = []

    def _walk(n: _HtmlNode) -> None:
        for ch in n.children:
            all_nodes.append(ch)
            _walk(ch)

    _walk(root)

    def _matches_chain(node: _HtmlNode, parts: list[tuple[str, str]]) -> bool:
        # parts is list of (combinator_before, simple_selector) from left to right
        if not parts:
            return False
        if not _match_simple_selector(node, parts[-1][1]):
            return False
        if len(parts) == 1:
            return True
        comb = parts[-1][0]
        prev_parts = parts[:-1]
        if comb == ">":
            return node.parent is not None and _matches_chain(node.parent, prev_parts)
        cur = node.parent
        while cur is not None and cur.tag != "document":
            if _matches_chain(cur, prev_parts):
                return True
            cur = cur.parent
        return False

    matched: list[_HtmlNode] = []
    seen: set[int] = set()
    for branch in selector.split(","):
        branch = branch.strip()
        if not branch:
            continue
        tokens = re.findall(r">|[^\s>]+", branch)
        parts: list[tuple[str, str]] = []
        pending_comb = " "
        for tok in tokens:
            if tok == ">":
                pending_comb = ">"
            else:
                parts.append((pending_comb if parts else "", tok))
                pending_comb = " "
        if not parts:
            continue
        for node in all_nodes:
            if id(node) not in seen and _matches_chain(node, parts):
                seen.add(id(node))
                matched.append(node)
    return matched


def _flatten_json_ld(items: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, list):
            out.extend(_flatten_json_ld(item))
        elif isinstance(item, dict):
            if isinstance(item.get("@graph"), list):
                out.extend(_flatten_json_ld(item["@graph"]))
            out.append(item)
    return out


def _matches_json_ld_type(obj: dict[str, Any], wanted_type: str) -> bool:
    t = obj.get("@type")
    wl = wanted_type.strip().lower()
    if isinstance(t, str):
        return t.strip().lower() == wl
    if isinstance(t, list):
        return any(str(x).strip().lower() == wl for x in t)
    return False


HTML_EXTRACT_KEYS = frozenset({"json_ld", "css", "meta", "text", "article"})


def has_html_extract_spec(extract_spec: Any) -> bool:
    return isinstance(extract_spec, dict) and any(k in extract_spec for k in HTML_EXTRACT_KEYS)


def extract_html_spec(html_text: str, extract_spec: dict[str, Any], *, base_url: str = "") -> Any:
    """Declaratively extract JSON-LD, CSS selectors, meta tags, or clean text from HTML."""
    out: dict[str, Any] = {}
    need_dom = bool("css" in extract_spec or "meta" in extract_spec or ("text" in extract_spec and extract_spec["text"] != "article"))
    builder: _MiniDomBuilder | None = None
    if need_dom:
        builder = _MiniDomBuilder()
        builder.feed(html_text)
        builder.close()

    if "json_ld" in extract_spec and extract_spec["json_ld"]:
        jld_spec = extract_spec["json_ld"]
        raw_blocks = [item["data"] for item in extract_embedded_json(html_text) if item.get("source") == "json-ld"]
        objs = _flatten_json_ld(raw_blocks)
        if isinstance(jld_spec, str) and jld_spec.strip():
            objs = [o for o in objs if _matches_json_ld_type(o, jld_spec)]
        elif isinstance(jld_spec, dict):
            want_type = str(jld_spec.get("type") or jld_spec.get("@type") or "").strip()
            if want_type:
                objs = [o for o in objs if _matches_json_ld_type(o, want_type)]
            fields = [str(f) for f in (jld_spec.get("fields") or []) if f]
            if fields:
                projected: list[dict[str, Any]] = []
                for o in objs:
                    row: dict[str, Any] = {}
                    for f in fields:
                        cur: Any = o
                        for part in f.split("."):
                            cur = cur.get(part) if isinstance(cur, dict) else None
                            if cur is None:
                                break
                        if cur is not None:
                            row[f] = cur
                    if row:
                        projected.append(row)
                objs = projected
        out["json_ld"] = objs[0] if len(objs) == 1 else objs

    if "meta" in extract_spec and extract_spec["meta"] and builder is not None:
        mspec = extract_spec["meta"]
        if mspec is True:
            out["meta"] = dict(builder.meta)
        elif isinstance(mspec, list):
            out["meta"] = {str(k): builder.meta[str(k)] for k in mspec if str(k) in builder.meta}
        elif isinstance(mspec, dict):
            out["meta"] = {str(alias): builder.meta[str(mk)] for alias, mk in mspec.items() if str(mk) in builder.meta}

    if "css" in extract_spec and extract_spec["css"] and builder is not None:
        cspec = extract_spec["css"]

        def _eval_css_entry(entry: Any) -> Any:
            if isinstance(entry, str):
                sel = entry.strip()
                attr: str | None = None
                if "@" in sel and not sel.startswith("@"):
                    sel, attr = sel.rsplit("@", 1)
                    sel, attr = sel.strip(), attr.strip().lower()
                nodes = _query_css_nodes(builder.root, sel)
                if not nodes:
                    return None
                return nodes[0].attrs.get(attr) if attr else nodes[0].full_text()
            if isinstance(entry, dict):
                sel = str(entry.get("selector") or "").strip()
                attr = str(entry.get("attr") or "").strip().lower() or None
                want_all = bool(entry.get("all"))
                nodes = _query_css_nodes(builder.root, sel) if sel else []
                vals = [n.attrs.get(attr) if attr else n.full_text() for n in nodes]
                vals = [v for v in vals if v not in (None, "")]
                if want_all:
                    return vals
                return vals[0] if vals else None
            return None

        if isinstance(cspec, str):
            out["css"] = _eval_css_entry(cspec)
        elif isinstance(cspec, dict):
            out["css"] = {str(k): _eval_css_entry(v) for k, v in cspec.items()}

    if "article" in extract_spec and extract_spec["article"]:
        mc = int(extract_spec["article"].get("max_chars", 16000)) if isinstance(extract_spec["article"], dict) else 16000
        out["article"] = extract_article_markdown(html_text, base_url=base_url, max_chars=mc)

    if "text" in extract_spec and extract_spec["text"]:
        tspec = extract_spec["text"]
        if tspec == "article":
            out["text"] = extract_article_markdown(html_text, base_url=base_url)
        elif builder is not None:
            if isinstance(tspec, dict) and tspec.get("selector"):
                nodes = _query_css_nodes(builder.root, str(tspec["selector"]))
                txt = "\n".join(n.full_text() for n in nodes if n.full_text())
            else:
                txt = builder.root.full_text()
            if isinstance(tspec, dict) and tspec.get("max_chars"):
                txt = txt[: int(tspec["max_chars"])]
            out["text"] = txt

    # If caller specified a single HTML extraction mode, unwrap cleanly when unambiguous
    present_modes = [k for k in ("json_ld", "css", "meta", "text", "article") if k in out]
    if len(present_modes) == 1:
        return out[present_modes[0]]
    return out
