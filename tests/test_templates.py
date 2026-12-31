"""Tests for bundled prompt/charter templates."""

from __future__ import annotations

import os
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LEAD_BRIEF = os.path.join(REPO_ROOT, "presets", "openchamber", "lead-brief.md")


class TestLeadBriefTemplate(unittest.TestCase):
    def setUp(self) -> None:
        with open(LEAD_BRIEF, encoding="utf-8") as fh:
            self.text = fh.read()

    def test_template_exists(self) -> None:
        self.assertTrue(os.path.isfile(LEAD_BRIEF))

    def test_verifier_gate_contract(self) -> None:
        self.assertIn("## Verifier gate (обязательно)", self.text)
        self.assertIn("verify:", self.text)
        self.assertIn("squad.accept", self.text)
        self.assertIn("squad.rework", self.text)

    def test_core_sections_present(self) -> None:
        self.assertIn("# Чартер Lead-оркестратора:", self.text)
        for heading in ("## Цель", "## КОНТРАКТ STOP-only", "## Strands"):
            self.assertIn(heading, self.text)

    def test_stop_only_rules(self) -> None:
        self.assertIn("«СТОП»", self.text)
        self.assertIn("lead.digest", self.text)
        self.assertIn("lead.team", self.text)

    def test_divergence_sweep_section(self) -> None:
        self.assertIn("## Divergence sweep", self.text)
        self.assertIn("divergence-sweep", self.text)

    def test_anti_slop_pipeline_rules(self) -> None:
        self.assertIn("1 автор на цельную фичу/UI", self.text)
        self.assertIn("Резюме наверх — можно, резюме вниз — никогда", self.text)
        self.assertIn("agent-roast", self.text)
        self.assertIn("claude-fable-5-2", self.text)


class TestDivergenceSweepSkill(unittest.TestCase):
    SKILL = os.path.join(REPO_ROOT, "skills", "divergence-sweep", "SKILL.md")

    def setUp(self) -> None:
        with open(self.SKILL, encoding="utf-8") as fh:
            self.text = fh.read()

    def test_skill_exists(self) -> None:
        self.assertTrue(os.path.isfile(self.SKILL))

    def test_frontmatter(self) -> None:
        self.assertTrue(self.text.startswith("---\n"))
        self.assertIn("name: divergence-sweep", self.text)
        self.assertIn("description:", self.text)

    def test_procedure_present(self) -> None:
        self.assertIn("lens", self.text)
        self.assertIn("ask_model", self.text)
        self.assertIn("compare_models", self.text)
        self.assertIn("lead.decisions", self.text)


if __name__ == "__main__":
    unittest.main()
