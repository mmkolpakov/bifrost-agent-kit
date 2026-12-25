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
            # Stateless one-shot avoids paying +25% 5m cache-write surcharge by default
            mcp._call_anthropic("quanteex-anthropic/claude-opus-5-6", [{"role": "user", "content": "hi"}], big_sys, 1024, None, 30, enable_turn_cache=False)
            self.assertIsInstance(seen_bodies["anthropic"]["system"], str)
            # Stateful thread_id (`enable_turn_cache=True`) enables ephemeral cache_control on system
            mcp._call_anthropic("quanteex-anthropic/claude-opus-5-6", [{"role": "user", "content": "hi"}], big_sys, 1024, None, 30, enable_turn_cache=True)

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

    def test_replaceable_gateway_adapter_workstation_compose_and_zero_askit(self) -> None:
        import re
        mcp = _load_script("bifrost_mcp_swap", "scripts/bifrost-mcp-server.py")
        sp = _load_script("bifrost_sp_ws", "scripts/sync-ai-policy.py")

        # 1) Zero hardcoded 'askit' / 'agent-session-kit' coupling in scripts/ and presets/
        forbidden = re.compile(r"\b(askit|agent-session-kit|agent_session_kit)\b", re.IGNORECASE)
        for base_dir in (REPO_ROOT / "scripts", REPO_ROOT / "presets"):
            for p in sorted(base_dir.rglob("*")):
                if p.is_file() and p.suffix in (".py", ".md", ".json"):
                    hits = forbidden.findall(p.read_text(encoding="utf-8"))
                    self.assertEqual(hits, [], f"Sibling coupling {hits!r} found in {p.relative_to(REPO_ROOT)}")

        # 2) Real gateway swap: openai-compatible (LiteLLM / OpenRouter / vLLM) — zero Bifrost SQLite!
        seen_calls: list[tuple[str, dict]] = []
        def fake_http(method, url, body=None, headers=None, **kwargs):
            seen_calls.append((url, dict(headers or {})))
            if url.endswith("/models"):
                return {"data": [{"id": "gpt-6.3-astra"}, {"id": "qwen4-max"}]}
            return {"choices": [{"message": {"content": "swapped-ok"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            gw_cfg = td / "gateway.json"
            gw_cfg.write_text(json.dumps({"adapter": "openai-compatible", "base_url": "http://litellm.local:4000", "api_key_env": "TEST_GW_KEY"}), encoding="utf-8")
            rdir = td / "receipts"
            rdir.mkdir()
            with mock.patch.dict(os.environ, {"AGENT_GATEWAY_CONFIG": str(gw_cfg), "TEST_GW_KEY": "tok-swap-123", "AGENT_RECEIPTS_DIR": str(rdir)}, clear=False), \
                 mock.patch.object(mcp, "_http_json", side_effect=fake_http):
                os.environ.pop("GATEWAY_ADAPTER", None)
                os.environ.pop("GATEWAY_BASE_URL", None)
                os.environ.pop("GATEWAY_API_KEY", None)
                st = mcp.tool_bifrost_status({"days": 7})
                self.assertIn("Gateway (openai-compatible): OK (http://litellm.local:4000/v1/models", st)
                self.assertIn("Bifrost SQLite budget/logs skipped", st)
                res = mcp._call_chat("qwen4-max", [{"role": "user", "content": "hi"}], None, None, None, None, 30)
                self.assertEqual(res[0], "swapped-ok")
            self.assertEqual(seen_calls[0][0], "http://litellm.local:4000/v1/models")
            self.assertEqual(seen_calls[0][1].get("Authorization"), "Bearer tok-swap-123")
            self.assertEqual(seen_calls[1][0], "http://litellm.local:4000/v1/chat/completions")
            self.assertEqual(seen_calls[1][1].get("Authorization"), "Bearer tok-swap-123")

            # 3) Workstation profile composes arbitrary guardrail fragments across clients in 1 command
            pol = td / "policy.md"
            frag1 = td / "frag1.md"
            frag2 = td / "frag2.md"
            pol.write_text("# Policy\nGateway rules.\n", encoding="utf-8")
            frag1.write_text("## Core Guardrail\nRule A.\n", encoding="utf-8")
            frag2.write_text("## Evidence Fragment\nRule B.\n", encoding="utf-8")
            ws_cfg = td / "workstation.json"
            ws_cfg.write_text(json.dumps({"policy_ssot": str(pol), "guardrail_fragments": [str(frag1), str(frag2)]}), encoding="utf-8")
            agy_p, agy_g, codex_m, claude_m = td / "agy_p.md", td / "agy_g.md", td / "codex.md", td / "claude.md"
            rc, _, _ = sp.sync_policies(
                workstation_path=str(ws_cfg),
                agy_rule_path=str(agy_p), agy_guardrail_path=str(agy_g),
                codex_agents_path=str(codex_m), claude_md_path=str(claude_m),
                extra_md_targets=[], check=False,
            )
            self.assertEqual(rc, 0)
            self.assertIn("Rule A.", agy_g.read_text(encoding="utf-8"))
            self.assertIn("Rule B.", agy_g.read_text(encoding="utf-8"))
            rc_chk, _, drifted = sp.sync_policies(
                workstation_path=str(ws_cfg),
                agy_rule_path=str(agy_p), agy_guardrail_path=str(agy_g),
                codex_agents_path=str(codex_m), claude_md_path=str(claude_m),
                extra_md_targets=[], check=True,
            )
            self.assertEqual(rc_chk, 0, drifted)

            # 4) Disprover regressions:
            # 4a) Missing guardrail fragment & invalid explicit workstation fail closed
            bad_ws = td / "bad_ws.json"
            bad_ws.write_text(json.dumps({"policy_ssot": str(pol), "guardrail_fragments": [str(td / "missing.md")]}), encoding="utf-8")
            rc_missing, _, errs = sp.sync_policies(
                workstation_path=str(bad_ws), strict_workstation=True,
                agy_rule_path=str(agy_p), agy_guardrail_path=str(agy_g),
                codex_agents_path=str(codex_m), claude_md_path=str(claude_m),
                extra_md_targets=[], check=False,
            )
            self.assertEqual(rc_missing, 1)
            self.assertTrue(any("missing" in e.lower() for e in errs))
            rc_no_ws, _, errs2 = sp.sync_policies(
                workstation_path=str(td / "does_not_exist.json"), strict_workstation=True,
                agy_rule_path=str(agy_p), agy_guardrail_path=str(agy_g),
                codex_agents_path=str(codex_m), claude_md_path=str(claude_m),
                extra_md_targets=[], check=False,
            )
            self.assertEqual(rc_no_ws, 2)
            self.assertTrue(errs2)
            # Empty --workstation "" fails closed, non-list guardrail_fragments fails closed, and [] does not fall back to legacy guardrail
            rc_empty_ws, _, _ = sp.sync_policies(
                workstation_path="", strict_workstation=True,
                agy_rule_path=str(agy_p), agy_guardrail_path=str(agy_g),
                codex_agents_path=str(codex_m), claude_md_path=str(claude_m),
                extra_md_targets=[], check=False,
            )
            self.assertEqual(rc_empty_ws, 2)
            bad_type_ws = td / "bad_type_ws.json"
            bad_type_ws.write_text(json.dumps({"policy_ssot": str(pol), "guardrail_fragments": "frag1.md"}), encoding="utf-8")
            rc_bad_type, _, _ = sp.sync_policies(
                workstation_path=str(bad_type_ws), strict_workstation=True,
                agy_rule_path=str(agy_p), agy_guardrail_path=str(agy_g),
                codex_agents_path=str(codex_m), claude_md_path=str(claude_m),
                extra_md_targets=[], check=False,
            )
            self.assertEqual(rc_bad_type, 2)
            empty_frags_ws = td / "empty_frags_ws.json"
            empty_frags_ws.write_text(json.dumps({"policy_ssot": str(pol), "guardrail_fragments": []}), encoding="utf-8")
            agy_g_empty = td / "agy_g_empty.md"
            rc_ef, _, _ = sp.sync_policies(
                workstation_path=str(empty_frags_ws), strict_workstation=True,
                guardrail_ssot=str(frag1),
                agy_rule_path=str(agy_p), agy_guardrail_path=str(agy_g_empty),
                codex_agents_path=str(td / "codex_ef.md"), claude_md_path=str(td / "claude_ef.md"),
                extra_md_targets=[], check=False,
            )
            self.assertEqual(rc_ef, 0)
            self.assertFalse(agy_g_empty.exists())

            # 4b) Fresh XDG_STATE_HOME creates neutral model-council.jsonl and does NOT write ~/.cache/bifrost on openai-compatible
            fresh_home = td / "fresh_home"
            fresh_home.mkdir()
            xdg_state = td / "xdg_state"
            with mock.patch.dict(
                os.environ,
                {
                    "HOME": str(fresh_home),
                    "XDG_STATE_HOME": str(xdg_state),
                    "GATEWAY_ADAPTER": "openai-compatible",
                    "GATEWAY_BASE_URL": "https://openrouter.ai/api/v1",
                    "GATEWAY_API_KEY": "or-key-999",
                },
                clear=False,
            ):
                for k in ("AGENT_RECEIPTS_DIR", "AGENT_STATE_HOME", "BIFROST_QUORUM_RECEIPTS_PATH", "AGENT_GATEWAY_CONFIG"):
                    os.environ.pop(k, None)
                # OpenRouter / openai-compatible MUST route anthropic/* to chat (not /messages 404!)
                self.assertEqual(mcp._provider_protocol("anthropic/claude-opus-5-6"), "chat")
                rid_or = mcp._record_quorum_receipt(
                    targets=["anthropic/claude-opus-5-6"], succeeded=1, total=1, min_quorum=1,
                    quorum_met=True, status="COMPLETE", prompt_text="test",
                )
                self.assertTrue(rid_or.startswith("q_"))
                self.assertTrue((xdg_state / "agent" / "receipts" / "model-council.jsonl").is_file())
                self.assertFalse((fresh_home / ".cache" / "bifrost" / "quorum-receipts.jsonl").exists())

            # 4c) anthropic-compatible uses x-api-key + anthropic-version on /v1/models and routes to anthropic
            with mock.patch.dict(
                os.environ,
                {
                    "GATEWAY_ADAPTER": "anthropic-compatible",
                    "GATEWAY_BASE_URL": "https://api.anthropic.com",
                    "GATEWAY_API_KEY": "ant-key-123",
                },
                clear=False,
            ):
                m_url, m_hdrs, m_ad = mcp._gateway_endpoint("models")
                self.assertEqual(m_ad, "anthropic-compatible")
                self.assertEqual(m_url, "https://api.anthropic.com/v1/models")
                self.assertEqual(m_hdrs.get("x-api-key"), "ant-key-123")
                self.assertEqual(m_hdrs.get("anthropic-version"), "2023-06-01")
                self.assertNotIn("Authorization", m_hdrs)
                self.assertEqual(mcp._provider_protocol("claude-sonnet-5-6"), "anthropic")

            # 4d) workstation.json binds gateway_config, roles_path, and receipts_dir dynamically
            acfg = td / "agent_cfg"
            acfg.mkdir()
            custom_roles = td / "custom_roles.json"
            custom_roles.write_text(json.dumps({"schema_version": 1, "roles": {"critic": {"model": "openrouter/gpt-6.3"}}}), encoding="utf-8")
            ws_rdir = td / "ws_receipts"
            (acfg / "workstation.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "gateway_config": str(gw_cfg),
                    "roles_path": str(custom_roles),
                    "receipts_dir": str(ws_rdir),
                }),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"AGENT_CONFIG_HOME": str(acfg), "TEST_GW_KEY": "tok-ws"}, clear=False):
                for k in ("AGENT_GATEWAY_CONFIG", "AGENT_ROLES_PATH", "BIFROST_ROLES_PATH", "AGENT_RECEIPTS_DIR", "GATEWAY_ADAPTER", "GATEWAY_BASE_URL", "GATEWAY_API_KEY"):
                    os.environ.pop(k, None)
                ad, bu, ak = mcp._resolve_gateway()
                self.assertEqual((ad, bu, ak), ("openai-compatible", "http://litellm.local:4000", "tok-ws"))
                self.assertEqual(mcp._resolve_roles_path(), str(custom_roles))
                self.assertIn("critic", mcp._load_roles())
                mcp._record_quorum_receipt(
                    targets=["critic"], succeeded=1, total=1, min_quorum=1,
                    quorum_met=True, status="COMPLETE", prompt_text="ws-bind",
                )
                self.assertTrue((ws_rdir / "model-council.jsonl").is_file())

    def test_v114_prefix_portability_oauth_broker_catalog_and_leak_gate(self) -> None:
        import base64
        import threading
        import time
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from typing import Any

        mcp = _load_script("bifrost_mcp_v114", "scripts/bifrost-mcp-server.py")
        cat = _load_script("sync_cat_v114", "scripts/sync-codex-catalog.py")
        brk = _load_script("oauth_broker_v114", "scripts/oauth-token-broker.py")
        inst = _load_script("install_clients_v114", "scripts/install-clients.py")

        # 1) sync-codex-catalog generic upgrades (default neutral + opt-in flags + capabilities.modalities)
        raw_models = [
            {
                "id": "demo/model-large",
                "context_window": 262144,
                "capabilities": {"modalities": ["text", "image"]},
            },
            {
                "id": "demo/model-small",
                "context_window": 16000,
            },
        ]
        entries_def, _ = cat.build_catalog_entries(raw_models, {"entries": {}})
        by_slug = {e["slug"]: e for e in entries_def}
        self.assertEqual(by_slug["demo/model-large"]["input_modalities"], ["text", "image"])
        self.assertNotIn("auto_compact_token_limit", by_slug["demo/model-large"])
        self.assertNotIn("tool_mode", by_slug["demo/model-large"])
        self.assertEqual(by_slug["demo/model-large"]["experimental_supported_tools"], [])

        entries_opt, _ = cat.build_catalog_entries(
            raw_models,
            {"entries": {}},
            effective_context_percent=88,
            auto_compact_token_limit=0,
            tool_mode="code_mode_only",
            experimental_supported_tools=["multi_agent_v2_in_code_mode"],
        )
        by_slug_opt = {e["slug"]: e for e in entries_opt}
        self.assertEqual(by_slug_opt["demo/model-large"]["effective_context_window_percent"], 88)
        self.assertEqual(by_slug_opt["demo/model-large"]["auto_compact_token_limit"], int(262144 * 85 // 100))
        # Small cw <= 33000 falls back cleanly to 85% instead of negative headroom
        self.assertEqual(by_slug_opt["demo/model-small"]["auto_compact_token_limit"], int(16000 * 85 // 100))
        self.assertEqual(by_slug_opt["demo/model-large"]["tool_mode"], "code_mode_only")
        self.assertEqual(
            by_slug_opt["demo/model-large"]["experimental_supported_tools"],
            ["multi_agent_v2_in_code_mode"],
        )

        # 2) oauth-token-broker: refuses non-loopback host, handles RqUID + expires_at(ms), and token-file JWT exp
        self.assertEqual(brk.main(["--host", "0.0.0.0", "--config", "/nonexistent.json"]), 2)

        seen_headers: dict[str, str] = {}
        seen_body: list[str] = []

        class _MockOAuth(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                seen_body.append(self.rfile.read(n).decode("utf-8"))
                seen_headers["rquid"] = str(self.headers.get("RqUID") or "")
                seen_headers["auth"] = str(self.headers.get("Authorization") or "")
                exp_ms = int((time.time() + 1800) * 1000)
                raw = json.dumps({"access_token": "tok_mock_live", "expires_at": exp_ms}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), _MockOAuth)
        up_port = upstream.server_address[1]
        up_t = threading.Thread(target=upstream.serve_forever, daemon=True)
        up_t.start()
        try:
            with mock.patch.dict(os.environ, {"TEST_BASIC_AUTH": "dXNlcjpwYXNz"}, clear=False):
                broker = brk.TokenBroker({
                    "mode": "oauth-client",
                    "token_url": f"http://127.0.0.1:{up_port}/api/v2/oauth",
                    "basic_auth_env": "TEST_BASIC_AUTH",
                    "rquid_header": "RqUID",
                    "scope": "DEMO_SCOPE",
                    "bypass_proxy": True,
                })
                broker_srv = ThreadingHTTPServer(("127.0.0.1", 0), brk.make_handler(broker))
                b_port = broker_srv.server_address[1]
                b_t = threading.Thread(target=broker_srv.serve_forever, daemon=True)
                b_t.start()
                try:
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    req = urllib.request.Request(f"http://127.0.0.1:{b_port}/token", data=b"grant_type=client_credentials", method="POST")
                    with opener.open(req, timeout=5) as resp:
                        tok_json = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(tok_json["access_token"], "tok_mock_live")
                    self.assertEqual(tok_json["token_type"], "Bearer")
                    self.assertGreater(tok_json["expires_in"], 1700)
                    self.assertEqual(seen_headers["auth"], "Basic dXNlcjpwYXNz")
                    self.assertEqual(len(seen_headers["rquid"]), 36)
                    self.assertIn("scope=DEMO_SCOPE", seen_body[0])
                finally:
                    broker_srv.shutdown()
                    broker_srv.server_close()
        finally:
            upstream.shutdown()
            upstream.server_close()

        # 2b) token-file mode decodes JWT exp claim via stdlib
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            now = float(int(time.time()))
            jwt_hdr = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode("ascii")
            jwt_pay = base64.urlsafe_b64encode(
                json.dumps({"sub": "demo", "exp": int(now + 600)}).encode("utf-8")
            ).rstrip(b"=").decode("ascii")
            fake_jwt = f"{jwt_hdr}.{jwt_pay}.sig"
            tf = td / "tok.json"
            tf.write_text(json.dumps({"access_token": fake_jwt}), encoding="utf-8")
            fb = brk.TokenBroker({"mode": "token-file", "token_file": str(tf)})
            res = fb.get_token(now_ts=now)
            self.assertEqual(res["access_token"], fake_jwt)
            self.assertEqual(res["expires_in"], 600)

            # 3) PREFIX bin resolution & gateway.json ca_cert_file
            with mock.patch.dict(os.environ, {"PREFIX": str(td / "work_pref")}, clear=False):
                for k in ("BIFROST_BIN_DIR", "AGENT_BIN_DIR", "BIFROST_PREFIX"):
                    os.environ.pop(k, None)
                self.assertEqual(
                    inst._default_mcp_bin(),
                    os.path.abspath(str(td / "work_pref" / "bin" / "bifrost-mcp-server")),
                )

            gw_ca = td / "gw_ca.json"
            gw_ca.write_text(
                json.dumps({"schema_version": 1, "adapter": "openai-compatible", "base_url": "https://127.0.0.1:8443", "ca_cert_file": str(td / "missing-ca.pem")}),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"AGENT_GATEWAY_CONFIG": str(gw_ca)}, clear=False):
                os.environ.pop("GATEWAY_CA_CERT_FILE", None)
                self.assertEqual(mcp._resolve_gateway_ca_cert(), str(td / "missing-ca.pem"))
                with self.assertRaises(mcp.BifrostUpstreamError) as cm:
                    mcp._get_http_opener()
                self.assertEqual(cm.exception.error_code, "tls_ca_missing")

        # 4) Public repo corporate-overlay leakage gate & live-verified OAuth provider schema invariants
        for tmpl_name, expected_base in (
            ("oauth-loopback-broker.example.json", "https://api.vendor.example"),
            ("gigachat-public-api.example.json", "https://api.giga.chat"),
        ):
            tdata = json.loads((REPO_ROOT / "examples" / "providers" / tmpl_name).read_text(encoding="utf-8"))
            prov_obj = next(iter(tdata["providers"].values()))
            self.assertEqual(prov_obj["network_config"]["base_url"], expected_base)
            self.assertFalse(prov_obj["network_config"]["base_url"].endswith("/v1"))
            for kobj in prov_obj["keys"]:
                self.assertNotIn("use_oauth", kobj)
                self.assertIn("oauth_key_config", kobj)

        forbidden_tokens = (
            "sbrf" + ".ru",
            "nexus-ci." + "delta",
            "_XAUTH_" + "PACKED",
            "gigacode." + "sberbank",
        )
        for p in REPO_ROOT.rglob("*"):
            if not p.is_file() or ".git" in p.parts or "__pycache__" in p.parts:
                continue
            if p.name == "test_anti_gaming_and_provenance.py":
                continue
            txt = p.read_text(encoding="utf-8", errors="ignore")
            for tok in forbidden_tokens:
                self.assertNotIn(tok, txt, f"Corporate overlay token {tok!r} leaked into public file {p}")


if __name__ == "__main__":
    unittest.main()
