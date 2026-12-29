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
STARTER_HINT = "fmu site install --pack starter"


class SiteRegistryError(ValueError):
    """A registry boundary or adapter validation error."""


class RegistryUnreachable(SiteRegistryError):
    """The registry source could not be read (offline, DNS, 5xx)."""


def bundled_sites_dir() -> Path:
    """Starter adapters shipped inside the wheel (or the checkout's sites/ directory)."""
    here = Path(__file__).resolve().parent
    packaged = here / "starter_sites"
    return packaged if packaged.is_dir() else here.parents[1] / "sites"


def bundled_skill_dir() -> Path:
    """The website-to-cli skill shipped inside the wheel (or the checkout's skills/ directory)."""
    here = Path(__file__).resolve().parent
    packaged = here / "skill_website_to_cli"
    return packaged if packaged.is_dir() else here.parents[1] / "skills" / "website-to-cli"


def bundled_index() -> str:
    return str(bundled_sites_dir() / "index.json")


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
    except SiteRegistryError:
        raise
    except (OSError, HTTPException) as exc:
        raise RegistryUnreachable(f"cannot read registry source: {exc}") from exc
    except (UnicodeDecodeError, ValueError) as exc:
        raise SiteRegistryError(f"cannot read registry source: {exc}") from exc


def load_registry(source: str | Path | None = None) -> tuple[list[dict[str, Any]], str]:
    entries, _packs, location = load_index(source)
    return entries, location


def load_index(source: str | Path | None = None) -> tuple[list[dict[str, Any]], dict[str, list[str]], str]:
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
    packs = payload.get("packs", {})
    if not isinstance(packs, dict):
        raise SiteRegistryError("registry packs must be an object")
    for name, members in packs.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(name)):
            raise SiteRegistryError("invalid pack name")
        if not isinstance(members, list) or not all(isinstance(m, str) and m in seen for m in members):
            raise SiteRegistryError(f"pack {name} must list slugs present in the registry")
    return entries, packs, location


def search_adapters(query: str = "", *, registry: str | Path | None = None) -> tuple[list[dict[str, Any]], str]:
    if registry is None and not os.environ.get("FMU_SITE_REGISTRY_URL"):
        entries, source = load_registry(bundled_index())
    else:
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
    from fmu.site_vet import vet_adapter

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
    vet = vet_adapter(adapter, strict_pure_data=True)
    if not vet.ok:
        raise SiteRegistryError("adapter failed security vetting: " + "; ".join(vet.violations[:4]))
    clean = {key: value for key, value in adapter.items() if not key.startswith("_")}
    clean["site"] = slug
    return clean


def _install_entry(
    entry: dict[str, Any], source: str, *, sites_dir: str | Path | None, force: bool,
) -> dict[str, Any]:
    slug = entry["slug"]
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
    return {"slug": slug, "path": str(destination), "domain": clean["domain"], "source": source}


def install_adapter(
    slug: str, *, registry: str | Path | None = None, sites_dir: str | Path | None = None, force: bool = False,
) -> dict[str, Any]:
    """Install one adapter. Without an explicit registry the wheel's bundled index wins, then the community registry."""
    _valid_slug(slug)
    entries, source = load_registry(registry or bundled_index())
    entry = next((item for item in entries if item["slug"] == slug), None)
    if entry is None and registry is None:
        entries, source = load_registry()
        entry = next((item for item in entries if item["slug"] == slug), None)
    if entry is None:
        raise SiteRegistryError(f"adapter not found in registry: {slug} (browse with: fmu site search)")
    return _install_entry(entry, source, sites_dir=sites_dir, force=force)


def install_pack(
    name: str, *, registry: str | Path | None = None, sites_dir: str | Path | None = None, force: bool = False,
) -> dict[str, Any]:
    """Install every adapter in a registry pack. Defaults to the offline-capable bundled index."""
    entries, packs, source = load_index(registry or bundled_index())
    if name not in packs:
        raise SiteRegistryError(f"unknown pack: {name} (available: {', '.join(sorted(packs)) or 'none'})")
    by_slug = {entry["slug"]: entry for entry in entries}
    installed: list[str] = []
    skipped: list[str] = []
    for slug in packs[name]:
        if (headlessify.get_sites_dir(sites_dir) / f"{slug}.json").exists() and not force:
            skipped.append(slug)
            continue
        _install_entry(by_slug[slug], source, sites_dir=sites_dir, force=force)
        installed.append(slug)
    return {
        "pack": name,
        "source": "bundled" if source == bundled_index() else source,
        "installed": installed,
        "skipped": skipped,
        "count": len(installed),
        "sites_dir": str(headlessify.get_sites_dir(sites_dir)),
    }


def install_hint(slug_or_domain: str) -> str:
    """Actionable next step for a site that is not installed locally (checks the bundled index)."""
    entries, _packs, _ = load_index(bundled_index())
    needle = slug_or_domain.strip().casefold()
    domain = headlessify.normalize_domain(slug_or_domain)
    match = next((e for e in entries if e["slug"] == needle or (domain and headlessify.normalize_domain(e.get("domain")) == domain)), None)
    if match:
        return f"fmu site install {match['slug']}"
    return STARTER_HINT


def bundled_install_slug(domain: str) -> str | None:
    """Slug of a bundled registry adapter serving this domain, if any."""
    entries, _packs, _ = load_index(bundled_index())
    key = headlessify.normalize_domain(domain)
    return next((e["slug"] for e in entries if headlessify.normalize_domain(e.get("domain")) == key), None)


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
        parser.add_argument("--registry", help="Registry index file or URL (default: bundled starter index, then community registry)")
    if sub == "search":
        parser.add_argument("query", nargs="?", default="")
    elif sub == "install":
        parser.add_argument("slug", nargs="?", help="Adapter slug to install")
        parser.add_argument("--pack", help="Install a whole pack instead: starter, dev, cn or all (offline from the wheel)")
        parser.add_argument("--sites-dir")
        parser.add_argument("--force", action="store_true", help="Overwrite installed adapters")
    else:
        parser.add_argument("slug")
        parser.add_argument("--sites-dir")
        parser.add_argument("--out")
    args = parser.parse_args(rest)
    if sub == "install" and bool(args.slug) == bool(args.pack):
        parser.error("give exactly one of <slug> or --pack NAME (try: fmu site install --pack starter)")
    try:
        if sub == "search":
            entries, source = search_adapters(args.query, registry=args.registry)
            if args.json:
                print(json.dumps(entries, ensure_ascii=False, indent=2))
            else:
                for entry in entries:
                    print(f"{entry['slug']}\t{entry.get('name', '')}\t{entry.get('description', '')}")
                print(f"# fmu-site-registry source={source} count={len(entries)}")
        elif sub == "install" and args.pack:
            result = install_pack(args.pack, registry=args.registry, sites_dir=args.sites_dir, force=args.force)
            if args.json:
                print(json.dumps(result))
            else:
                print(f"Installed {result['count']} adapters from pack '{args.pack}' ({result['source']}); skipped {len(result['skipped'])} already installed")
                print("Try: fmu site list")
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
