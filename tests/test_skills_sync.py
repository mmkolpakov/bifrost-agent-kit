"""Synthetic unit tests for multi-user Agent Skills sync (scripts/ai-skills-sync.py)."""

from __future__ import annotations

import importlib.util
import os
import stat
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
_spec = importlib.util.spec_from_file_location(
    "ai_skills_sync", os.path.join(SCRIPTS_DIR, "ai-skills-sync.py")
)
ai_skills_sync = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(ai_skills_sync)


class TestMultiUserSkillsSync(unittest.TestCase):
    def _seed_pack(self, store: Path, pack: str, skills: list[str]) -> None:
        for s in skills:
            d = store / pack / "skills" / s
            d.mkdir(parents=True, exist_ok=True)
            (d / "SKILL.md").write_text(f"---\nname: {s}\ndescription: Skill {s}\n---\n", encoding="utf-8")

    def test_profiles_filtering_export_and_stale_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = root / "store"
            self._seed_pack(store, "superpowers", ["tdd", "planning"])
            self._seed_pack(store, "aris", ["proof-checker", "citation-audit", "pixel-art"])

            lock = root / "skills.lock"
            lock.write_text(
                "superpowers\tdev\thttps://example.invalid/sp.git\tdeadbeef\tskills\t*\n"
                "aris\tresearch\thttps://example.invalid/aris.git\tdeadbeef\tskills\tproof-checker,citation-audit\n",
                encoding="utf-8",
            )

            rows = ai_skills_sync.parse_lock(lock)
            catalog = ai_skills_sync.discover_skills(rows, store)
            # pixel-art is excluded by whitelist
            self.assertEqual(set(catalog.keys()), {"tdd", "planning", "proof-checker", "citation-audit"})

            # Export shared read-only store (0755/0644)
            shared = root / "shared"
            ai_skills_sync.export_shared(lock, store, shared)
            self.assertEqual(stat.S_IMODE(os.stat(shared / "skills.lock").st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(os.stat(shared / "packs").st_mode), 0o755)

            # Second user defaults to empty profile (0 skills), can opt into 1 skill
            shared_rows = ai_skills_sync.parse_lock(shared / "skills.lock")
            shared_cat = ai_skills_sync.discover_skills(shared_rows, shared / "packs")
            dad_codex = root / "dad_codex"
            (dad_codex / ".system").mkdir(parents=True)
            (dad_codex / "custom-unmanaged").mkdir(parents=True)
            (dad_codex / "custom-unmanaged" / "SKILL.md").write_text("---\nname: u\n---\n", encoding="utf-8")

            sel_empty = ai_skills_sync.selected_skills(shared_cat, {"profiles": [], "enable": [], "disable": []})
            ai_skills_sync.sync_targets(sel_empty, [dad_codex], [shared / "packs"])
            self.assertTrue((dad_codex / ".system").is_dir())
            self.assertTrue((dad_codex / "custom-unmanaged").is_dir())
            self.assertFalse((dad_codex / "tdd").exists())

            sel_one = ai_skills_sync.selected_skills(shared_cat, {"profiles": [], "enable": ["proof-checker"], "disable": []})
            ai_skills_sync.sync_targets(sel_one, [dad_codex], [shared / "packs"])
            self.assertTrue((dad_codex / "proof-checker").is_symlink())

            # Disabling prunes managed symlink cleanly without touching unmanaged dir
            sel_none = ai_skills_sync.selected_skills(shared_cat, {"profiles": [], "enable": ["proof-checker"], "disable": ["proof-checker"]})
            ai_skills_sync.sync_targets(sel_none, [dad_codex], [shared / "packs"])
            self.assertFalse((dad_codex / "proof-checker").exists())
            self.assertTrue((dad_codex / "custom-unmanaged").is_dir())

    def test_rejects_path_traversal_and_invalid_sha(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_pack = root / "bad_pack.lock"
            bad_pack.write_text("../evil\tdev\thttps://example.invalid/x.git\tdeadbeef\tskills\t*\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                ai_skills_sync.parse_lock(bad_pack)

            bad_sha = root / "bad_sha.lock"
            bad_sha.write_text("okpack\tdev\thttps://example.invalid/x.git\tnot-a-sha\tskills\t*\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                ai_skills_sync.parse_lock(bad_sha)

    def test_lock_schema_version_and_custom_profile_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok_lock = root / "ok.lock"
            ok_lock.write_text("# schema_version=1\n", encoding="utf-8")
            self.assertEqual(ai_skills_sync.parse_lock(ok_lock), [])

            future_lock = root / "future.lock"
            future_lock.write_text("# schema_version=99\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                ai_skills_sync.parse_lock(future_lock)

            store = root / "store"
            custom_doc = store / "custom" / "docs-humanizer"
            custom_doc.mkdir(parents=True)
            (custom_doc / "SKILL.md").write_text(
                "---\nname: docs-humanizer\nprofile: docs\ndescription: Strip AI prose patterns\n---\n",
                encoding="utf-8",
            )
            cat = ai_skills_sync.discover_skills([], store)
            self.assertEqual(cat["docs-humanizer"]["profile"], "docs")
            self.assertIn("Strip AI prose", cat["docs-humanizer"]["desc"])

    def test_example_skills_lock_parses_cleanly(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        rows = ai_skills_sync.parse_lock(repo_root / "presets" / "skills" / "skills.lock.example")
        packs = {r["pack"] for r in rows}
        self.assertTrue({"superpowers", "aris", "multi-agents"}.issubset(packs))


if __name__ == "__main__":
    unittest.main()
