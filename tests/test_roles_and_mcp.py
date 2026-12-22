"""Synthetic unit tests for Layer 3 abstract roles (sync-roles.py) and MCP role/max_tokens handling."""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS_DIR, filename))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


sync_roles = _load("sync_roles", "sync-roles.py")
mcp_server = _load("bifrost_mcp_server", "bifrost-mcp-server.py")


class TestRolesSync(unittest.TestCase):
    def test_upsert_preserves_existing_toml_and_produces_valid_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            roles_path = root / "roles.json"
            roles_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "roles": {
                            "worker": {"model": "prov-a/fast-1", "family": "fam-a", "reasoning_effort": "medium"},
                            "critic": {"model": "prov-b/logic-1", "family": "fam-b", "reasoning_effort": "high"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            roles = sync_roles.load_roles(roles_path)
            self.assertEqual(sync_roles.check_family_diversity(roles), [])

            existing = 'model = "prov-a/default"\n\n[model_providers.bifrost]\nbase_url = "http://127.0.0.1:8088/openai/v1"\n'
            updated = sync_roles.upsert_block(existing, sync_roles.render_toml_block(roles))
            # Idempotent on second pass
            self.assertEqual(updated, sync_roles.upsert_block(updated, sync_roles.render_toml_block(roles)))

            parsed = tomllib.loads(updated)
            self.assertEqual(parsed["model"], "prov-a/default")
            self.assertEqual(parsed["profiles"]["worker"]["model"], "prov-a/fast-1")
            self.assertEqual(parsed["profiles"]["critic"]["model_reasoning_effort"], "high")

    def test_family_diversity_warning_and_invalid_role_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            same_fam = root / "same.json"
            same_fam.write_text(
                json.dumps(
                    {
                        "roles": {
                            "worker": {"model": "p/m1", "family": "same"},
                            "critic": {"model": "p/m2", "family": "same"},
                        }
                    }
                ),
                encoding="utf-8",
            )
            roles = sync_roles.load_roles(same_fam)
            self.assertEqual(len(sync_roles.check_family_diversity(roles)), 1)

            bad_name = root / "bad.json"
            bad_name.write_text(json.dumps({"roles": {"bad.name": {"model": "p/m"}}}), encoding="utf-8")
            with self.assertRaises(SystemExit):
                sync_roles.load_roles(bad_name)


class TestMcpRolesAndAnthropicTruncation(unittest.TestCase):
    def test_resolve_role_and_default_effort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rp = Path(tmp) / "roles.json"
            rp.write_text(
                json.dumps({"roles": {"critic": {"model": "gw/qwen-max", "reasoning_effort": "medium"}}}),
                encoding="utf-8",
            )
            model, effort, used = mcp_server._resolve_target(None, "critic", None, str(rp))
            self.assertEqual((model, effort, used), ("gw/qwen-max", "medium", "critic"))
            # Mutual exclusion: model + role raises clearly
            with self.assertRaises(ValueError):
                mcp_server._resolve_target("gw/direct", "critic", "high", str(rp))
            # Corrupt roles.json surfaces parse error instead of silent empty dict
            bad_rp = Path(tmp) / "broken.json"
            bad_rp.write_text("{broken json", encoding="utf-8")
            with self.assertRaises(ValueError):
                mcp_server._resolve_target(None, "critic", None, str(bad_rp))

    def test_anthropic_default_16384_and_partial_truncation_warning(self) -> None:
        self.assertEqual(mcp_server.DEFAULT_ANTHROPIC_MAX_TOKENS, 16384)
        self.assertEqual(mcp_server._default_anthropic_max_tokens("gw-anthropic/claude-haiku-4-5"), 8192)
        self.assertEqual(mcp_server._default_anthropic_max_tokens("gw-anthropic/claude-fable-5-2"), 16384)
        fake_resp = {
            "content": [
                {"type": "thinking", "thinking": "long internal reasoning"},
                {"type": "text", "text": "Partial answer cut"},
            ],
            "stop_reason": "max_tokens",
            "usage": {"input_tokens": 500, "output_tokens": 2500},
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=fake_resp) as m_http:
            text, footer = mcp_server._call_anthropic("gw-anthropic/claude-fable-5-2", [{"role": "user", "content": "hi"}], None, None, None, 30)
            sent_payload = m_http.call_args.kwargs["body"]
            self.assertEqual(sent_payload["max_tokens"], 16384)
            self.assertIn("Partial answer cut", text)
            self.assertIn("stop_reason='max_tokens'", text)
            self.assertIn("out=2500", footer)
        # Empty content + stop_reason=max_tokens also warns
        empty_trunc = {"content": [], "stop_reason": "max_tokens", "usage": {"input_tokens": 100, "output_tokens": 100}}
        with mock.patch.object(mcp_server, "_http_json", return_value=empty_trunc):
            text2, _ = mcp_server._call_anthropic("gw-anthropic/claude-fable-5-2", [{"role": "user", "content": "hi"}], None, 100, None, 30)
            self.assertIn("stop_reason='max_tokens'", text2)


if __name__ == "__main__":
    unittest.main()
