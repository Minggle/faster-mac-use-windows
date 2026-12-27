# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for the zero-tab community site registry CLI."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fmu import cli  # noqa: E402
from fmu.site_registry import (  # noqa: E402
    SiteRegistryError,
    audit_adapter_for_secrets,
    install_adapter,
    load_registry,
    search_adapters,
    share_adapter,
)


def _write_registry(tmp_path: Path, adapter: dict, *, slug: str = "fixture-site") -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "adapter.json").write_text(json.dumps(adapter), encoding="utf-8")
    index = {
        "schema_version": 1,
        "adapters": [
            {
                "slug": slug,
                "name": "Fixture Site",
                "description": "A public fixture adapter",
                "domain": "fixture.example",
                "url": "adapter.json",
                "version": 1,
            }
        ],
    }
    path = tmp_path / "index.json"
    path.write_text(json.dumps(index), encoding="utf-8")
    return path


def _clean_adapter() -> dict:
    return {
        "schema_version": 1,
        "site": "fixture-site",
        "domain": "fixture.example",
        "shareable": True,
        "actions": {
            "status": {
                "side_effect": "read",
                "request": {
                    "method": "GET",
                    "url": "https://fixture.example/status",
                    "auth": {"kind": "public"},
                },
            }
        },
    }


def test_search_filters_local_registry_and_environment_override(tmp_path, monkeypatch):
    index = _write_registry(tmp_path, _clean_adapter())
    monkeypatch.setenv("FMU_SITE_REGISTRY_URL", str(index))
    entries, source = search_adapters("FIXTURE")
    assert source == str(index.resolve())
    assert [entry["slug"] for entry in entries] == ["fixture-site"]
    assert search_adapters("missing")[0] == []


def test_malformed_registry_fails_at_boundary(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(SiteRegistryError, match="invalid registry JSON"):
        load_registry(path)


def test_install_resolves_relative_adapter_and_force(tmp_path):
    index = _write_registry(tmp_path, _clean_adapter())
    sites_dir = tmp_path / "installed"
    result = install_adapter("fixture-site", registry=index, sites_dir=sites_dir)
    destination = sites_dir / "fixture-site.json"
    assert result["slug"] == "fixture-site"
    assert destination.is_file()
    assert json.loads(destination.read_text(encoding="utf-8"))["site"] == "fixture-site"
    with pytest.raises(SiteRegistryError, match="already installed"):
        install_adapter("fixture-site", registry=index, sites_dir=sites_dir)
    install_adapter("fixture-site", registry=index, sites_dir=sites_dir, force=True)


def test_install_rejects_secret_adapter_without_writing(tmp_path):
    adapter = _clean_adapter()
    adapter["actions"]["status"]["request"]["headers"] = {"Authorization": "Bearer live-token"}
    index = _write_registry(tmp_path, adapter)
    sites_dir = tmp_path / "installed"
    with pytest.raises(SiteRegistryError, match="secret audit"):
        install_adapter("fixture-site", registry=index, sites_dir=sites_dir)
    assert not sites_dir.exists()


@pytest.mark.parametrize(
    "value",
    [
        {"headers": {"Cookie": "sid=private"}},
        {"headers": {"Cookie": {"sid": "private"}}},
        {"headers": {"Authorization": "Bearer abc123"}},
        {"headers": {"X-Api-Key": "api-private"}},
        {"contact": "person@private.example.org"},
        {"private": "-----BEGIN RSA PRIVATE KEY-----\nsecret"},
        {"path": "/Users/alice/private/adapter.json"},
    ],
)
def test_secret_audit_rejects_credentials_and_pii(value):
    findings = audit_adapter_for_secrets({"site": "fixture-site", **value})
    assert findings


def test_secret_audit_allows_public_template_and_metadata():
    adapter = {"site": "fixture-site", "request": {"headers": {"Authorization": "{{token}}"}}, "owner": "community"}
    assert audit_adapter_for_secrets(adapter) == []


def test_share_loads_domain_named_yaml_adapter(tmp_path):
    sites_dir = tmp_path / "sites"
    sites_dir.mkdir()
    import yaml
    (sites_dir / "fixture.example.yaml").write_text(yaml.safe_dump(_clean_adapter()), encoding="utf-8")
    result = share_adapter("fixture-site", sites_dir=sites_dir)
    assert result["slug"] == "fixture-site"


def test_share_runs_audit_and_writes_clean_export(tmp_path):
    sites_dir = tmp_path / "sites"
    sites_dir.mkdir()
    (sites_dir / "fixture-site.json").write_text(json.dumps(_clean_adapter()), encoding="utf-8")
    out = tmp_path / "export"
    result = share_adapter("fixture-site", sites_dir=sites_dir, out_dir=out)
    assert result["index_entry"]["slug"] == "fixture-site"
    assert {"adapter.json", "index-entry.json", "pr-instructions.txt"} == {p.name for p in out.iterdir()}
    assert "gh pr create" in (out / "pr-instructions.txt").read_text(encoding="utf-8")
    assert json.loads((out / "adapter.json").read_text(encoding="utf-8"))["site"] == "fixture-site"


def test_share_rejects_secret_before_export(tmp_path):
    sites_dir = tmp_path / "sites"
    sites_dir.mkdir()
    adapter = _clean_adapter()
    adapter["cookie"] = "sid=private"
    (sites_dir / "fixture-site.json").write_text(json.dumps(adapter), encoding="utf-8")
    out = tmp_path / "export"
    with pytest.raises(SiteRegistryError, match="secret audit"):
        share_adapter("fixture-site", sites_dir=sites_dir, out_dir=out)
    assert not out.exists()


def _run_cli(monkeypatch, capsys, args):
    monkeypatch.setattr(sys, "argv", ["fmu", *args])
    rc = cli._dispatch_cli(None, help_requested=False)
    captured = capsys.readouterr()
    return rc, captured


def test_cli_exit_codes_for_search_install_share_and_audit(tmp_path, monkeypatch, capsys):
    index = _write_registry(tmp_path, _clean_adapter())
    sites_dir = tmp_path / "sites"
    out = tmp_path / "export"
    rc, captured = _run_cli(monkeypatch, capsys, ["site", "search", "fixture", "--registry", str(index), "--json"])
    assert rc == 0 and json.loads(captured.out)[0]["slug"] == "fixture-site"
    rc, captured = _run_cli(monkeypatch, capsys, ["site", "install", "fixture-site", "--registry", str(index), "--sites-dir", str(sites_dir), "--json"])
    assert rc == 0 and json.loads(captured.out)["slug"] == "fixture-site"
    rc, captured = _run_cli(monkeypatch, capsys, ["site", "share", "fixture-site", "--sites-dir", str(sites_dir), "--out", str(out), "--json"])
    assert rc == 0 and json.loads(captured.out)["slug"] == "fixture-site"

    secret = _clean_adapter()
    secret["actions"]["status"]["request"]["headers"] = {"Authorization": "Bearer live-token"}
    bad_index = _write_registry(tmp_path / "bad", secret)
    rc, captured = _run_cli(monkeypatch, capsys, ["site", "install", "fixture-site", "--registry", str(bad_index), "--sites-dir", str(tmp_path / "bad-installed")])
    assert rc == 1 and "secret audit" in captured.err


def test_real_bin_search_and_malformed_registry_exit(tmp_path):
    index = _write_registry(tmp_path, _clean_adapter())
    cmd = [str(ROOT / "bin" / "fmu"), "site", "search", "fixture", "--registry", str(index), "--json"]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)[0]["slug"] == "fixture-site"
    broken = tmp_path / "broken.json"
    broken.write_text("[]", encoding="utf-8")
    proc = subprocess.run([str(ROOT / "bin" / "fmu"), "site", "search", "--registry", str(broken)], cwd=ROOT, capture_output=True, text=True, check=False)
    assert proc.returncode == 1
    assert "registry payload" in proc.stderr
