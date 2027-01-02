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
        self.assertIn("byesu-anthropic/claude-opus-5-6", self.text)
        self.assertIn("cache_prefix_files", self.text)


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


class TestBundledSkillsContract(unittest.TestCase):
    SKILLS = (
        ("divergence-sweep", ("## When to use", "## Procedure", "## Anti-patterns")),
        ("model-council", ("## Prerequisites & Fail-Closed Degradation", "## When NOT to use", "## Core Procedure", "## Anti-Rationalizations")),
        ("prior-art-and-fail-closed", ("## When to use", "## When NOT to use", "WRAP_THIN", "## Anti-Rationalizations")),
    )

    def test_all_bundled_skills_follow_2027_contract(self) -> None:
        for name, required_markers in self.SKILLS:
            path = os.path.join(REPO_ROOT, "skills", name, "SKILL.md")
            self.assertTrue(os.path.isfile(path), f"Missing {path}")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            self.assertTrue(text.startswith("---\n"), name)
            self.assertIn(f"name: {name}", text)
            self.assertIn("description:", text)
            self.assertLess(len(text.splitlines()), 120, f"{name} exceeded concise budget")
            for marker in required_markers:
                self.assertIn(marker, text, f"{name} missing {marker}")


if __name__ == "__main__":
    unittest.main()
