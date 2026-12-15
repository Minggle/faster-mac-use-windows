# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Executable contracts for agent-facing docs, skill parity, and benchmark hygiene."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TestDocContracts(unittest.TestCase):
    def test_agent_docs_budgets_and_skill_parity(self) -> None:
        repo_skill = ROOT / ".agents" / "skills" / "browser-routing" / "SKILL.md"
        bundle_skill = ROOT / "src" / "fmu" / "bundle" / "skills" / "browser-routing" / "SKILL.md"
        top_skill = ROOT / "skills" / "browser-routing" / "SKILL.md"
        self.assertEqual(repo_skill.read_bytes(), bundle_skill.read_bytes())
        self.assertEqual(repo_skill.read_bytes(), top_skill.read_bytes())
        routing = top_skill.read_text(encoding="utf-8")
        self.assertNotRegex(routing, r"\b49 ms\b")
        self.assertIn("(~84.5 ms p50, 0-focus)", routing)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertRegex(readme, r"84\.5 ms`?\s*p50")

        for name in ("browser-routing", "mac-background-use", "website-to-cli", "zero-token-web-qa"):
            skill_path = ROOT / "skills" / name / "SKILL.md"
            self.assertTrue(skill_path.is_file(), f"Missing top-level skill: {skill_path}")
            text = skill_path.read_text(encoding="utf-8")
            self.assertIn("license: MIT", text)
            self.assertNotIn("DevToolsActivePort", text)
            self.assertLessEqual(len(text.splitlines()), 60)
            flags = set(re.findall(r"(?<![A-Za-z0-9-])(--[a-z][a-z0-9-]{2,})\b", text))
            self.assertLess(len(flags), 5, f"Too many restated CLI flags in {skill_path}: {sorted(flags)}")

        root_agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("<!-- lifan-builds:agent-notice -->", root_agents)
        self.assertIn("<!-- /lifan-builds:agent-notice -->", root_agents)
        self.assertLessEqual(len(root_agents.encode("utf-8")), 3000)

        arch_doc = (ROOT / "docs" / "architecture_and_benchmarks.md").read_text(encoding="utf-8")
        self.assertNotIn("DevToolsActivePort", arch_doc)
        self.assertLessEqual(len(arch_doc.encode("utf-8")), 14000)
        for workload in ("Workload A", "Workload B", "Workload C", "Workload D", "Workload E"):
            self.assertIn(workload, arch_doc)

        design_path = ROOT / "DESIGN.md"
        if design_path.is_file():
            design_doc = design_path.read_text(encoding="utf-8")
            self.assertIn("## Iconography", design_doc)
            self.assertLessEqual(len(design_doc.encode("utf-8")), 6000)

    def test_starter_site_adapters_secret_free(self) -> None:
        import sys
        import yaml

        src_dir = str(ROOT / "src")
        if src_dir not in sys.path:
            sys.path.insert(0, src_dir)
        from fmu.headlessify import audit_adapter_for_secrets

        site_files = sorted((ROOT / "sites").glob("*.yaml"))
        self.assertGreaterEqual(len(site_files), 8)
        for path in site_files:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict, f"Invalid YAML in {path}")
            self.assertEqual(audit_adapter_for_secrets(data), [], f"Secret audit failed for {path}")


if __name__ == "__main__":
    unittest.main()
