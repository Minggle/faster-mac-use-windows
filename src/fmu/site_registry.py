# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Community adapter registry. Entry URLs are relative to the versioned index."""

from __future__ import annotations

import argparse
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import parse_qsl, unquote, urljoin, urlparse
from urllib.request import urlopen

from fmu import headlessify

DEFAULT_REGISTRY_URL = "https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/sites/index.json"
REGISTRY_SCHEMA_VERSION = 1


class SiteRegistryError(ValueError):
    """A registry boundary or adapter validation error."""


def _valid_slug(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", value):
        raise SiteRegistryError("invalid adapter slug (use lowercase letters, digits and hyphens)")
    return value


def _read_source(source: str) -> str:
    try:
        parsed = urlparse(source)
        if parsed.scheme in ("http", "https"):
            with urlopen(source, timeout=20) as response:
                return response.read().decode("utf-8")
        if parsed.scheme:
            raise SiteRegistryError("registry sources must be local paths or HTTP(S) URLs")
        return Path(source).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, HTTPException, ValueError) as exc:
        raise SiteRegistryError(f"cannot read registry source: {exc}") from exc


def load_registry(source: str | Path | None = None) -> tuple[list[dict[str, Any]], str]:
    location = str(source or os.environ.get("FMU_SITE_REGISTRY_URL") or DEFAULT_REGISTRY_URL)
    if not urlparse(location).scheme:
        location = str(Path(location).expanduser().resolve())
    try:
        payload = json.loads(_read_source(location))
    except json.JSONDecodeError as exc:
        raise SiteRegistryError(f"invalid registry JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise SiteRegistryError("registry payload must be an object")
    version = payload.get("schema_version")
    if type(version) is not int or version != REGISTRY_SCHEMA_VERSION:
        raise SiteRegistryError("unsupported registry schema_version")
    entries = payload.get("adapters")
    if not isinstance(entries, list):
        raise SiteRegistryError("registry adapters must be an array")
    seen: set[str] = set()
    for index, item in enumerate(entries):
        if not isinstance(item, dict):
            raise SiteRegistryError(f"registry adapter entry {index} must be an object")
        slug = _valid_slug(item.get("slug"))
        if slug in seen:
            raise SiteRegistryError(f"duplicate registry adapter slug: {slug}")
        seen.add(slug)
        for field in ("name", "domain", "description"):
            if field in item and not isinstance(item[field], str):
                raise SiteRegistryError(f"invalid {field} for {slug}")
        url = item.get("url")
        if not isinstance(url, str) or not url.strip():
            raise SiteRegistryError(f"registry adapter {slug} is missing url")
        parsed = urlparse(url)
        if parsed.scheme:
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise SiteRegistryError(f"invalid adapter URL for {slug}")
        elif parsed.netloc or url.startswith("/") or ".." in Path(unquote(parsed.path)).parts:
            raise SiteRegistryError(f"adapter path must be relative to the registry for {slug}")
    return entries, location


def search_adapters(query: str = "", *, registry: str | Path | None = None) -> tuple[list[dict[str, Any]], str]:
    entries, source = load_registry(registry)
    needle = query.strip().casefold()
    matches = [
        entry for entry in entries
        if any(needle in entry.get(key, "").casefold() for key in ("slug", "name", "description", "domain"))
    ]
    return matches, source


# The local learner also accepts auth descriptors and placeholders. Public
# exports need to catch literal credentials in containers, URLs and free text.
_SENSITIVE_FIELD = re.compile(
    r"(?:authorization|proxyauthorization|(?:raw|set)?cookies?|password|passcode|passwd|"
    r".*(?:token|apikey|secret|privatekey)|sessionid|sid|ssn|phone|phonenumber|email)"
)
_PRIVATE_TEXT = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|\b(?:Bearer|Basic)\s+[\w.+/=-]+|"
    r"\b(?:cookie|authorization|(?:access[_-]?)?token|api[_-]?key|password|sessionid|sid)\s*[:=]\s*[^\s{&]+|"
    r"https?://[^/\s]+@|(?:^|\s)(?:~/|file:///|[a-z]:[\\/]Users[\\/])|"
    r"\b\d{3}-\d{2}-\d{4}\b", re.I
)


def audit_adapter_for_secrets(adapter: dict[str, Any]) -> list[str]:
    """Check raw input, including private metadata. Never print credential values."""
    if not isinstance(adapter, dict):
        raise TypeError("adapter must be an object")
    findings = headlessify.audit_adapter_for_secrets(adapter)

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if not isinstance(key, str):
                    raise SiteRegistryError("adapter keys must be strings")
                walk(key)
                field = re.sub(r"[-_ ]", "", key.lower())
                if _SENSITIVE_FIELD.fullmatch(field) and child not in (None, "", [], {}):
                    if not (isinstance(child, str) and headlessify._TEMPLATE_VAR_RE.fullmatch(child.strip())):
                        findings.append("sensitive field literal")
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
        elif isinstance(value, str):
            decoded = unquote(value)
            if _PRIVATE_TEXT.search(decoded) or headlessify._EMAIL_RE.search(decoded):
                findings.append("private text or email")
            elif "?" in decoded:
                for key, item in parse_qsl(urlparse(decoded).query):
                    if headlessify._is_sensitive_query_key(key) and not headlessify._TEMPLATE_VAR_RE.fullmatch(item):
                        findings.append("sensitive URL parameter")

    walk(adapter)
    return findings


def _community_adapter(adapter: dict[str, Any], slug: str) -> dict[str, Any]:
    if audit_adapter_for_secrets(adapter):
        # Even a finding's key path may contain PII.
        raise SiteRegistryError("adapter failed secret audit, remove credentials or personal data")
    if adapter.get("shareable", True) is not True:
        raise SiteRegistryError("adapter is marked private")
    if adapter.get("site", adapter.get("slug", slug)) != slug:
        raise SiteRegistryError("adapter site does not match requested slug")
    if adapter.get("schema_version", 1) != headlessify.ADAPTER_SCHEMA_VERSION:
        raise SiteRegistryError("unsupported adapter schema_version")
    domain = adapter.get("domain")
    if not isinstance(domain, str) or not domain or headlessify.normalize_domain(domain) != domain:
        raise SiteRegistryError("adapter requires a domain")
    actions = adapter.get("actions")
    if not isinstance(actions, dict) or not actions or not all(isinstance(a, dict) for a in actions.values()):
        raise SiteRegistryError("adapter requires a mapping of actions")
    clean = {key: value for key, value in adapter.items() if not key.startswith("_")}
    clean["site"] = slug
    return clean


def install_adapter(
    slug: str, *, registry: str | Path | None = None, sites_dir: str | Path | None = None, force: bool = False,
) -> dict[str, Any]:
    _valid_slug(slug)
    entries, source = load_registry(registry)
    entry = next((item for item in entries if item["slug"] == slug), None)
    if entry is None:
        raise SiteRegistryError(f"adapter not found in registry: {slug}")
    url = entry["url"]
    if not urlparse(url).scheme:
        if urlparse(source).scheme:
            url = urljoin(source, url)
        else:
            base = Path(source).parent
            target = (base / url).resolve()
            if not target.is_relative_to(base):
                raise SiteRegistryError("adapter path leaves registry directory")
            url = str(target)
    suffix = Path(urlparse(url).path).suffix.lower()
    raw = _read_source(url)
    try:
        adapter = headlessify._parse_adapter_text(raw, suffix=suffix if suffix in (".yml", ".yaml") else ".json")
    except ValueError as exc:
        raise SiteRegistryError("invalid adapter JSON or YAML") from exc
    clean = _community_adapter(adapter, slug)
    if entry.get("domain", clean["domain"]) != clean["domain"]:
        raise SiteRegistryError("adapter domain does not match registry")
    destination = headlessify.get_sites_dir(sites_dir) / f"{slug}.json"
    if destination.exists() and not force:
        raise SiteRegistryError(f"adapter already installed: {slug} (use --force)")
    headlessify._write_private_text(destination, headlessify._dump_adapter_text(clean, fmt="json"))
    return {"slug": slug, "path": str(destination), "domain": clean["domain"]}


def share_adapter(
    slug: str, *, sites_dir: str | Path | None = None, out_dir: str | Path | None = None,
) -> dict[str, Any]:
    _valid_slug(slug)
    adapter = headlessify.load_adapter(slug, sites_dir=sites_dir)
    if adapter is None:
        raise SiteRegistryError(f"local adapter not found or invalid: {slug}")
    # load_adapter adds this path to the in-memory copy.
    adapter.pop("_path")
    clean = _community_adapter(adapter, slug)
    entry = {
        "slug": slug,
        "name": clean.get("name", clean["domain"]),
        "description": clean.get("description", f"Community adapter for {clean['domain']}"),
        "domain": clean["domain"],
        "url": f"{slug}.json",
        "version": clean.get("schema_version", 1),
    }
    instructions = (
        f"Review the export. On a new branch, copy adapter.json to sites/{slug}.json.\n"
        "Add or replace the slug's entry in the adapters array of sites/index.json using index-entry.json.\n"
        f"Test with fmu site install {slug} --registry sites/index.json --sites-dir \"$(mktemp -d)\".\n"
        "Review the diff, commit and push the branch. After approval, run\n"
        f"gh pr create --base main --title 'Add site adapter {slug}' --body 'Community adapter for {slug}'\n"
    )
    if out_dir is not None:
        out = Path(out_dir).expanduser()
        for filename, data in (("adapter.json", clean), ("index-entry.json", entry)):
            headlessify._write_private_text(out / filename, headlessify._dump_adapter_text(data, fmt="json"))
        headlessify._write_private_text(out / "pr-instructions.txt", instructions)
    return {"slug": slug, "adapter": clean, "index_entry": entry, "pr_instructions": instructions}


def run_registry_cli(sub: str, rest: list[str]) -> int:
    parser = argparse.ArgumentParser(prog=f"fmu site {sub}", allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    if sub != "share":
        parser.add_argument("--registry")
    if sub == "search":
        parser.add_argument("query", nargs="?", default="")
    else:
        parser.add_argument("slug")
        parser.add_argument("--sites-dir")
        if sub == "install":
            parser.add_argument("--force", action="store_true")
        else:
            parser.add_argument("--out")
    args = parser.parse_args(rest)
    try:
        if sub == "search":
            entries, source = search_adapters(args.query, registry=args.registry)
            if args.json:
                print(json.dumps(entries, ensure_ascii=False, indent=2))
            else:
                for entry in entries:
                    print(f"{entry['slug']}\t{entry.get('name', '')}\t{entry.get('description', '')}")
                print(f"# fmu-site-registry source={source} count={len(entries)}")
        elif sub == "install":
            result = install_adapter(args.slug, registry=args.registry, sites_dir=args.sites_dir, force=args.force)
            print(json.dumps(result) if args.json else f"Installed {args.slug} at {result['path']}")
        else:
            result = share_adapter(args.slug, sites_dir=args.sites_dir, out_dir=args.out)
            if args.json or not args.out:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"Exported {args.slug} to {args.out}")
    except (SiteRegistryError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
