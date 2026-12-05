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
        self.assertEqual(repo_skill.read_bytes(), bundle_skill.read_bytes())

        skill_text = repo_skill.read_text(encoding="utf-8")
        self.assertNotIn("DevToolsActivePort", skill_text)
        self.assertLessEqual(len(skill_text.splitlines()), 60)
        cli_flags = set(re.findall(r"(?<![A-Za-z0-9-])(--[a-z][a-z0-9-]{2,})\b", skill_text))
        self.assertLess(len(cli_flags), 5, f"Too many restated CLI flags in SKILL.md: {sorted(cli_flags)}")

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


if __name__ == "__main__":
    unittest.main()
