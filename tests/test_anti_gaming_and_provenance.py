"""Adversarial anti-gaming, transport provenance, dual-SSOT sync, and manifest tests."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str, rel: str):
    path = REPO_ROOT / rel
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestAntiGamingAndProvenance(unittest.TestCase):
    def test_inproc_sourcefileloader_tagged_distinct_from_mcp_stdio(self) -> None:
        mcp = _load_script("bifrost_mcp_prov", "scripts/bifrost-mcp-server.py")
        # Direct SourceFileLoader import MUST report transport=inproc (never impersonate mcp-stdio!)
        self.assertEqual(mcp._TRANSPORT_MODE, "inproc")
        self.assertIn("transport=inproc", mcp._build_user_agent("critic"))

        with tempfile.TemporaryDirectory() as tmp:
            qlog = Path(tmp) / "quorum-receipts.jsonl"
            with mock.patch.dict(os.environ, {"BIFROST_QUORUM_RECEIPTS_PATH": str(qlog)}):
                with mock.patch.object(mcp, "tool_ask_model", side_effect=["VERDICT: PASS", "VERDICT: PASS"]):
                    out = mcp.tool_compare_models({
                        "models": ["prov/m1", "prov/m2"],
                        "prompt": "review this",
                    })
            self.assertIn("transport=inproc", out)
            self.assertIn("receipt_id=q_", out)
            lines = [json.loads(ln) for ln in qlog.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["transport"], "inproc")
            self.assertTrue(lines[0]["quorum_met"])
            self.assertTrue(lines[0]["receipt_id"].startswith("q_"))
            # Must never persist raw prompt text in receipts log
            self.assertNotIn("review this", qlog.read_text(encoding="utf-8"))

    def test_large_prompt_without_cache_prefix_emits_cache_hint(self) -> None:
        mcp = _load_script("bifrost_mcp_hint", "scripts/bifrost-mcp-server.py")
        big_prompt = "A" * 17000
        with tempfile.TemporaryDirectory() as tmp:
            qlog = Path(tmp) / "q.jsonl"
            with mock.patch.dict(os.environ, {"BIFROST_QUORUM_RECEIPTS_PATH": str(qlog)}):
                with mock.patch.object(mcp, "tool_ask_model", side_effect=["ok1", "ok2"]):
                    out_no_prefix = mcp.tool_compare_models({
                        "models": ["p/a", "p/b"],
                        "prompt": big_prompt,
                    })
                    out_with_prefix = mcp.tool_compare_models({
                        "models": ["p/a", "p/b"],
                        "prompt": big_prompt,
                        "cache_prefix": "static context",
                    })
            self.assertIn("[cache-hint:", out_no_prefix)
            self.assertNotIn("[cache-hint:", out_with_prefix)

    def test_doctor_flags_transport_inproc_bypass_in_logs_db(self) -> None:
        doc = _load_script("bifrost_doctor_prov", "scripts/doctor.py")
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "logs.db"
            con = sqlite3.connect(str(db))
            con.execute(
                "CREATE TABLE logs (timestamp TEXT, provider TEXT, model TEXT, status TEXT, stop_reason TEXT, "
                "latency REAL, prompt_tokens INT, cached_read_tokens INT, cost REAL, user_agent TEXT)"
            )
            con.execute(
                "INSERT INTO logs VALUES (datetime('now'), 'jetapi', 'qwen4-max', 'success', 'stop', "
                "12000.0, 5000, 0, 0.01, 'bifrost-mcp/1.10.0 role=critic transport=inproc')"
            )
            con.commit()
            con.close()
            slo = doc.evaluate_slo_window(str(db), hours=2)
            self.assertEqual(slo["inproc_calls"], 1)
            self.assertTrue(any("transport=inproc" in b for b in slo["breaches"]))

    def test_sync_ai_policy_syncs_and_checks_both_policy_and_guardrail(self) -> None:
        sp = _load_script("sync_ai_policy_mod", "scripts/sync-ai-policy.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pol = root / "ai-providers-policy.md"
            grd = root / "skills-guardrail.md"
            pol.write_text("# Policy\nUse bifrost-models.\n", encoding="utf-8")
            grd.write_text("# Guardrail\nNo self-attested PASS.\n", encoding="utf-8")

            agy_pol = root / "agy" / "bifrost-providers.md"
            agy_grd = root / "agy" / "skills-guardrail.md"
            codex_md = root / "codex" / "AGENTS.md"
            claude_md = root / "claude" / "CLAUDE.md"
            qwen_md = root / "qwen" / "QWEN.md"

            # Before sync: check fails with drift on all targets
            rc_pre, _, drifted = sp.sync_policies(
                policy_ssot=str(pol),
                guardrail_ssot=str(grd),
                agy_rule_path=str(agy_pol),
                agy_guardrail_path=str(agy_grd),
                codex_agents_path=str(codex_md),
                claude_md_path=str(claude_md),
                extra_md_targets=[str(qwen_md)],
                check=True,
            )
            self.assertEqual(rc_pre, 1)
            self.assertGreaterEqual(len(drifted), 5)

            # Sync both SSOTs
            rc_sync, synced, _ = sp.sync_policies(
                policy_ssot=str(pol),
                guardrail_ssot=str(grd),
                agy_rule_path=str(agy_pol),
                agy_guardrail_path=str(agy_grd),
                codex_agents_path=str(codex_md),
                claude_md_path=str(claude_md),
                extra_md_targets=[str(qwen_md)],
                check=False,
            )
            self.assertEqual(rc_sync, 0)
            self.assertEqual(len(synced), 5)

            # Post-sync check returns 0
            rc_ok, _, drifted_ok = sp.sync_policies(
                policy_ssot=str(pol),
                guardrail_ssot=str(grd),
                agy_rule_path=str(agy_pol),
                agy_guardrail_path=str(agy_grd),
                codex_agents_path=str(codex_md),
                claude_md_path=str(claude_md),
                extra_md_targets=[str(qwen_md)],
                check=True,
            )
            self.assertEqual(rc_ok, 0)
            self.assertEqual(drifted_ok, [])

            # Mutating ONLY the guardrail triggers drift immediately!
            grd.write_text("# Guardrail v2\nUpdated rule.\n", encoding="utf-8")
            rc_drift, _, drifted2 = sp.sync_policies(
                policy_ssot=str(pol),
                guardrail_ssot=str(grd),
                agy_rule_path=str(agy_pol),
                agy_guardrail_path=str(agy_grd),
                codex_agents_path=str(codex_md),
                claude_md_path=str(claude_md),
                extra_md_targets=[str(qwen_md)],
                check=True,
            )
            self.assertEqual(rc_drift, 1)
            self.assertTrue(any("skills-guardrail.md" in d for d in drifted2))
            self.assertTrue(any("(guardrail)" in d for d in drifted2))

    def test_clients_manifest_and_eval_yamls_valid(self) -> None:
        manifest = json.loads((REPO_ROOT / "presets" / "clients.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("schema_version"), 1)
        self.assertEqual(
            set(manifest["clients"].keys()),
            {"antigravity", "codex", "claude-code", "qwen-code", "gigacode"},
        )
        yamls = list((REPO_ROOT / "examples" / "evals").rglob("*.yaml"))
        self.assertGreaterEqual(len(yamls), 4)
        try:
            import yaml  # type: ignore[import-untyped]
        except ImportError:
            yaml = None
        for yp in yamls:
            txt = yp.read_text(encoding="utf-8").strip()
            self.assertTrue(txt and ":" in txt, f"Empty/invalid YAML: {yp}")
            if yaml is not None:
                parsed = yaml.safe_load(txt)
                self.assertIsInstance(parsed, (dict, list), f"YAML did not parse to dict/list: {yp}")
                self.assertTrue(parsed, f"Empty parsed YAML: {yp}")

    def test_x_bf_transport_header_emitted_across_protocols(self) -> None:
        mcp = _load_script("bifrost_mcp_hdrs", "scripts/bifrost-mcp-server.py")
        seen_headers: list[dict[str, str]] = []

        def fake_http(method, url, body=None, headers=None, **kwargs):
            seen_headers.append(dict(headers or {}))
            if "/anthropic/" in url:
                return {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "usage": {"input_tokens": 5, "output_tokens": 2}}
            if "/chat/completions" in url:
                return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
            return {"output_text": "ok", "status": "completed", "usage": {"input_tokens": 5, "output_tokens": 2}}

        with mock.patch.object(mcp, "_http_json", side_effect=fake_http):
            mcp._call_anthropic("quanteex-anthropic/claude-opus-5-6", [{"role": "user", "content": "hi"}], None, 1024, None, 30, role_tag="editor")
            mcp._call_chat("quanteex-chat/qwen4-max", [{"role": "user", "content": "hi"}], None, None, None, None, 30, role_tag="critic")
            mcp._call_responses("codex-sale/gpt-6.3-astra", "hi", [{"role": "user", "content": "hi"}], None, None, None, None, 30, role_tag="architect")
        self.assertEqual(len(seen_headers), 3)
        for h in seen_headers:
            self.assertEqual(h.get("x-bf-transport"), "inproc")
            self.assertIn("transport=inproc", h.get("User-Agent", ""))

    def test_static_first_prefix_order_chat_responses_and_anthropic_auto_cache(self) -> None:
        mcp = _load_script("bifrost_mcp_cache_ord", "scripts/bifrost-mcp-server.py")
        seen_bodies: dict[str, dict] = {}

        def fake_http(method, url, body=None, headers=None, **kwargs):
            if "/anthropic/" in url:
                seen_bodies["anthropic"] = dict(body or {})
                return {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "usage": {"input_tokens": 5, "output_tokens": 2}}
            if "/chat/completions" in url:
                seen_bodies["chat"] = dict(body or {})
                return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
            seen_bodies["responses"] = dict(body or {})
            return {"output_text": "ok", "status": "completed", "usage": {"input_tokens": 5, "output_tokens": 2}}

        with mock.patch.object(mcp, "_http_json", side_effect=fake_http):
            mcp._call_chat("quanteex-chat/qwen4-max", [{"role": "user", "content": "hi"}], "DYN_SYS", None, None, None, 30, cache_prefix="STATIC_PREFIX")
            mcp._call_responses("codex-sale/gpt-6.3-astra", "hi", [{"role": "user", "content": "hi"}], "DYN_SYS", None, None, None, 30, cache_prefix="STATIC_PREFIX")
            big_sys = "S" * 4200
            mcp._call_anthropic("quanteex-anthropic/claude-opus-5-6", [{"role": "user", "content": "hi"}], big_sys, 1024, None, 30)

        chat_sys = seen_bodies["chat"]["messages"][0]["content"]
        self.assertTrue(chat_sys.startswith("STATIC_PREFIX\n\nDYN_SYS"), f"Expected static-first in chat, got: {chat_sys!r}")
        resp_inst = seen_bodies["responses"]["instructions"]
        self.assertTrue(resp_inst.startswith("STATIC_PREFIX\n\nDYN_SYS"), f"Expected static-first in responses, got: {resp_inst!r}")
        anth_sys = seen_bodies["anthropic"]["system"]
        self.assertIsInstance(anth_sys, list)
        self.assertEqual(anth_sys[0].get("cache_control"), {"type": "ephemeral"})

    def test_cache_prefix_files_and_stale_mcp_server_drift(self) -> None:
        mcp = _load_script("bifrost_mcp_files", "scripts/bifrost-mcp-server.py")
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            f1 = td / "grounding.md"
            f2 = td / "spec.md"
            f1.write_text("GROUNDING_ALPHA", encoding="utf-8")
            f2.write_text("SPEC_BETA", encoding="utf-8")
            binf = td / "bin.dat"
            binf.write_bytes(b"abc\x00def")

            with self.assertRaises(ValueError):
                mcp._load_cache_prefix_files([str(binf)])
            with self.assertRaises(FileNotFoundError):
                mcp._load_cache_prefix_files([str(td / "missing.md")])

            seen_prefixes: list[str | None] = []
            def fake_ask(args):
                seen_prefixes.append(args.get("cache_prefix"))
                return "ok"

            fake_disk = td / "fake-mcp.py"
            fake_disk.write_text('SERVER_VERSION = "9.9.9"\n', encoding="utf-8")
            receipts_file = td / "receipts.jsonl"
            with mock.patch.dict(os.environ, {"BIFROST_MCP_ON_DISK_PATH": str(fake_disk)}), \
                 mock.patch.object(mcp, "BIFROST_QUORUM_RECEIPTS_PATH", str(receipts_file)), \
                 mock.patch.object(mcp, "tool_ask_model", side_effect=fake_ask):
                out = mcp.tool_compare_models({
                    "models": ["gw/m1", "gw/m2"],
                    "prompt": "diff review",
                    "cache_prefix_files": [str(f1), str(f2), str(f1)],  # duplicate f1 deduped
                    "cache_prefix": "EXTRA_INLINE",
                })
            self.assertEqual(len(seen_prefixes), 2)
            self.assertEqual(seen_prefixes[0], seen_prefixes[1])
            self.assertIn("GROUNDING_ALPHA", seen_prefixes[0] or "")
            self.assertIn("SPEC_BETA", seen_prefixes[0] or "")
            self.assertEqual((seen_prefixes[0] or "").count("GROUNDING_ALPHA"), 1)
            self.assertTrue((seen_prefixes[0] or "").endswith("EXTRA_INLINE"))
            self.assertIn("[stale-mcp-server: running=", out)
            self.assertIn("on_disk=9.9.9", out)

    def test_receipt_v1_independence_dual_write_snippet_and_dag_boundary(self) -> None:
        import ast
        mcp = _load_script("bifrost_mcp_v112", "scripts/bifrost-mcp-server.py")
        ic = _load_script("bifrost_ic_v112", "scripts/install-clients.py")

        # 1) DAG import boundary: no script in bifrost-agent-kit imports agent_session_kit or agent_evidence_kit
        for py in sorted((REPO_ROOT / "scripts").glob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name.startswith(("agent_session_kit", "agent_evidence_kit")))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(node.module.startswith(("agent_session_kit", "agent_evidence_kit")))

        # 2) Self-describing receipt/v1 with independence + dual-write to .agent/receipts/
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            legacy_q = td / "quorum-receipts.jsonl"
            ev_dir = td / ".agent" / "receipts"
            rid = mcp._record_quorum_receipt(
                targets=["role:architect", "role:critic", "role:editor"],
                succeeded=3,
                total=3,
                min_quorum=2,
                quorum_met=True,
                status="COMPLETE",
                prompt_text="review diff",
                models_meta=[
                    {"target": "role:architect", "model": "codex-sale/gpt-6.3-astra", "provider": "codex-sale", "family": "openai", "ok": True},
                    {"target": "role:critic", "model": "jetapi/qwen4-max", "provider": "jetapi", "family": "qwen", "ok": True},
                    {"target": "role:editor", "model": "quanteex-anthropic/claude-opus-5-6", "provider": "quanteex-anthropic", "family": "anthropic", "ok": True},
                ],
                receipts_path=str(legacy_q),
                evidence_receipts_dir=str(ev_dir),
            )
            self.assertTrue(rid.startswith("q_"))
            dual_file = ev_dir / "bifrost-quorum.jsonl"
            self.assertTrue(legacy_q.is_file())
            self.assertTrue(dual_file.is_file())
            rec = json.loads(dual_file.read_text(encoding="utf-8").strip())
            self.assertEqual(rec["schema_version"], 1)
            self.assertEqual(rec["kind"], "quorum")
            self.assertEqual(rec["independence"]["families"], 3)
            self.assertEqual(rec["independence"]["providers"], 3)
            self.assertGreater(rec["independence"]["effective_n"], 2.0)

        # 3) presets/clients.json actively consumed by install-clients --emit-snippet (Zero Dead JSON)
        manifest = ic.load_client_manifest()
        self.assertIn("codex", manifest["clients"])
        snip = ic.format_mcp_snippets(["claude-code", "codex"], mcp_bin="/usr/local/bin/bifrost-mcp-server")
        self.assertIn("claude mcp add", snip)
        self.assertIn("codex mcp add", snip)


if __name__ == "__main__":
    unittest.main()
