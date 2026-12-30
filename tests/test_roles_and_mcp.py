"""Synthetic unit tests for Layer 3 abstract roles (sync-roles.py) and MCP role/max_tokens handling."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import tempfile
import time
try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None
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
# Never touch host ~/.cache/bifrost/health.json during unit tests unless explicitly patched.
mcp_server.BIFROST_HEALTH_PATH = ""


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

            if tomllib is not None:
                parsed = tomllib.loads(updated)
                self.assertEqual(parsed["model"], "prov-a/default")
                self.assertEqual(parsed["profiles"]["worker"]["model"], "prov-a/fast-1")
                self.assertEqual(parsed["profiles"]["critic"]["model_reasoning_effort"], "high")
            else:
                self.assertIn('model = "prov-a/default"', updated)
                self.assertIn("[profiles.worker]", updated)
                self.assertIn('model = "prov-a/fast-1"', updated)
                self.assertIn('model_reasoning_effort = "high"', updated)

            # Codex 0.178+ standalone <role>.config.toml sync + legacy inline block stripping
            cleaned = sync_roles.strip_legacy_block(updated)
            self.assertNotIn("[profiles.worker]", cleaned)
            self.assertIn('model = "prov-a/default"', cleaned)

            dirty, changes = sync_roles.sync_profile_files(roles, root)
            self.assertTrue(dirty)
            self.assertEqual(len(changes), 2)
            worker_text = (root / "worker.config.toml").read_text(encoding="utf-8")
            if tomllib is not None:
                worker_cfg = tomllib.loads(worker_text)
                self.assertEqual(worker_cfg["model"], "prov-a/fast-1")
            else:
                self.assertIn('model = "prov-a/fast-1"', worker_text)
            # Idempotent on second pass
            dirty2, _ = sync_roles.sync_profile_files(roles, root)
            self.assertFalse(dirty2)
            # Pruning removed role cleans its managed file
            roles.pop("critic")
            dirty3, _ = sync_roles.sync_profile_files(roles, root)
            self.assertTrue(dirty3)
            self.assertFalse((root / "critic.config.toml").exists())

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

            for bad_payload in (
                {"roles": {"bad.name": {"model": "p/m"}}},
                {"roles": {"worker\n": {"model": "p/m"}}},
                {"roles": {"worker": {"model": 123}}},
                {"roles": {"worker": {"model": "p/m", "family": ["not-a-str"]}}},
            ):
                bad_name = root / "bad.json"
                bad_name.write_text(json.dumps(bad_payload), encoding="utf-8")
                with self.assertRaises(SystemExit, msg=f"Should reject {bad_payload}"):
                    sync_roles.load_roles(bad_name)

    def test_headless_resolve_role_and_schema_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rp = root / "roles.json"
            rp.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "roles": {
                            "critic": {
                                "model": "gw/qwen4-max",
                                "family": "qwen",
                                "reasoning_effort": "low",
                                "fallback_models": ["gw-backup/qwen4-ultra"],
                                "extensions": {"org.example": {"team": "core"}},
                                "purpose": "review",
                            },
                            "editor": {"model": "gw-anthropic/claude-opus-5-5", "family": "anthropic", "reasoning_effort": "high", "purpose": "edit"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            roles = sync_roles.load_roles(rp)
            c_out = sync_roles.resolve_role_payload(roles, "critic", gateway_url="http://127.0.0.1:8088")
            self.assertEqual(c_out["schema_version"], 1)
            self.assertEqual(c_out["protocol"], "openai_responses")
            self.assertEqual(c_out["base_url"], "http://127.0.0.1:8088/openai/v1")
            self.assertEqual(c_out["fallback_models"], ["gw-backup/qwen4-ultra"])
            self.assertEqual(c_out["extensions"], {"org.example": {"team": "core"}})

            # Zero Dead JSON: unknown core fields and invalid fallback_models/extensions must fail loudly
            for bad_field in (
                {"dead_unused_flag": True},
                {"tier": "dedicated"},
                {"fallback_models": "not-a-list"},
                {"fallback_models": ["p/m"]},  # duplicates primary model
                {"extensions": ["not-a-dict"]},
            ):
                bad_ep = root / "bad_ep.json"
                bad_ep.write_text(json.dumps({"roles": {"a": {"model": "p/m", **bad_field}}}), encoding="utf-8")
                with self.assertRaises(SystemExit):
                    sync_roles.load_roles(bad_ep)

            e_out = sync_roles.resolve_role_payload(roles, "editor", gateway_url="http://127.0.0.1:8088")
            self.assertEqual(e_out["protocol"], "anthropic_messages")
            self.assertEqual(e_out["base_url"], "http://127.0.0.1:8088/anthropic")

            self.assertEqual(sync_roles._parse_role_stdin('{"role": "critic"}\n'), "critic")
            self.assertEqual(sync_roles._parse_role_stdin("editor\n"), "editor")
            with self.assertRaises(KeyError):
                sync_roles.resolve_role_payload(roles, "missing")

            future_rp = root / "future.json"
            future_rp.write_text(json.dumps({"schema_version": 99, "roles": {"a": {"model": "p/m"}}}), encoding="utf-8")
            with self.assertRaises(SystemExit):
                sync_roles.load_roles(future_rp)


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

    def test_anthropic_defaults_effort_forwarding_and_partial_truncation_warning(self) -> None:
        self.assertEqual(mcp_server.DEFAULT_ANTHROPIC_MAX_TOKENS, 32768)
        self.assertEqual(mcp_server.DEFAULT_ANTHROPIC_HIGH_MAX_TOKENS, 49152)
        self.assertEqual(mcp_server.DEFAULT_TIMEOUT_S, 300)
        self.assertEqual(mcp_server._default_anthropic_max_tokens("gw-anthropic/claude-3-5-haiku", "high"), 8192)
        self.assertEqual(mcp_server._default_anthropic_max_tokens("gw-anthropic/claude-fable-5-2", "medium"), 32768)
        self.assertEqual(mcp_server._default_anthropic_max_tokens("gw-anthropic/claude-opus-5-6", "high"), 49152)
        self.assertIsNone(mcp_server._anthropic_effort("gw-anthropic/claude-3-5-haiku", "high"))
        self.assertIsNone(mcp_server._anthropic_effort("gw-anthropic/claude-opus-5-6", "none"))
        self.assertEqual(mcp_server._anthropic_effort("gw-anthropic/claude-opus-5-6", "minimal"), "low")
        self.assertEqual(mcp_server._anthropic_effort("gw-anthropic/claude-opus-5-6", "medium"), "medium")
        self.assertEqual(mcp_server._anthropic_effort("gw-anthropic/claude-opus-5-6", "xhigh"), "high")
        self.assertEqual(mcp_server._anthropic_effort("gw-anthropic/claude-opus-5-6", "max"), "max")
        fake_resp = {
            "content": [
                {"type": "thinking", "thinking": "long internal reasoning"},
                {"type": "text", "text": "Partial answer cut"},
            ],
            "stop_reason": "max_tokens",
            "usage": {"input_tokens": 500, "output_tokens": 2500},
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=fake_resp) as m_http:
            text, footer = mcp_server._call_anthropic(
                "gw-anthropic/claude-opus-5-6",
                [{"role": "user", "content": "hi"}],
                None,
                None,
                None,
                30,
                reasoning_effort="medium",
            )
            sent_payload = m_http.call_args.kwargs["body"]
            self.assertEqual(sent_payload["max_tokens"], 32768)
            self.assertEqual(sent_payload["output_config"], {"effort": "medium"})
            self.assertIn("Partial answer cut", text)
            self.assertIn("stop_reason='max_tokens'", text)
            self.assertIn("out=2500", footer)
        # Empty content + stop_reason=max_tokens also warns and omits output_config when effort is None
        empty_trunc = {"content": [], "stop_reason": "max_tokens", "usage": {"input_tokens": 100, "output_tokens": 100}}
        with mock.patch.object(mcp_server, "_http_json", return_value=empty_trunc) as m_http2:
            text2, _ = mcp_server._call_anthropic("gw-anthropic/claude-fable-5-2", [{"role": "user", "content": "hi"}], None, 100, None, 30)
            self.assertNotIn("output_config", m_http2.call_args.kwargs["body"])
            self.assertIn("stop_reason='max_tokens'", text2)

    def test_concurrent_tools_call_dispatch_and_serialized_stdout(self) -> None:
        import io
        import threading
        import time

        # _parse_max_workers handles Unicode digits, non-integers, and bounds safely
        self.assertEqual(mcp_server._parse_max_workers("²"), 8)
        self.assertEqual(mcp_server._parse_max_workers("abc"), 8)
        self.assertEqual(mcp_server._parse_max_workers("1"), 2)
        self.assertEqual(mcp_server._parse_max_workers("999"), 32)
        self.assertEqual(mcp_server._parse_max_workers("6"), 6)

        # Barrier(2) deterministically proves both tools/call run concurrently (serial loop would deadlock)
        barrier = threading.Barrier(2, timeout=2.0)

        def concurrent_tool(args: dict) -> str:
            if args.get("boom"):
                raise RuntimeError("simulated tool failure")
            barrier.wait()
            return f"done:{args.get('tag')}"

        class ChunkedStdout:
            """Writes in two halves with a thread yield to expose missing stdout locking."""
            def __init__(self) -> None:
                self.parts: list[str] = []

            def write(self, s: str) -> int:
                mid = len(s) // 2
                self.parts.append(s[:mid])
                time.sleep(0.005)
                self.parts.append(s[mid:])
                return len(s)

            def flush(self) -> None:
                pass

            def getvalue(self) -> str:
                return "".join(self.parts)

        req_lines = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ask_model", "arguments": {"tag": "a"}}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "ask_model", "arguments": {"tag": "b"}}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ask_model", "arguments": {"boom": True}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "ping"}),
        ]) + "\n"
        out_buf = ChunkedStdout()
        with mock.patch.dict(mcp_server.TOOL_HANDLERS, {"ask_model": concurrent_tool}), \
             mock.patch.object(mcp_server.sys, "stdin", io.StringIO(req_lines)), \
             mock.patch.object(mcp_server.sys, "stdout", out_buf):
            rc = mcp_server.main()
        self.assertEqual(rc, 0)
        parsed = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
        by_id = {msg["id"]: msg for msg in parsed}
        self.assertEqual(set(by_id.keys()), {1, 2, 3, 4})
        self.assertEqual(by_id[1]["result"]["content"][0]["text"], "done:a")
        self.assertEqual(by_id[2]["result"]["content"][0]["text"], "done:b")
        self.assertTrue(by_id[3]["result"].get("isError"))
        self.assertIn("simulated tool failure", by_id[3]["result"]["content"][0]["text"])
        self.assertEqual(by_id[4]["result"], {})

    def test_multimodal_images_across_protocols_and_validation(self) -> None:
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "sheet.png"
            img.write_bytes(png_bytes)
            bad = Path(tmp) / "not_an_img.txt"
            bad.write_text("hello world", encoding="utf-8")

            loaded = mcp_server._load_images([str(img)])
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0][0], "image/png")

            with self.assertRaises(ValueError):
                mcp_server._load_images([str(bad)])
            with self.assertRaises(FileNotFoundError):
                mcp_server._load_images([str(Path(tmp) / "missing.png")])
            with self.assertRaises(ValueError):
                mcp_server._load_images([str(img)] * (mcp_server.MAX_IMAGES_PER_CALL + 1))

            # Anthropic image block shape
            fake_anth = {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 2}}
            with mock.patch.object(mcp_server, "_http_json", return_value=fake_anth) as m_http:
                mcp_server._call_anthropic("gw-anthropic/claude-opus-5-5", [{"role": "user", "content": "check"}], None, None, None, 30, images=loaded)
                blocks = m_http.call_args.kwargs["body"]["messages"][0]["content"]
                self.assertEqual(blocks[0]["type"], "image")
                self.assertEqual(blocks[0]["source"]["media_type"], "image/png")
                self.assertEqual(blocks[1], {"type": "text", "text": "check"})

            # OpenAI Responses input_image shape
            fake_resp = {"output_text": "ok", "usage": {"input_tokens": 10, "output_tokens": 2}}
            with mock.patch.object(mcp_server, "_http_json", return_value=fake_resp) as m_http:
                mcp_server._call_responses("gw/qwen4-max", "check", [{"role": "user", "content": "check"}], None, "low", None, None, 30, images=loaded)
                parts = m_http.call_args.kwargs["body"]["input"][0]["content"]
                self.assertEqual(parts[0], {"type": "input_text", "text": "check"})
                self.assertEqual(parts[1]["type"], "input_image")
                self.assertTrue(parts[1]["image_url"].startswith("data:image/png;base64,"))

            # OpenAI Chat image_url shape
            fake_chat = {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}
            with mock.patch.object(mcp_server, "_http_json", return_value=fake_chat) as m_http:
                mcp_server._call_chat("gw-chat/model", [{"role": "user", "content": "check"}], None, None, None, None, 30, images=loaded)
                parts = m_http.call_args.kwargs["body"]["messages"][0]["content"]
                self.assertEqual(parts[0], {"type": "text", "text": "check"})
                self.assertEqual(parts[1]["type"], "image_url")
                self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_responses_and_chat_truncation_and_reasoning_warnings(self) -> None:
        # 1. OpenAI Responses status=incomplete with max_output_tokens + reasoning exhaustion (empty visible text)
        inc_empty = {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "output": [{"type": "reasoning", "summary": []}],
            "usage": {
                "input_tokens": 1200,
                "output_tokens": 8192,
                "output_tokens_details": {"reasoning_tokens": 8192},
            },
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=inc_empty) as m_http:
            text, footer = mcp_server._call_responses(
                "gw/qwen4-max", "audit", [{"role": "user", "content": "audit"}], None, "low", 8192, None, 30
            )
            self.assertEqual(m_http.call_args.kwargs["body"]["max_output_tokens"], 8192)
            self.assertIn("WARNING: response incomplete", text)
            self.assertIn("reason='max_output_tokens'", text)
            self.assertIn("max_output_tokens=8192", text)
            self.assertIn("reasoning_tokens=8192", text)
            self.assertIn("/reasoning=8192", footer)

        # 2. OpenAI Responses status=completed but empty visible text with reasoning tokens
        silent_empty = {
            "status": "completed",
            "output": [],
            "usage": {
                "input_tokens": 500,
                "output_tokens": 12000,
                "output_tokens_details": {"reasoning_tokens": 12000},
            },
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=silent_empty) as m_http:
            text2, footer2 = mcp_server._call_responses(
                "gw/kimi-k3.1-pro", "prove", [{"role": "user", "content": "prove"}], None, "high", None, None, 30
            )
            # Omitted max_tokens must stay omitted on /responses
            self.assertNotIn("max_output_tokens", m_http.call_args.kwargs["body"])
            self.assertIn("WARNING: empty visible output", text2)
            self.assertIn("reasoning_tokens=12000", text2)
            self.assertIn("/reasoning=12000", footer2)

        # 3. OpenAI Responses partial text + incomplete preserves text and appends warning
        inc_partial = {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "output_text": "Partial proof step",
            "usage": {"input_tokens": 300, "output_tokens": 4096, "output_tokens_details": {"reasoning_tokens": 3500}},
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=inc_partial):
            text3, _ = mcp_server._call_responses(
                "gw/kimi-k3.1-pro", "prove", [{"role": "user", "content": "prove"}], None, "high", 4096, None, 30
            )
            self.assertIn("Partial proof step", text3)
            self.assertIn("WARNING: response incomplete", text3)

        # 4. OpenAI Chat finish_reason=length parity + reasoning_tokens footer
        chat_trunc = {
            "choices": [{"finish_reason": "length", "message": {"content": "Cut chat reply"}}],
            "usage": {
                "prompt_tokens": 200,
                "completion_tokens": 1024,
                "completion_tokens_details": {"reasoning_tokens": 900},
            },
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=chat_trunc):
            ctext, cfooter = mcp_server._call_chat(
                "gw-chat/model", [{"role": "user", "content": "hi"}], None, "medium", 1024, None, 30
            )
            self.assertIn("Cut chat reply", ctext)
            self.assertIn("finish_reason='length'", ctext)
            self.assertIn("reasoning_tokens=900", ctext)
            self.assertIn("/reasoning=900", cfooter)

        # 5. Normal completed response with 0 reasoning tokens stays clean (no warning, no /reasoning=0)
        ok_resp = {
            "status": "completed",
            "output_text": "All good",
            "usage": {"input_tokens": 100, "output_tokens": 20, "output_tokens_details": {"reasoning_tokens": 0}},
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=ok_resp):
            ok_text, ok_footer = mcp_server._call_responses(
                "gw/model", "hi", [{"role": "user", "content": "hi"}], None, None, None, None, 30
            )
            self.assertEqual(ok_text, "All good")
            self.assertNotIn("WARNING", ok_text)
            self.assertNotIn("/reasoning=", ok_footer)

        # 6. Malformed/non-dict usage, details, choices, and non-numeric counts never crash
        malformed_chat = {
            "choices": {"bad": True},
            "usage": {"prompt_tokens": "bad", "prompt_tokens_details": ["x"], "completion_tokens": "12", "completion_tokens_details": "bad"},
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=malformed_chat):
            m_ctext, m_cfooter = mcp_server._call_chat("gw-chat/m", [{"role": "user", "content": "hi"}], None, None, None, None, 30)
            self.assertIn("WARNING: empty visible output", m_ctext)
            self.assertIn("in=0/cached=0/out=12", m_cfooter)

        malformed_resp = {
            "status": "incomplete",
            "incomplete_details": "not-a-dict",
            "output_text": "",
            "usage": {"input_tokens": None, "input_tokens_details": "bad", "output_tokens": "bad", "output_tokens_details": ["bad"]},
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=malformed_resp):
            m_rtext, m_rfooter = mcp_server._call_responses("gw/m", "hi", [{"role": "user", "content": "hi"}], None, None, None, None, 30)
            self.assertIn("WARNING: response incomplete", m_rtext)
            self.assertIn("in=0/cached=0/out=0", m_rfooter)

    def test_sse_streaming_all_protocols_fallback_timeout_and_toggle(self) -> None:
        import io
        import socket
        import time

        class FakeStreamResp:
            def __init__(self, chunks: list[bytes | Exception], content_type: str = "text/event-stream") -> None:
                self._chunks: list[bytes | Exception] = []
                for c in chunks:
                    if isinstance(c, bytes):
                        self._chunks.extend(c.splitlines(keepends=True))
                    else:
                        self._chunks.append(c)
                self.headers = {"Content-Type": content_type}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def readline(self) -> bytes:
                if not self._chunks:
                    return b""
                item = self._chunks.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

            def read(self) -> bytes:
                out = b"".join(c for c in self._chunks if isinstance(c, bytes))
                self._chunks.clear()
                return out

        # 1. Anthropic SSE (with leading ping comment + data-only event + thinking + text + usage + stop_reason)
        anth_stream = FakeStreamResp([
            b": keepalive\n",
            b"\n",
            b'data: {"type":"message_start","message":{"usage":{"input_tokens":120,"cache_read_input_tokens":80}}}\n',
            b"\n",
            b'event: content_block_start\n',
            b'data: {"type":"content_block_start","content_block":{"type":"thinking","thinking":""}}\n',
            b"\n",
            b'event: content_block_delta\n',
            b'data: {"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"plan..."}}\n',
            b"\n",
            b'event: content_block_start\n',
            b'data: {"type":"content_block_start","content_block":{"type":"text","text":""}}\n',
            b"\n",
            b'event: content_block_delta\n',
            b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Hello "}}\n',
            b"\n",
            b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"world!"}}\n',
            b"\n",
            b'event: message_delta\n',
            b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":42}}\n',
            b"\n",
        ])
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", return_value=anth_stream):
            res = mcp_server._http_json("POST", "http://127.0.0.1:8088/anthropic/v1/messages", body={"model": "m", "stream": True}, timeout_s=30)
        self.assertEqual(res["stop_reason"], "end_turn")
        self.assertEqual(res["usage"]["input_tokens"], 120)
        self.assertEqual(res["usage"]["cache_read_input_tokens"], 80)
        self.assertEqual(res["usage"]["output_tokens"], 42)
        self.assertEqual(mcp_server._extract_text_blocks(res["content"]), "Hello world!")
        self.assertNotIn("text", res)

        # 2. OpenAI Responses SSE (deltas + completed, plus incomplete and data-only response.failed)
        resp_stream = FakeStreamResp([
            b'event: response.output_text.delta\n',
            b'data: {"type":"response.output_text.delta","delta":"Part 1 "}\n',
            b"\n",
            b'data: {"type":"response.output_text.delta","delta":"Part 2"}\n',
            b"\n",
            b'event: response.completed\n',
            b'data: {"type":"response.completed","response":{"status":"completed","usage":{"input_tokens":50,"output_tokens":10}}}\n',
            b"\n",
        ])
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", return_value=resp_stream):
            r_ok = mcp_server._http_json("POST", "http://127.0.0.1:8088/openai/v1/responses", body={"model": "m", "stream": True}, timeout_s=30)
        self.assertEqual(r_ok["status"], "completed")
        self.assertEqual(r_ok["output_text"], "Part 1 Part 2")
        self.assertEqual(r_ok["usage"]["output_tokens"], 10)

        resp_inc = FakeStreamResp([
            b'data: {"type":"response.output_text.delta","delta":"Cut"}\n\n',
            b'data: {"type":"response.incomplete","response":{"status":"incomplete","incomplete_details":{"reason":"max_output_tokens"}}}\n\n',
        ])
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", return_value=resp_inc):
            r_inc = mcp_server._http_json("POST", "http://127.0.0.1:8088/openai/v1/responses", body={"model": "m", "stream": True}, timeout_s=30)
        self.assertEqual(r_inc["status"], "incomplete")
        self.assertEqual(r_inc["output_text"], "Cut")

        resp_fail = FakeStreamResp([
            b'data: {"type":"response.failed","response":{"error":{"message":"upstream boom"}}}\n\n',
        ])
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", return_value=resp_fail):
            with self.assertRaises(RuntimeError):
                mcp_server._http_json("POST", "http://127.0.0.1:8088/openai/v1/responses", body={"model": "m", "stream": True}, timeout_s=30)

        # 3. OpenAI Chat SSE (deltas + finish_reason + trailing usage + [DONE] + data-only error)
        chat_stream = FakeStreamResp([
            b'data: {"choices":[{"delta":{"content":"Hi "},"finish_reason":null}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"there"},"finish_reason":"stop"}]}\n\n',
            b'data: {"choices":[],"usage":{"prompt_tokens":15,"completion_tokens":5}}\n\n',
            b"data: [DONE]\n\n",
        ])
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", return_value=chat_stream):
            c_ok = mcp_server._http_json("POST", "http://127.0.0.1:8088/openai/v1/chat/completions", body={"model": "m", "stream": True}, timeout_s=30)
        self.assertEqual(c_ok["choices"][0]["message"]["content"], "Hi there")
        self.assertEqual(c_ok["choices"][0]["finish_reason"], "stop")
        self.assertEqual(c_ok["usage"]["completion_tokens"], 5)

        chat_err = FakeStreamResp([b'data: {"error":{"message":"rate limit"}}\n\n'])
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", return_value=chat_err):
            with self.assertRaises(RuntimeError):
                mcp_server._http_json("POST", "http://127.0.0.1:8088/openai/v1/chat/completions", body={"model": "m", "stream": True}, timeout_s=30)

        # 4. Plain JSON fallback even when stream=True was requested
        plain_json = FakeStreamResp([b'{"status":"completed","output_text":"direct json"}'], content_type="application/json")
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", return_value=plain_json):
            p_ok = mcp_server._http_json("POST", "http://127.0.0.1:8088/openai/v1/responses", body={"model": "m", "stream": True}, timeout_s=30)
        self.assertEqual(p_ok["output_text"], "direct json")

        # 5. Mid-stream timeout returns partial output cleanly; zero-text timeout raises TimeoutError
        partial_timeout = FakeStreamResp([
            b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Partial answer"}}\n',
            socket.timeout("timed out"),
        ])
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", return_value=partial_timeout):
            t_part = mcp_server._http_json("POST", "http://127.0.0.1:8088/anthropic/v1/messages", body={"model": "m", "stream": True}, timeout_s=30)
        self.assertEqual(t_part["stop_reason"], "max_tokens")
        self.assertEqual(mcp_server._extract_text_blocks(t_part["content"]), "Partial answer")
        self.assertNotIn("text", t_part)

        empty_timeout = FakeStreamResp([socket.timeout("timed out")])
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", return_value=empty_timeout):
            with self.assertRaises(TimeoutError):
                mcp_server._http_json("POST", "http://127.0.0.1:8088/openai/v1/responses", body={"model": "m", "stream": True}, timeout_s=30)

        # 6. BIFROST_MCP_STREAM toggle (default True; 0/false/no/off disables stream key)
        for off_val in ("0", "false", "no", "off"):
            with mock.patch.dict(os.environ, {"BIFROST_MCP_STREAM": off_val}):
                self.assertFalse(mcp_server._streaming_enabled())
                with mock.patch.object(mcp_server, "_http_json", return_value={"output_text": "ok", "usage": {}}) as m_http:
                    mcp_server._call_responses("gw/m", "hi", [{"role": "user", "content": "hi"}], None, None, None, None, 30)
                    self.assertNotIn("stream", m_http.call_args.kwargs["body"])
        with mock.patch.dict(os.environ, {"BIFROST_MCP_STREAM": "1"}):
            self.assertTrue(mcp_server._streaming_enabled())
            with mock.patch.object(mcp_server, "_http_json", return_value={"choices": [{"message": {"content": "ok"}}], "usage": {}}) as m_chat:
                mcp_server._call_chat("gw-chat/m", [{"role": "user", "content": "hi"}], None, None, None, None, 30)
                self.assertTrue(m_chat.call_args.kwargs["body"].get("stream"))
                self.assertNotIn("stream_options", m_chat.call_args.kwargs["body"])

    def test_stateful_thread_id_and_anthropic_cache_prefix_breakpoints(self) -> None:
        mcp_server._THREADS.clear()
        fake_anth_1 = {
            "content": [{"type": "text", "text": "Turn 1 answer"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 100, "cache_creation_input_tokens": 12000, "cache_read_input_tokens": 0, "output_tokens": 40},
        }
        fake_anth_2 = {
            "content": [{"type": "text", "text": "Turn 2 answer"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 80, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 12000, "output_tokens": 35},
        }
        # Turn 1: pins static cache_prefix with Anthropic cache_control ephemeral breakpoint
        with mock.patch.object(mcp_server, "_http_json", return_value=fake_anth_1) as m1:
            out1 = mcp_server.tool_ask_model({
                "model": "gw-anthropic/claude-opus-5-6",
                "system": "Be terse.",
                "cache_prefix": "BIG STATIC SPEC " * 50,
                "prompt": "Question 1",
                "thread_id": "review-1",
            })
            b1 = m1.call_args.kwargs["body"]
            self.assertIsInstance(b1["system"], list)
            # F1: static cache_prefix is placed FIRST (index 0) before dynamic system prompt
            self.assertEqual(b1["system"][0]["text"], "BIG STATIC SPEC " * 50)
            self.assertEqual(b1["system"][0]["cache_control"], {"type": "ephemeral"})
            self.assertEqual(b1["system"][1]["text"], "Be terse.")
            self.assertNotIn("cache_control", b1["system"][1])
            self.assertIn("[thread=review-1 turns=1]", out1)
            self.assertIn("cache_w=12000", out1)

        # Turn 2: omits cache_prefix -> automatically reuses pinned prefix + prior history + turn cache breakpoint
        with mock.patch.object(mcp_server, "_http_json", return_value=fake_anth_2) as m2:
            out2 = mcp_server.tool_ask_model({
                "model": "gw-anthropic/claude-opus-5-6",
                "prompt": "Question 2",
                "thread_id": "review-1",
            })
            b2 = m2.call_args.kwargs["body"]
            self.assertIsInstance(b2["system"], list)
            self.assertEqual(b2["system"][0]["text"], "BIG STATIC SPEC " * 50)
            self.assertEqual(len(b2["messages"]), 3)
            # Prior assistant turn (index -2) gets ephemeral cache breakpoint
            self.assertEqual(b2["messages"][-2]["content"][0]["cache_control"], {"type": "ephemeral"})
            self.assertIn("[thread=review-1 turns=2]", out2)
            self.assertIn("cache_r=12000 (99%)", out2)

        # Changing cache_prefix on active thread without reset_thread must fail loudly
        with self.assertRaises(ValueError):
            mcp_server.tool_ask_model({
                "model": "gw-anthropic/claude-opus-5-6",
                "cache_prefix": "DIFFERENT PREFIX",
                "prompt": "Question 3",
                "thread_id": "review-1",
            })

        # reset_thread=True clears prior history and allows a fresh prefix
        with mock.patch.object(mcp_server, "_http_json", return_value=fake_anth_1) as m3:
            out3 = mcp_server.tool_ask_model({
                "model": "gw-anthropic/claude-opus-5-6",
                "cache_prefix": "FRESH PREFIX",
                "prompt": "New Q1",
                "thread_id": "review-1",
                "reset_thread": True,
            })
            self.assertEqual(len(m3.call_args.kwargs["body"]["messages"]), 1)
            self.assertIn("[thread=review-1 turns=1]", out3)

        # Invalid thread_id rejected
        with self.assertRaises(ValueError):
            mcp_server.tool_ask_model({"model": "gw/m", "prompt": "hi", "thread_id": "../bad/id"})

        # OpenAI Responses static-first prefix ordering
        fake_resp = {"status": "completed", "output_text": "ok", "usage": {"input_tokens": 500, "output_tokens": 10}}
        with mock.patch.object(mcp_server, "_http_json", return_value=fake_resp) as m4:
            mcp_server.tool_ask_model({
                "model": "gw/astra",
                "system": "SYS",
                "cache_prefix": "STATIC_PACK",
                "prompt": "Q",
            })
            self.assertEqual(m4.call_args.kwargs["body"]["instructions"], "STATIC_PACK\n\nSYS")

        # Concurrent calls on the SAME (thread_id, model) must serialize cleanly (zero lost updates)
        import concurrent.futures as cf
        import time

        seen_msg_counts: list[int] = []

        def slow_resp(_method, _url, body=None, **_kw):
            seen_msg_counts.append(len(body["messages"]))
            time.sleep(0.03)
            return {"content": [{"type": "text", "text": f"reply-{len(body['messages'])}"}], "stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 5}}

        with mock.patch.object(mcp_server, "_http_json", side_effect=slow_resp):
            with cf.ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(mcp_server.tool_ask_model, {"model": "gw-anthropic/claude-opus-5-6", "thread_id": "race-1", "prompt": "p1"})
                f2 = pool.submit(mcp_server.tool_ask_model, {"model": "gw-anthropic/claude-opus-5-6", "thread_id": "race-1", "prompt": "p2"})
                r1, r2 = f1.result(), f2.result()
        self.assertEqual(sorted(seen_msg_counts), [1, 3])
        self.assertTrue("turns=2" in r1 or "turns=2" in r2)
        mcp_server._THREADS.clear()

    def test_runtime_fallback_models_on_transient_errors_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rp = Path(tmp) / "roles.json"
            rp.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "roles": {
                            "critic": {
                                "model": "gw/primary-critic",
                                "fallback_models": ["gw-backup/backup-critic"],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            seen_models: list[str] = []

            def fail_525_then_ok(_method, _url, body=None, **_kw):
                m = body["model"]
                seen_models.append(m)
                if m == "gw/primary-critic":
                    raise mcp_server.BifrostUpstreamError(
                        "HTTP 525 from http://127.0.0.1:8088/openai/v1/responses: SSL handshake failed",
                        status_code=525,
                    )
                return {"status": "completed", "output_text": "Recovered on backup", "usage": {"input_tokens": 20, "output_tokens": 5}}

            with (
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.object(mcp_server, "_http_json", side_effect=fail_525_then_ok),
                mock.patch.dict(mcp_server._BREAKER_STATE, {}, clear=True),
            ):
                out = mcp_server.tool_ask_model({"role": "critic", "prompt": "check"})
            self.assertEqual(seen_models, ["gw/primary-critic", "gw-backup/backup-critic"])
            self.assertIn("Recovered on backup", out)
            self.assertIn("[fallback: gw/primary-critic -> gw-backup/backup-critic]", out)

            # Non-transient HTTP 400 must NOT trigger fallback
            seen_400: list[str] = []

            def fail_400(_method, _url, body=None, **_kw):
                seen_400.append(body["model"])
                raise mcp_server.BifrostUpstreamError(
                    "HTTP 400 from http://127.0.0.1:8088/openai/v1/responses: invalid_request",
                    status_code=400,
                    error_code="invalid_request",
                )

            with (
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.object(mcp_server, "_http_json", side_effect=fail_400),
                mock.patch.dict(mcp_server._BREAKER_STATE, {}, clear=True),
            ):
                with self.assertRaises(mcp_server.BifrostUpstreamError):
                    mcp_server.tool_ask_model({"role": "critic", "prompt": "check"})
            self.assertEqual(seen_400, ["gw/primary-critic"])


class TestMcpObservabilityAndCircuitBreaker(unittest.TestCase):
    def test_inferred_roles_and_tools_observability_in_status(self) -> None:
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "logs.db"
            rp = root / "roles.json"
            rp.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "roles": {
                            "worker": {"model": "gw/fast-worker", "family": "fam-w"},
                            "critic": {"model": "gw/logic-critic", "family": "fam-c"},
                            "dup_a": {"model": "gw/shared-model", "family": "fam-s"},
                            "dup_b": {"model": "gw/shared-model", "family": "fam-s"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            con = sqlite3.connect(db)
            con.execute(
                "CREATE TABLE logs (provider TEXT, model TEXT, status TEXT, stop_reason TEXT, latency REAL, "
                "prompt_tokens INT, cached_read_tokens INT, completion_tokens INT, cost REAL, user_agent TEXT, "
                "tool_call_names TEXT, timestamp TEXT)"
            )
            con.executemany(
                "INSERT INTO logs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))",
                [
                    ("gw", "fast-worker", "success", "stop", 1200.0, 1000, 900, 100, 0.001, "codex_exec/0.178.0", '["exec_command", "apply_patch"]'),
                    ("gw", "fast-worker", "success", "incomplete", 2000.0, 1000, 800, 200, 0.002, "codex_exec/0.178.0", "exec_command, codegraph_explore, resolve_library_id, mcp__exa__web_search_exa"),
                    ("gw", "logic-critic", "success", "stop", 3000.0, 500, 0, 150, 0.003, "bifrost-mcp/1.4.2 role=critic", ""),
                    # Shared model mapped to 2 roles must NOT be ambiguously inferred
                    ("gw", "shared-model", "success", "stop", 1500.0, 500, 0, 50, 0.001, "codex_exec/0.178.0", "[]"),
                ],
            )
            con.commit()
            con.close()

            # Verify MCP tool_bifrost_status parity (inferred roles + top tools)
            with (
                mock.patch.object(mcp_server, "_http_json", return_value={"data": [{"id": "gw/fast-worker"}]}),
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.object(mcp_server, "BIFROST_LOGS_DB", str(db)),
                mock.patch.object(mcp_server, "BIFROST_CONFIG_DB", str(root / "missing.db")),
            ):
                status = mcp_server.tool_bifrost_status({"days": 7})
            self.assertIn("role=worker: calls=2 (0 tag/2 inf), err=0, trunc=1", status)
            self.assertIn("role=critic: calls=1 (1 tag/0 inf)", status)
            self.assertNotIn("role=dup_a", status)
            self.assertIn("Top Tools (via tool_call_names, last 7 day(s)):", status)
            self.assertIn("- exec_command: calls=2", status)
            self.assertIn("- codegraph_explore: calls=1", status)

    def test_example_configs_have_no_secrets_and_expected_defaults(self) -> None:
        import re

        repo_root = Path(__file__).resolve().parent.parent
        evals_dir = repo_root / "examples" / "evals"
        secret_re = r"sk-[A-Za-z0-9_-]{20,}|jet_[A-Za-z0-9_-]{14,}|qx_[A-Za-z0-9_-]{14,}"
        private_re = r"jetapi/|quanteex|codex-sale/|tail2efc37|disa-platform|home-infra-ux"
        for cfg_name in (
            "promptfoo.example.yaml",
            "full.example.yaml",
            "blind-audience.example.yaml",
            "blind-grounding-ab.example.yaml",
        ):
            cfg_path = evals_dir / cfg_name
            pf = cfg_path.read_text(encoding="utf-8")
            self.assertIn("http://127.0.0.1:8088/openai/v1", pf)
            self.assertIn("http://127.0.0.1:8088/anthropic", pf)
            self.assertNotRegex(pf, secret_re)
            self.assertNotRegex(pf, private_re)
            if cfg_name == "full.example.yaml":
                for role_lbl in ("architect", "critic", "worker", "scout", "editor"):
                    self.assertIn(f'label: "{role_lbl}"', pf)
            if cfg_name == "blind-audience.example.yaml":
                self.assertIn("evidence_class", pf)
            if cfg_name == "blind-grounding-ab.example.yaml":
                self.assertIn("Blind to Author != Blind to World", pf)
            refs = re.findall(r"file://([^\s'\"]+)", pf)
            self.assertGreaterEqual(len(refs), 1, f"{cfg_name} should reference modular test files")
            for rel in refs:
                ref_path = (evals_dir / rel).resolve()
                self.assertTrue(
                    ref_path.is_relative_to(evals_dir.resolve()),
                    f"Eval include escapes evals dir: {rel}",
                )
                self.assertTrue(ref_path.is_file(), f"Missing eval include: {rel}")
                body = ref_path.read_text(encoding="utf-8")
                self.assertIn("- description:", body)
                self.assertNotRegex(body, secret_re)
                self.assertNotRegex(body, private_re)
        # Validate examples/roles/roles.example.json loads cleanly under Zero Dead JSON with fallback_models
        ex_roles = sync_roles.load_roles(repo_root / "examples" / "roles" / "roles.example.json")
        self.assertEqual(len(ex_roles["critic"]["fallback_models"]), 1)
        self.assertEqual(len(ex_roles["editor"]["fallback_models"]), 1)
        guardrail = (repo_root / "presets" / "skills" / "AGENTS-skills-guardrail.md").read_text(encoding="utf-8")
        self.assertIn("Blind Consumer Matrix", guardrail)
        self.assertIn("Blind to Author", guardrail)
        self.assertIn("INSUFFICIENT_GROUNDING", guardrail)
        self.assertIn("synthetic_audience", guardrail)
        self.assertIn("OBSERVED", guardrail)
        cc = json.loads((repo_root / "clients" / "claude-code" / "settings.example.json").read_text(encoding="utf-8"))
        self.assertEqual(cc["env"].get("ENABLE_TOOL_SEARCH"), "auto")
        self.assertEqual(cc["env"].get("ANTHROPIC_BASE_URL"), "http://127.0.0.1:8088/anthropic")

    def test_thread_commits_quoted_warning_text_and_old_logs_schema(self) -> None:
        # 1) Assistant reply quoting literal '[WARNING: output truncated by proxy]' MUST still commit to thread_id,
        #    while a real server-flagged truncation footer (' | truncated]') skips commit!
        def fake_resp(model, *args, **kwargs):
            return "Log line was: [WARNING: output truncated by proxy]", "[gw/m | 10ms]"

        with mock.patch.object(mcp_server, "_call_responses", side_effect=fake_resp):
            out = mcp_server.tool_ask_model(
                {"model": "gw/m", "thread_id": "t-warn-quote", "reset_thread": True, "prompt": "quote warning"}
            )
            self.assertIn("[thread=t-warn-quote turns=1]", out)

        def fake_trunc(model, *args, **kwargs):
            return mcp_server._CallResult(
                "partial answer...\n\n[WARNING: response incomplete (status='incomplete'); raise it.]",
                "[gw/m | 10ms | in=10/cached=0/out=100 | truncated]",
                visible_text="partial answer...",
                truncated=True,
            )

        with mock.patch.object(mcp_server, "_call_responses", side_effect=fake_trunc):
            out2 = mcp_server.tool_ask_model(
                {"model": "gw/m", "thread_id": "t-warn-quote", "prompt": "next"}
            )
            # F2: truncated turns still commit to thread_id (preserving pinned context & continuity)
            self.assertIn("[thread=t-warn-quote turns=2 truncated=true]", out2)
            hist = mcp_server._THREADS[("t-warn-quote", "gw/m")]["history"]
            self.assertIn("partial answer...", hist[-1]["content"])
            self.assertIn("[TRUNCATED: output budget exhausted]", hist[-1]["content"])
            self.assertNotIn("[WARNING:", hist[-1]["content"])

    def test_f1_cache_ttl_1h_and_unwritten_diagnostic(self) -> None:
        fake_miss = {
            "content": [{"type": "text", "text": "ok"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 500, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 12},
        }
        with mock.patch.object(mcp_server, "_http_json", return_value=fake_miss) as m:
            out = mcp_server.tool_ask_model({
                "model": "gw-anthropic/claude-opus-5-6",
                "cache_prefix": "short prefix",
                "cache_ttl": "1h",
                "system": "dynamic system",
                "prompt": "hi",
            })
            body = m.call_args.kwargs["body"]
            self.assertEqual(body["system"][0]["text"], "short prefix")
            self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral", "ttl": "1h"})
            self.assertEqual(body["system"][1]["text"], "dynamic system")
            self.assertIn("cache=unwritten", out)

        with self.assertRaises(ValueError):
            mcp_server.tool_ask_model({
                "model": "gw-anthropic/claude-opus-5-6",
                "cache_ttl": "24h",
                "prompt": "hi",
            })

    def test_f3_disabled_mcp_servers_and_codex_profile_routing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rp = root / "roles.json"
            rp.write_text(
                json.dumps({
                    "schema_version": 1,
                    "roles": {
                        "worker": {
                            "model": "gw/fast-worker",
                            "family": "fam-w",
                            "reasoning_effort": "high",
                            "disabled_mcp_servers": ["exa", "chrome-devtools", "corp.internal"],
                        }
                    },
                }),
                encoding="utf-8",
            )
            roles = sync_roles.load_roles(rp)
            self.assertEqual(roles["worker"]["disabled_mcp_servers"], ["exa", "chrome-devtools", "corp.internal"])
            rendered = sync_roles.render_profile_file("worker", roles["worker"])
            self.assertIn('[mcp_servers.exa]\nenabled = false', rendered)
            self.assertIn('[mcp_servers.chrome-devtools]\nenabled = false', rendered)
            self.assertIn('[mcp_servers."corp.internal"]\nenabled = false', rendered)

            # Sync profile file and verify standalone file exists + run_codex_task stays removed
            sync_roles.sync_profile_files(roles, root)
            prof_file = root / "worker.config.toml"
            self.assertTrue(prof_file.is_file())
            self.assertIn('[mcp_servers.exa]\nenabled = false', prof_file.read_text(encoding="utf-8"))
            self.assertNotIn("run_codex_task", mcp_server.TOOL_HANDLERS)
            self.assertNotIn("run_codex_task", {t["name"] for t in mcp_server.TOOLS})

    def test_runtime_circuit_breaker_skips_degraded_primary_respects_pinning_and_all_degraded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rp = root / "roles.json"
            hp = root / "health.json"
            rp.write_text(
                json.dumps({
                    "schema_version": 1,
                    "roles": {
                        "architect": {
                            "model": "gw/primary-arch",
                            "family": "openai",
                            "fallback_models": ["gw2/backup-arch"],
                        }
                    },
                }),
                encoding="utf-8",
            )
            with (
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.object(mcp_server, "BIFROST_HEALTH_PATH", str(hp)),
                mock.patch.dict(mcp_server._BREAKER_STATE, {}, clear=True),
            ):
                # 2 consecutive transient 502s trip circuit breaker on primary
                err_502 = mcp_server.BifrostUpstreamError("HTTP 502 bad gateway", status_code=502)
                mcp_server._record_model_outcome("gw/primary-arch", ok=False, exc=err_502)
                self.assertFalse(mcp_server._is_model_degraded("gw/primary-arch"))
                mcp_server._record_model_outcome("gw/primary-arch", ok=False, exc=err_502)
                self.assertTrue(mcp_server._is_model_degraded("gw/primary-arch"))

                # New stateless call skips degraded primary and goes straight to healthy fallback
                called: list[str] = []

                def fake_resp(model, *args, **kwargs):
                    called.append(model)
                    return "backup ok", f"[{model} | 10ms]"

                with mock.patch.object(mcp_server, "_call_responses", side_effect=fake_resp):
                    out = mcp_server.tool_ask_model({"role": "architect", "prompt": "check"})
                self.assertEqual(called, ["gw2/backup-arch"])
                self.assertIn("[fallback: gw/primary-arch -> gw2/backup-arch]", out)

                # All-degraded guard: never fail closed when both primary and fallback are degraded
                err_503 = mcp_server.BifrostUpstreamError("HTTP 503 down", status_code=503)
                mcp_server._record_model_outcome("gw2/backup-arch", ok=False, exc=err_503)
                mcp_server._record_model_outcome("gw2/backup-arch", ok=False, exc=err_503)
                self.assertEqual(
                    mcp_server._order_candidates_for_call(["gw/primary-arch", "gw2/backup-arch"], pinned_primary=False),
                    ["gw/primary-arch", "gw2/backup-arch"],
                )

                # Thread-pinning guard: warm thread keeps primary first even if degraded
                self.assertEqual(
                    mcp_server._order_candidates_for_call(["gw/primary-arch", "gw2/backup-arch"], pinned_primary=True),
                    ["gw/primary-arch", "gw2/backup-arch"],
                )

                # Success clears degradation immediately (even if stale disk health.json couldn't be rewritten)
                mcp_server._record_model_outcome("gw/primary-arch", ok=True)
                self.assertFalse(mcp_server._is_model_degraded("gw/primary-arch"))
                # Simulate stale older degraded file entry after local recovery -> local recovery wins
                stale_ts = time.time() - 30.0
                hp.write_text(
                    json.dumps({
                        "schema_version": 1,
                        "entries": {
                            "gw/primary-arch": {
                                "status": "degraded",
                                "reason_class": "transient_5xx",
                                "last_checked_at": int(stale_ts),
                                "next_probe_at": int(time.time() + 120),
                            }
                        },
                    }),
                    encoding="utf-8",
                )
                self.assertFalse(mcp_server._is_model_degraded("gw/primary-arch"))

    def test_wire_sse_response_failed_502_triggers_fallback_breaker_and_typed_errors(self) -> None:
        # Exact live Bifrost SSE wire payload that previously broke substring matching (spaced JSON)
        live_sse_502 = {
            "type": "response.failed",
            "is_bifrost_error": False,
            "status_code": 502,
            "error": {"code": "upstream_error", "message": "Upstream service temporarily unavailable"},
        }
        with self.assertRaises(mcp_server.BifrostUpstreamError) as cm:
            mcp_server._assemble_sse("responses", [("response.failed", live_sse_502)])
        self.assertEqual(cm.exception.status_code, 502)
        self.assertEqual(cm.exception.error_code, "upstream_error")
        self.assertTrue(cm.exception.transient)
        self.assertTrue(mcp_server._is_transient_fallback_error(cm.exception))
        self.assertEqual(mcp_server._extract_http_status(cm.exception), 502)

        # Full 520-529 range & error_code="overloaded" are transient; unknown RuntimeError is NOT transient (0, not 503!)
        for code in (429, 500, 502, 503, 504, 520, 521, 523, 528, 529):
            e = mcp_server.BifrostUpstreamError("fail", status_code=code)
            self.assertTrue(mcp_server._is_transient_fallback_error(e), f"code {code} should be transient")
        e_ov = mcp_server.BifrostUpstreamError("overloaded", status_code=None, error_code="overloaded_error")
        self.assertTrue(mcp_server._is_transient_fallback_error(e_ov))
        self.assertEqual(mcp_server._extract_http_status(e_ov), 503)
        # Nested response.error.status_code=503 must also classify as transient
        with self.assertRaises(mcp_server.BifrostUpstreamError) as cm_nested:
            mcp_server._assemble_sse("responses", [("response.failed", {"type": "response.failed", "response": {"error": {"status_code": 503, "code": "custom_unavailable"}}})])
        self.assertEqual(cm_nested.exception.status_code, 503)
        self.assertTrue(cm_nested.exception.transient)
        # Mid-stream IncompleteRead / ConnectionResetError must wrap into transient BifrostUpstreamError
        import http.client
        with mock.patch.object(mcp_server._DIRECT_OPENER, "open", side_effect=http.client.IncompleteRead(b"partial")):
            with self.assertRaises(mcp_server.BifrostUpstreamError) as cm_stream:
                mcp_server._http_json("POST", "http://127.0.0.1:8088/openai/v1/responses", body={"model": "gw/m", "stream": True})
            self.assertTrue(cm_stream.exception.transient)
            self.assertEqual(mcp_server._extract_http_status(cm_stream.exception), 503)
        e_400 = mcp_server.BifrostUpstreamError("bad req", status_code=400, error_code="invalid_request")
        self.assertFalse(mcp_server._is_transient_fallback_error(e_400))
        e_plain = RuntimeError("unexpected local bug")
        self.assertFalse(mcp_server._is_transient_fallback_error(e_plain))
        self.assertEqual(mcp_server._extract_http_status(e_plain), 0)

        # End-to-end: SSE 502 on primary trips fallback AND increments breaker cleanly
        with tempfile.TemporaryDirectory() as tmp:
            rp = Path(tmp) / "roles.json"
            hp = Path(tmp) / "health.json"
            rp.write_text(
                json.dumps({
                    "schema_version": 1,
                    "roles": {
                        "architect": {
                            "model": "gw/primary-arch",
                            "fallback_models": ["gw2/backup-arch"],
                        }
                    },
                }),
                encoding="utf-8",
            )
            calls: list[str] = []

            def fake_http(_method, _url, body=None, **_kw):
                m = body["model"]
                calls.append(m)
                if m == "gw/primary-arch":
                    mcp_server._assemble_sse("responses", [("response.failed", live_sse_502)])
                return {"status": "completed", "output_text": "backup ok", "usage": {"input_tokens": 10, "output_tokens": 4}}

            with (
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.object(mcp_server, "BIFROST_HEALTH_PATH", str(hp)),
                mock.patch.object(mcp_server, "_http_json", side_effect=fake_http),
                mock.patch.dict(mcp_server._BREAKER_STATE, {}, clear=True),
            ):
                out1 = mcp_server.tool_ask_model({"role": "architect", "prompt": "p1"})
                out2 = mcp_server.tool_ask_model({"role": "architect", "prompt": "p2"})
                out3 = mcp_server.tool_ask_model({"role": "architect", "prompt": "p3"})
            self.assertIn("[fallback: gw/primary-arch -> gw2/backup-arch]", out1)
            self.assertIn("[fallback: gw/primary-arch -> gw2/backup-arch]", out2)
            self.assertIn("[fallback: gw/primary-arch -> gw2/backup-arch]", out3)
            # Call 3 skips primary completely after 2 consecutive SSE 502s!
            self.assertEqual(calls, ["gw/primary-arch", "gw2/backup-arch", "gw/primary-arch", "gw2/backup-arch", "gw2/backup-arch"])

    def test_role_nudge_hint_strict_roles_and_thread_id_newline_rejection(self) -> None:
        # _THREAD_ID_RE uses \A...\Z (never admits trailing newline) and rejects embedded newlines
        self.assertIsNone(mcp_server._THREAD_ID_RE.match("valid-id\n"))
        with self.assertRaises(ValueError):
            mcp_server._validate_thread_id("valid\nid")

        with tempfile.TemporaryDirectory() as tmp:
            rp = Path(tmp) / "roles.json"
            rp.write_text(
                json.dumps({
                    "schema_version": 1,
                    "roles": {
                        "editor": {
                            "model": "gw-anthropic/opus",
                            "fallback_models": ["gw2-anthropic/opus"],
                        }
                    },
                }),
                encoding="utf-8",
            )
            fake_anth = {
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }
            with (
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.object(mcp_server, "_http_json", return_value=fake_anth),
                mock.patch.dict(os.environ, {"BIFROST_MCP_STRICT_ROLES": "0"}),
            ):
                # Matching primary or fallback model appends helpful role hint without breaking ad-hoc probes
                out = mcp_server.tool_ask_model({"model": "gw2-anthropic/opus", "prompt": "hi"})
                self.assertIn("[hint: matches role=editor; pass role='editor' for auto-fallback & SLO]", out)
                # Unknown probe model gets no spurious hint
                out_probe = mcp_server.tool_ask_model({"model": "gw-anthropic/other-probe", "prompt": "hi"})
                self.assertNotIn("[hint: matches role=", out_probe)

            with (
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.dict(os.environ, {"BIFROST_MCP_STRICT_ROLES": "1"}),
            ):
                with self.assertRaises(ValueError) as cm:
                    mcp_server.tool_ask_model({"model": "gw-anthropic/opus", "prompt": "hi"})
                self.assertIn("role='editor'", str(cm.exception))

    def test_phase_level_latency_attribution_and_streaming_timing(self) -> None:
        self.assertEqual(mcp_server._format_timing(420), "420ms")
        self.assertEqual(
            mcp_server._format_timing(1500, queue_ms=20, timing={"ttfb_ms": 600, "stream_ms": 880}),
            "1500ms (ttfb=600ms stream=880ms)",
        )
        self.assertEqual(
            mcp_server._format_timing(1500, queue_ms=120, timing={"ttfb_ms": 600, "stream_ms": 0}),
            "1500ms (q=120ms ttfb=600ms)",
        )

        # SSE response populates timing['ttfb_ms'] and timing['stream_ms']
        class _FakeSSEResp:
            headers = {"Content-Type": "text/event-stream"}

            def __init__(self, lines: list[bytes]) -> None:
                self._lines = list(lines)

            def readline(self) -> bytes:
                return self._lines.pop(0) if self._lines else b""

        sse_lines = [
            b": keepalive\n",
            b"event: response.output_text.delta\n",
            b'data: {"type":"response.output_text.delta","delta":"hello"}\n',
            b"\n",
            b"event: response.completed\n",
            b'data: {"type":"response.completed","response":{"status":"completed","usage":{"input_tokens":5,"output_tokens":2}}}\n',
            b"\n",
        ]
        timing: dict[str, int] = {}
        t_start = mcp_server.time.monotonic() - 0.05
        assembled = mcp_server._read_streaming_response(
            _FakeSSEResp(sse_lines),
            "http://127.0.0.1:8088/openai/v1/responses",
            mcp_server.time.monotonic() + 10.0,
            t_start=t_start,
            timing=timing,
        )
        self.assertEqual(assembled.get("output_text"), "hello")
        self.assertIn("ttfb_ms", timing)
        self.assertIn("stream_ms", timing)
        self.assertGreaterEqual(timing["ttfb_ms"], 0)
        self.assertGreaterEqual(timing["stream_ms"], 0)

        # End-to-end footer includes ttfb= and stream= when _http_json fills timing
        def fake_http(_method, _url, body=None, **kw):
            tdict = kw.get("timing")
            if isinstance(tdict, dict):
                tdict["ttfb_ms"] = 310
                tdict["stream_ms"] = 190
            return {"status": "completed", "output_text": "timed ok", "usage": {"input_tokens": 10, "output_tokens": 4}}

        with mock.patch.object(mcp_server, "_http_json", side_effect=fake_http):
            out = mcp_server.tool_ask_model({"model": "gw/probe-m", "prompt": "hi"})
        self.assertIn("ttfb=310ms stream=190ms", out)


class TestMegaSessionTimeoutsAndQuorum(unittest.TestCase):
    def test_streaming_socket_timeout_is_data_driven_not_capped_at_120s(self) -> None:
        import time

        seen_timeouts: list[float] = []

        class _FakeSock:
            def settimeout(self, val: float) -> None:
                seen_timeouts.append(val)

        class _FakeResp:
            headers = {"Content-Type": "text/event-stream"}

            def __init__(self, lines: list[bytes]) -> None:
                self._lines = list(lines)
                self.fp = type("FP", (), {"raw": type("RAW", (), {"_sock": _FakeSock()})()})()

            def readline(self) -> bytes:
                return self._lines.pop(0) if self._lines else b""

        lines = [
            b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n',
            b"\n",
        ]
        # Default idle_timeout_s=0 -> socket timeout tracks full remaining (~295-300s), NOT 120s!
        deadline = time.monotonic() + 300.0
        out = mcp_server._read_streaming_response(
            _FakeResp(lines), "http://127.0.0.1:8088/openai/v1/chat/completions", deadline, idle_timeout_s=0.0
        )
        self.assertEqual(out["choices"][0]["message"]["content"], "ok")
        self.assertTrue(any(t > 250.0 for t in seen_timeouts), f"expected >250s timeout, got {seen_timeouts}")

        # Explicit idle_timeout_s=45.0 -> respected cleanly as data
        seen_timeouts.clear()
        out2 = mcp_server._read_streaming_response(
            _FakeResp(lines), "http://127.0.0.1:8088/openai/v1/chat/completions", time.monotonic() + 300.0, idle_timeout_s=45.0
        )
        self.assertEqual(out2["choices"][0]["message"]["content"], "ok")
        self.assertTrue(all(t <= 45.01 for t in seen_timeouts), f"expected <=45s cap, got {seen_timeouts}")

    def test_role_timeouts_validation_and_runtime_consumption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rp = Path(tmp) / "roles.json"
            rp.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "roles": {
                            "architect": {
                                "model": "gw/primary-arch",
                                "family": "fam-a",
                                "reasoning_effort": "medium",
                                "timeout_s": 420,
                                "stream_idle_timeout_s": 0,
                                "max_tokens": 36864,
                                "fallback_models": ["gw-fb/backup-arch"],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            loaded = sync_roles.load_roles(rp)
            self.assertEqual(loaded["architect"]["timeout_s"], 420)
            self.assertEqual(loaded["architect"]["stream_idle_timeout_s"], 0.0)
            self.assertEqual(loaded["architect"]["max_tokens"], 36864)

            # Invalid bool / out-of-range rejected by Zero Dead JSON validator
            bad_rp = Path(tmp) / "bad_roles.json"
            bad_rp.write_text(
                json.dumps({"schema_version": 1, "roles": {"architect": {"model": "gw/a", "timeout_s": True}}}),
                encoding="utf-8",
            )
            with self.assertRaises(SystemExit):
                sync_roles.load_roles(bad_rp)
            bad_mt = Path(tmp) / "bad_max_tok.json"
            bad_mt.write_text(
                json.dumps({"schema_version": 1, "roles": {"architect": {"model": "gw/a", "max_tokens": 100}}}),
                encoding="utf-8",
            )
            with self.assertRaises(SystemExit):
                sync_roles.load_roles(bad_mt)

            # Runtime consumes role timeout_s + max_tokens + falls back on pre-first-byte TimeoutError
            seen: list[tuple[str, int, float, int | None]] = []

            def timeout_then_ok(_method, _url, body=None, timeout_s=0, idle_timeout_s=0.0, **_kw):
                seen.append((body["model"], timeout_s, idle_timeout_s, body.get("max_output_tokens")))
                if body["model"] == "gw/primary-arch":
                    raise TimeoutError("Timed out while waiting for streamed response")
                return {"status": "completed", "output_text": "fallback ok", "usage": {"input_tokens": 10, "output_tokens": 4}}

            with (
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.object(mcp_server, "_http_json", side_effect=timeout_then_ok),
                mock.patch.dict(mcp_server._BREAKER_STATE, {}, clear=True),
            ):
                out = mcp_server.tool_ask_model({"role": "architect", "prompt": "check"})
            self.assertEqual(seen, [("gw/primary-arch", 420, 0.0, 36864), ("gw-fb/backup-arch", 420, 0.0, 36864)])
            self.assertIn("fallback ok", out)
            self.assertIn("[fallback: gw/primary-arch -> gw-fb/backup-arch]", out)

    def test_compare_models_fail_closed_quorum_signaling(self) -> None:
        # 1) All succeed -> COMPLETE, quorum_met=true
        with mock.patch.object(mcp_server, "tool_ask_model", side_effect=["ok A", "ok B"]):
            out_ok = mcp_server.tool_compare_models({"roles": ["architect", "critic"], "prompt": "review"})
        self.assertTrue(out_ok.startswith("[quorum: status=COMPLETE quorum_met=true succeeded=2/2 min_quorum=2 degraded=false receipt_id=q_"))

        # 2) One fails with default min_quorum=2 -> INCONCLUSIVE, quorum_met=false
        def one_fails(args):
            if args.get("role") == "critic":
                raise TimeoutError("upstream hung")
            return "ok A"

        with mock.patch.object(mcp_server, "tool_ask_model", side_effect=one_fails):
            out_fail = mcp_server.tool_compare_models({"roles": ["architect", "critic"], "prompt": "review"})
        self.assertTrue(
            out_fail.startswith(
                "[quorum: status=INCONCLUSIVE quorum_met=false succeeded=1/2 min_quorum=2 degraded=true failed=role:critic receipt_id=q_"
            )
        )

        # 3) 2/3 succeed with explicit min_quorum=2 -> DEGRADED, quorum_met=true
        with mock.patch.object(mcp_server, "tool_ask_model", side_effect=one_fails):
            out_deg = mcp_server.tool_compare_models(
                {"roles": ["architect", "critic", "editor"], "prompt": "review", "min_quorum": 2}
            )
        self.assertTrue(
            out_deg.startswith(
                "[quorum: status=DEGRADED quorum_met=true succeeded=2/3 min_quorum=2 degraded=true failed=role:critic receipt_id=q_"
            )
        )

        # 4) Invalid min_quorum and explicit timeout_s rejected
        with self.assertRaises(ValueError):
            mcp_server.tool_compare_models({"roles": ["architect", "critic"], "prompt": "review", "min_quorum": 3})
        with self.assertRaises(ValueError):
            mcp_server.tool_compare_models({"roles": ["architect", "critic"], "prompt": "review", "min_quorum": True})
        with self.assertRaises(ValueError):
            mcp_server.tool_ask_model({"model": "gw/a", "prompt": "hi", "timeout_s": True})
        with self.assertRaises(ValueError):
            mcp_server.tool_ask_model({"model": "gw/a", "prompt": "hi", "timeout_s": -5})
        with self.assertRaises(ValueError):
            mcp_server.tool_ask_model({"model": "gw/a", "prompt": "hi", "max_tokens": True})
        with self.assertRaises(ValueError):
            mcp_server.tool_ask_model({"model": "gw/a", "prompt": "hi", "max_tokens": 128})

    def test_post_prefill_stream_deadline_skips_cascade_fallback(self) -> None:
        self.assertTrue(issubclass(mcp_server.StreamDeadlineError, TimeoutError))
        self.assertFalse(mcp_server._is_transient_fallback_error(mcp_server.StreamDeadlineError("post-prefill")))
        self.assertTrue(mcp_server._is_transient_fallback_error(TimeoutError("pre-stream")))

        # 1) Stream accepted (message_start + thinking_delta), then hits wall-clock deadline -> StreamDeadlineError
        class _FakeAcceptedDeadlineResp:
            headers = {"Content-Type": "text/event-stream"}

            def __init__(self) -> None:
                self._lines = [
                    b"event: message_start\n",
                    b'data: {"type":"message_start","message":{"usage":{"input_tokens":50000,"cache_creation_input_tokens":44000,"output_tokens":1}}}\n',
                    b"\n",
                    b"event: content_block_delta\n",
                    b'data: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"working..."}}\n',
                    b"\n",
                ]

            def readline(self) -> bytes:
                if self._lines:
                    return self._lines.pop(0)
                raise TimeoutError("deadline reached")

        with self.assertRaises(mcp_server.StreamDeadlineError):
            mcp_server._read_streaming_response(
                _FakeAcceptedDeadlineResp(),
                "http://127.0.0.1:8088/anthropic/v1/messages",
                deadline=time.monotonic() + 0.02,
                idle_timeout_s=0,
            )

        # 2) Pre-stream timeout (zero SSE events before deadline) -> plain TimeoutError (still fallbackable)
        class _FakeEmptyDeadlineResp:
            headers = {"Content-Type": "text/event-stream"}

            def readline(self) -> bytes:
                raise TimeoutError("no response")

        with self.assertRaises(TimeoutError) as cm_empty:
            mcp_server._read_streaming_response(
                _FakeEmptyDeadlineResp(),
                "http://127.0.0.1:8088/anthropic/v1/messages",
                deadline=time.monotonic() + 0.02,
                idle_timeout_s=0,
            )
        self.assertNotIsInstance(cm_empty.exception, mcp_server.StreamDeadlineError)

        # 3) End-to-end tool_ask_model: StreamDeadlineError must NOT cascade-retry backup provider
        with tempfile.TemporaryDirectory() as tmp:
            rp = Path(tmp) / "roles.json"
            rp.write_text(
                json.dumps({
                    "schema_version": 1,
                    "roles": {
                        "editor": {
                            "model": "gw1-anthropic/claude-opus-5-6",
                            "fallback_models": ["gw2-anthropic/claude-opus-5-6"],
                        }
                    },
                }),
                encoding="utf-8",
            )
            seen: list[str] = []

            def fake_http(_method, _url, body=None, **_kw):
                seen.append(str((body or {}).get("model", "")))
                raise mcp_server.StreamDeadlineError("post-prefill deadline")

            with (
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.object(mcp_server, "_http_json", side_effect=fake_http),
            ):
                with self.assertRaises(mcp_server.StreamDeadlineError):
                    mcp_server.tool_ask_model({"role": "editor", "prompt": "huge prompt"})
            self.assertEqual(seen, ["gw1-anthropic/claude-opus-5-6"])

    def test_hard_budget_pause_observation_masking_and_event_log(self) -> None:
        import sqlite3

        # 1) Observation masking preserves recent turns & short messages, masks old bulky user observations
        big_old = "LOG LINE " * 250  # 2250 chars
        big_recent = "RECENT LOG " * 250
        history = [
            {"role": "user", "content": big_old},
            {"role": "assistant", "content": "ack 1"},
            {"role": "user", "content": "short old msg"},
            {"role": "assistant", "content": "ack 2"},
            {"role": "user", "content": big_recent},
            {"role": "assistant", "content": "ack 3"},
        ]
        masked = mcp_server._mask_prior_observations(history, enabled=True, keep_turns=1, min_chars=1200)
        self.assertTrue(masked[0]["content"].startswith("[masked observation: "))
        self.assertEqual(masked[2]["content"], "short old msg")
        self.assertEqual(masked[4]["content"], big_recent)
        # Disabled -> untouched; malformed env vars never crash
        self.assertEqual(mcp_server._mask_prior_observations(history, enabled=False), history)
        with mock.patch.dict(os.environ, {"BIFROST_MCP_OBSERVATION_MASKING": "1", "BIFROST_MCP_MASK_KEEP_TURNS": "abc", "BIFROST_MCP_MASK_MIN_CHARS": "nope"}):
            self.assertEqual(len(mcp_server._mask_prior_observations(history)), len(history))

        # 2) Hard 100% budget pause handles ISO-8601 timestamps, blocks call before HTTP, and fails closed on corrupt DB
        with tempfile.TemporaryDirectory() as tmp:
            db_p = Path(tmp) / "logs.db"
            ev_p = Path(tmp) / "events.jsonl"
            con = sqlite3.connect(str(db_p))
            con.execute("CREATE TABLE logs (timestamp TEXT, model TEXT, cost REAL, user_agent TEXT)")
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            con.execute(
                "INSERT INTO logs VALUES (?, ?, ?, ?)",
                (now_iso, None, 5.25, f"bifrost-mcp/{mcp_server.SERVER_VERSION} role=critic transport=mcp-stdio"),
            )
            # Unrelated gateway traffic (e.g. OpenChamber sessions) must NOT consume the MCP budget
            con.execute("INSERT INTO logs VALUES (?, ?, ?, ?)", (now_iso, "claude-opus-5-6", 900.0, "opencode/latest/2.7.0/cli"))
            con.commit()
            con.close()

            http_called = False

            def boom(*_a, **_kw):
                nonlocal http_called
                http_called = True
                return {}

            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "BIFROST_LOGS_DB_PATH": str(db_p),
                        "BIFROST_MCP_DAILY_BUDGET_USD": "5.0",
                        "BIFROST_MCP_EVENT_LOG": str(ev_p),
                    },
                    clear=False,
                ),
                mock.patch.object(mcp_server, "_http_json", side_effect=boom),
            ):
                with self.assertRaises(mcp_server.BudgetExceededError):
                    mcp_server.tool_ask_model({"model": "gw-anthropic/claude-opus-5-6", "prompt": "hi"})
            self.assertFalse(http_called)
            self.assertFalse(mcp_server._is_transient_fallback_error(mcp_server.BudgetExceededError("cap")))
            ev_lines = [json.loads(l) for l in ev_p.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(ev_lines[-1]["event"], "budget_paused")

            # Non-MCP gateway spend above the cap alone must NOT pause the MCP budget
            other_db = Path(tmp) / "other_clients.db"
            con = sqlite3.connect(str(other_db))
            con.execute("CREATE TABLE logs (timestamp TEXT, model TEXT, cost REAL, user_agent TEXT)")
            con.execute("INSERT INTO logs VALUES (?, ?, ?, ?)", (now_iso, "claude-opus-5-6", 900.0, "opencode/latest/2.7.0/cli"))
            con.commit()
            con.close()
            with mock.patch.dict(
                os.environ,
                {"BIFROST_LOGS_DB_PATH": str(other_db), "BIFROST_MCP_DAILY_BUDGET_USD": "5.0"},
                clear=False,
            ):
                mcp_server._check_daily_budget_guard("architect", "gw-anthropic/claude-opus-5-6")

            # $0-quota / local providers must remain callable even when paid rolling 24h spend >= cap
            with mock.patch.dict(
                os.environ,
                {"BIFROST_LOGS_DB_PATH": str(db_p), "BIFROST_MCP_DAILY_BUDGET_USD": "5.0"},
                clear=False,
            ):
                mcp_server._check_daily_budget_guard("architect", "codex-sale/gpt-6.3-astra")
                mcp_server._check_daily_budget_guard(None, "local/qwen-coder")
            with mock.patch.dict(
                os.environ,
                {
                    "BIFROST_LOGS_DB_PATH": str(db_p),
                    "BIFROST_MCP_DAILY_BUDGET_USD": "5.0",
                    "BIFROST_MCP_FREE_PROVIDERS": "",
                },
                clear=False,
            ):
                with self.assertRaises(mcp_server.BudgetExceededError):
                    mcp_server._check_daily_budget_guard("architect", "codex-sale/gpt-6.3-astra")

            # Fallback bypass regression: $0 primary failing transiently -> paid fallback MUST still be blocked by cap
            paid_called = False

            def transient_then_paid(model, *_a, **_kw):
                nonlocal paid_called
                if str(model).startswith("codex-sale/"):
                    raise TimeoutError("transient upstream timeout on codex-sale")
                paid_called = True
                return ("ok", {}, "stop")

            with (
                mock.patch.dict(
                    os.environ,
                    {"BIFROST_LOGS_DB_PATH": str(db_p), "BIFROST_MCP_DAILY_BUDGET_USD": "5.0"},
                    clear=False,
                ),
                mock.patch.object(mcp_server, "_resolve_role_fallbacks", return_value=["gw-anthropic/claude-opus-5-6"]),
                mock.patch.object(mcp_server, "_call_responses", side_effect=transient_then_paid),
                mock.patch.object(mcp_server, "_call_chat", side_effect=transient_then_paid),
                mock.patch.object(mcp_server, "_call_anthropic", side_effect=transient_then_paid),
            ):
                with self.assertRaises(mcp_server.BudgetExceededError):
                    mcp_server.tool_ask_model({"model": "codex-sale/gpt-6.3-astra", "prompt": "hi"})
            self.assertFalse(paid_called)

            # Corrupt DB must fail CLOSED (BudgetExceededError), never fail open
            bad_db = Path(tmp) / "corrupt.db"
            bad_db.write_bytes(b"not a sqlite file")
            with mock.patch.dict(
                os.environ,
                {"BIFROST_LOGS_DB_PATH": str(bad_db), "BIFROST_MCP_DAILY_BUDGET_USD": "5.0"},
                clear=False,
            ):
                with self.assertRaises(mcp_server.BudgetExceededError):
                    mcp_server.tool_ask_model({"model": "gw-anthropic/claude-opus-5-6", "prompt": "hi"})

    def test_sleep_loop_worker_wrapper_spend_delta_and_exit_code(self) -> None:
        import sqlite3
        import subprocess

        wrapper = Path(__file__).resolve().parent.parent / "examples" / "recipes" / "sleep-loop-worker.sh"
        self.assertTrue(wrapper.is_file())
        with tempfile.TemporaryDirectory() as tmp:
            db_p = Path(tmp) / "logs.db"
            spend_a = Path(tmp) / "spend_a.txt"
            spend_b = Path(tmp) / "spend_b.txt"
            spend_c = Path(tmp) / "spend_c.txt"
            con = sqlite3.connect(str(db_p))
            con.execute("CREATE TABLE logs (id TEXT, cost REAL)")
            con.execute("INSERT INTO logs VALUES ('pre', 1.5)")
            con.commit()
            con.close()

            # Case A: worker succeeds and incurs $0.375 in Bifrost logs.db
            env_a = dict(os.environ)
            env_a["BIFROST_LOGS_DB"] = str(db_p)
            env_a["TASK_SPEND_FILE"] = str(spend_a)
            env_a.pop("ASKIT_TASK_SPEND_FILE", None)
            p_a = subprocess.run(
                [
                    "bash",
                    str(wrapper),
                    "python3",
                    "-c",
                    f"import sqlite3; c=sqlite3.connect({str(db_p)!r}); c.execute(\"INSERT INTO logs VALUES ('w1', 0.375)\"); c.commit(); c.close()",
                ],
                env=env_a,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_a.returncode, 0, p_a.stderr)
            self.assertAlmostEqual(float(spend_a.read_text(encoding="utf-8").strip()), 0.375, places=6)

            # Case B: worker fails (exit 7) after incurring $0.125 -> preserves exit 7 and writes fallback spend file
            env_b = dict(os.environ)
            env_b["BIFROST_LOGS_DB"] = str(db_p)
            env_b.pop("TASK_SPEND_FILE", None)
            env_b["ASKIT_TASK_SPEND_FILE"] = str(spend_b)
            p_b = subprocess.run(
                [
                    "bash",
                    str(wrapper),
                    "python3",
                    "-c",
                    f"import sqlite3, sys; c=sqlite3.connect({str(db_p)!r}); c.execute(\"INSERT INTO logs VALUES ('w2', 0.125)\"); c.commit(); c.close(); sys.exit(7)",
                ],
                env=env_b,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_b.returncode, 7)
            self.assertAlmostEqual(float(spend_b.read_text(encoding="utf-8").strip()), 0.125, places=6)

            # Case C: missing logs.db degrades cleanly to 0.000000
            env_c = dict(os.environ)
            env_c["BIFROST_LOGS_DB"] = str(Path(tmp) / "missing.db")
            env_c["TASK_SPEND_FILE"] = str(spend_c)
            p_c = subprocess.run(["bash", str(wrapper), "true"], env=env_c, capture_output=True, text=True, check=False)
            self.assertEqual(p_c.returncode, 0)
            self.assertAlmostEqual(float(spend_c.read_text(encoding="utf-8").strip()), 0.0, places=6)

    def test_v220_lcp_prefix_splitting_singleflight_and_async_detach_poll_job(self) -> None:
        import re
        import threading

        # 1) Lossless LCP prefix splitting & drift detection
        stable = ("Section line with deterministic engineering context.\n" * 120)  # ~6,120 chars >= 4096
        tail_v1 = "DELTA_V1: first round diff\n" * 10
        tail_v2 = "DELTA_V2: second round diff with edits\n" * 10
        p1 = stable + tail_v1
        p2 = stable + tail_v2
        p_drift = "HEADER_A: " + stable
        p_drift2 = "HEADER_B: " + stable

        with mock.patch.dict(mcp_server._PREFIX_LRU, {}, clear=True):
            cc = {"type": "ephemeral"}
            b1, d1 = mcp_server._split_anthropic_cache_prefix("gw-anthropic/claude-opus-5-6", p1, cc)
            self.assertEqual(len(b1), 1)
            self.assertIsNone(d1)
            self.assertEqual("".join(b["text"] for b in b1), p1)

            b2, d2 = mcp_server._split_anthropic_cache_prefix("gw-anthropic/claude-opus-5-6", p2, cc)
            self.assertEqual(len(b2), 2)
            self.assertEqual("".join(b["text"] for b in b2), p2)  # 100% lossless byte-for-byte
            self.assertEqual(b2[0]["text"], stable)
            self.assertEqual(b2[0]["cache_control"], cc)
            self.assertEqual(b2[1]["text"], tail_v2)
            self.assertIn("[cache-lcp:", d2 or "")

            # Exact repeat stays 1 block with no drift
            b2_rep, d2_rep = mcp_server._split_anthropic_cache_prefix("gw-anthropic/claude-opus-5-6", p2, cc)
            self.assertEqual(len(b2_rep), 1)
            self.assertIsNone(d2_rep)

            # Early header mutation emits kvdiff-style cache-drift diagnostic
            mcp_server._split_anthropic_cache_prefix("gw-anthropic/claude-sonnet-5-6", p_drift, cc)
            bd, dd = mcp_server._split_anthropic_cache_prefix("gw-anthropic/claude-sonnet-5-6", p_drift2, cc)
            self.assertEqual(len(bd), 1)
            self.assertEqual("".join(b["text"] for b in bd), p_drift2)
            self.assertIn("[cache-drift: diverged@char=7]", dd or "")

        # 2) In-flight singleflight deduplication (stateless coalesces to 1 upstream call; failure propagates & cleans up)
        call_count = 0
        count_lock = threading.Lock()
        release_ev = threading.Event()
        entered_ev = threading.Event()

        def fake_sf_http(_method, _url, body=None, **_kw):
            nonlocal call_count
            with count_lock:
                call_count += 1
            entered_ev.set()
            release_ev.wait(timeout=2.0)
            return {
                "content": [{"type": "text", "text": "singleflight ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 100, "output_tokens": 10},
            }

        with (
            mock.patch.object(mcp_server, "_http_json", side_effect=fake_sf_http),
            mock.patch.dict(mcp_server._SINGLEFLIGHT, {}, clear=True),
        ):
            outs: list[str] = ["", ""]

            def _worker(idx: int) -> None:
                outs[idx] = mcp_server.tool_ask_model(
                    {"model": "gw-anthropic/claude-sonnet-5-6", "prompt": "identical concurrent prompt", "detach_after_s": 0}
                )

            t1 = threading.Thread(target=_worker, args=(0,))
            t2 = threading.Thread(target=_worker, args=(1,))
            t1.start()
            self.assertTrue(entered_ev.wait(timeout=1.0))
            t2.start()
            time.sleep(0.05)
            release_ev.set()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)
            self.assertEqual(call_count, 1)
            self.assertEqual(sum("[coalesced]" in o for o in outs), 1)
            self.assertTrue(all("singleflight ok" in o for o in outs))
            self.assertEqual(len(mcp_server._SINGLEFLIGHT), 0)

        # 3) Async detach-on-deadline & poll_job for ask_model and compare_models
        def slow_http(_method, _url, body=None, **_kw):
            m = str((body or {}).get("model") or "")
            if "slow" in m:
                time.sleep(0.14)
            if "fail" in m:
                time.sleep(0.08)
                raise RuntimeError("boom in bg")
            return {
                "content": [{"type": "text", "text": f"done:{m}"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 50, "output_tokens": 12},
            }

        with (
            mock.patch.object(mcp_server, "_http_json", side_effect=slow_http),
            mock.patch.dict(mcp_server._ASYNC_JOBS, {}, clear=True),
            mock.patch.dict(mcp_server._SINGLEFLIGHT, {}, clear=True),
        ):
            # Sync fast call does NOT leave entries in _ASYNC_JOBS
            fast_out = mcp_server.tool_ask_model(
                {"model": "gw-anthropic/fast", "prompt": "hi", "detach_after_s": 2.0}
            )
            self.assertIn("done:gw-anthropic/fast", fast_out)
            self.assertEqual(len(mcp_server._ASYNC_JOBS), 0)

            # Slow ask_model detaches at 0.03s, upstream finishes uninterrupted, poll_job collects full text
            det_out = mcp_server.tool_ask_model(
                {"model": "gw-anthropic/slow", "prompt": "deep thought", "detach_after_s": 0.03}
            )
            self.assertIn("[async-job: status=running job_id=", det_out)
            m_id = re.search(r"job_id=(j_[0-9a-f]+)", det_out)
            self.assertIsNotNone(m_id)
            jid = m_id.group(1)
            listed = mcp_server.tool_poll_job({"job_id": "list"})
            self.assertIn(jid, listed)
            final_out = mcp_server.tool_poll_job({"job_id": jid, "wait_s": 2.0})
            self.assertIn("done:gw-anthropic/slow", final_out)

            # Slow compare_models detaches as a cohesive quorum job and finishes with COMPLETE receipt
            cmp_det = mcp_server.tool_compare_models({
                "models": ["gw-anthropic/fast", "gw-anthropic/slow"],
                "prompt": "council check",
                "detach_after_s": 0.03,
            })
            self.assertIn("[async-job: status=running job_id=", cmp_det)
            m_cid = re.search(r"job_id=(j_[0-9a-f]+)", cmp_det)
            self.assertIsNotNone(m_cid)
            cmp_final = mcp_server.tool_poll_job({"job_id": m_cid.group(1), "wait_s": 2.0})
            self.assertIn("status=COMPLETE", cmp_final)
            self.assertIn("done:gw-anthropic/fast", cmp_final)
            self.assertIn("done:gw-anthropic/slow", cmp_final)

            # Failing detached job surfaces clear RuntimeError on poll_job
            fail_det = mcp_server.tool_ask_model(
                {"model": "gw-anthropic/fail", "prompt": "x", "detach_after_s": 0.02}
            )
            m_fid = re.search(r"job_id=(j_[0-9a-f]+)", fail_det)
            self.assertIsNotNone(m_fid)
            with self.assertRaises(RuntimeError) as cm_fail:
                mcp_server.tool_poll_job({"job_id": m_fid.group(1), "wait_s": 2.0})
            self.assertIn("boom in bg", str(cm_fail.exception))

            # Validation guards
            with self.assertRaises(KeyError):
                mcp_server.tool_poll_job({"job_id": "j_doesnotexist"})
            with self.assertRaises(ValueError):
                mcp_server.tool_poll_job({"job_id": jid, "wait_s": 999})
            with self.assertRaises(ValueError):
                mcp_server.tool_ask_model({"model": "gw-anthropic/fast", "prompt": "x", "detach_after_s": -1})

    def test_v221_stability_sorted_cache_prefix_files_and_timeout_300_upgrade(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            spec = td / "immutable_spec.md"
            edited = td / "active_edit.py"
            spec.write_text("IMMUTABLE_SPEC_LINE\n" * 300, encoding="utf-8")  # ~6 KB >= 4096
            edited.write_text("def v1():\n    return 1\n", encoding="utf-8")
            # Make spec older than edited by 10 minutes
            now = time.time()
            os.utime(spec, (now - 600, now - 600))
            os.utime(edited, (now, now))

            # Caller passes edited file FIRST, immutable spec SECOND -> stability sort puts immutable spec FIRST!
            merged = mcp_server._load_cache_prefix_files([str(edited), str(spec)])
            assert merged is not None
            self.assertLess(merged.index("IMMUTABLE_SPEC_LINE"), merged.index("def v1():"))

            # Proactive Call-1 multi-file breakpoint pins immutable spec BEFORE edited file immediately!
            with mock.patch.dict(mcp_server._PREFIX_LRU, {}, clear=True):
                cc = {"type": "ephemeral"}
                b1, d1 = mcp_server._split_anthropic_cache_prefix("gw-anthropic/claude-opus-5-6", merged, cc)
                self.assertEqual(len(b1), 2)
                self.assertEqual("".join(b["text"] for b in b1), merged)
                self.assertIn("IMMUTABLE_SPEC_LINE", b1[0]["text"])
                self.assertNotIn("def v1():", b1[0]["text"])
                self.assertEqual(b1[0]["cache_control"], cc)
                self.assertIn("def v1():", b1[1]["text"])
                self.assertIn("[cache-lcp:", d1 or "")

                # Disprover regression: single file containing literal "\n\n=== FILE: " MUST NOT falsely split!
                fake_single = ("NORMAL_TEXT_LINE\n" * 300) + "\n\n=== FILE: fake.py ===\nmore text\n"
                bs, ds = mcp_server._split_anthropic_cache_prefix("gw-anthropic/claude-sonnet-5-6", fake_single, cc)
                self.assertEqual(len(bs), 1)
                self.assertIsNone(ds)

            # Echoed legacy timeout_s=300 under detach_after_s > 0 upgrades to role/bg timeout instead of capping at 300s
            seen_timeouts: list[int] = []

            def capture_http(_method, _url, body=None, timeout_s=0, **_kw):
                seen_timeouts.append(int(timeout_s))
                return {
                    "content": [{"type": "text", "text": "ok"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }

            rp = td / "roles.json"
            rp.write_text(
                json.dumps({"schema_version": 1, "roles": {"editor": {"model": "gw-anthropic/opus", "timeout_s": 450}}}),
                encoding="utf-8",
            )
            with (
                mock.patch.object(mcp_server, "BIFROST_ROLES_PATH", str(rp)),
                mock.patch.object(mcp_server, "_http_json", side_effect=capture_http),
                mock.patch.dict(mcp_server._SINGLEFLIGHT, {}, clear=True),
            ):
                mcp_server.tool_ask_model({"role": "editor", "prompt": "p1", "timeout_s": 300, "detach_after_s": 230})
                mcp_server.tool_ask_model({"role": "editor", "prompt": "p2", "timeout_s": 60, "detach_after_s": 230})
            self.assertEqual(seen_timeouts, [450, 60])

    def test_v222_codex_wire_filter_and_doctor_checks(self) -> None:
        sync_cat = _load("sync_codex_catalog_v222", "sync-codex-catalog.py")
        doctor = _load("doctor_v222", "doctor.py")
        raw = [
            {"id": "codex-sale/gpt-6.3-astra"},
            {"id": "quanteex-anthropic/claude-opus-5-6"},
            {"id": "byesu-anthropic/claude-sonnet-5-6"},
            {"id": "gw/anthropic/claude-opus-5-6"},
            {"id": "jetapi/qwen4-max"},
        ]
        entries, stats = sync_cat.build_catalog_entries(raw, {})
        slugs = [e["slug"] for e in entries]
        self.assertEqual(slugs, ["codex-sale/gpt-6.3-astra", "jetapi/qwen4-max"])
        self.assertEqual(stats["skipped_incompatible_wire"], 3)

        entries_all, stats_all = sync_cat.build_catalog_entries(raw, {}, include_anthropic=True)
        self.assertEqual(len(entries_all), 5)
        self.assertEqual(stats_all["skipped_incompatible_wire"], 0)

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            cfg = td / "config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "providers": {
                            "dead-local": {"network_config": {"base_url": "http://127.0.0.1:1"}},
                            "bad-port": {"network_config": {"base_url": "http://127.0.0.1:bad"}},
                            "bad-net": {"network_config": "not-a-dict"},
                            "remote-ok": {"network_config": {"base_url": "https://example.invalid"}},
                        }
                    }
                ),
                encoding="utf-8",
            )
            w_prov = doctor.check_provider_reachability(str(cfg), timeout_s=0.2)
            self.assertEqual(len(w_prov), 2)
            self.assertTrue(any("dead-local" in w for w in w_prov))
            self.assertTrue(any("bad-port" in w and "malformed" in w for w in w_prov))

            # Explicit wire_api="responses" -> warns
            codex_bad = td / "bad.toml"
            codex_bad.write_text(
                'model = "byesu-anthropic/claude-opus-5-6"\nwire_api = "responses"\n',
                encoding="utf-8",
            )
            w_bad = doctor.check_codex_wire_compatibility(str(codex_bad))
            self.assertEqual(len(w_bad), 1)
            self.assertIn("max_output_tokens", w_bad[0])

            # Omitted wire_api (Codex defaults to responses!) -> also warns
            codex_default_wire = td / "default_wire.toml"
            codex_default_wire.write_text(
                'model = "byesu-anthropic/claude-opus-5-6"\n',
                encoding="utf-8",
            )
            self.assertEqual(len(doctor.check_codex_wire_compatibility(str(codex_default_wire))), 1)

            # Active provider uses wire_api="chat" while unrelated profile has "responses" -> NO false positive!
            codex_chat_ok = td / "chat_ok.toml"
            codex_chat_ok.write_text(
                'model = "byesu-anthropic/claude-opus-5-6"\n'
                'model_provider = "chat_gw"\n'
                '[model_providers.chat_gw]\nwire_api = "chat"\n'
                '[profiles.other]\nwire_api = "responses"\n',
                encoding="utf-8",
            )
            self.assertEqual(doctor.check_codex_wire_compatibility(str(codex_chat_ok)), [])
            # Explicitly exercise the Python 3.10 fallback parser on all Python versions
            self.assertEqual(
                doctor._parse_codex_wire_fallback(codex_chat_ok.read_text(encoding="utf-8")),
                ("byesu-anthropic/claude-opus-5-6", "chat"),
            )
            self.assertEqual(
                doctor._parse_codex_wire_fallback(codex_default_wire.read_text(encoding="utf-8")),
                ("byesu-anthropic/claude-opus-5-6", "responses"),
            )

            codex_ok = td / "ok.toml"
            codex_ok.write_text(
                'model = "codex-sale/gpt-6.3-astra"\nwire_api = "responses"\n',
                encoding="utf-8",
            )
            self.assertEqual(doctor.check_codex_wire_compatibility(str(codex_ok)), [])

            # v2.3.1: missing model_catalog_json flagged even for OpenAI default model (both tomllib & 3.10 fallback)
            codex_missing_cat = td / "missing_cat.toml"
            codex_missing_cat.write_text(
                'model = "codex-sale/gpt-6.3-astra"\n'
                'model_catalog_json = "does-not-exist.json"\n',
                encoding="utf-8",
            )
            cat_warns = doctor.check_codex_config(str(codex_missing_cat))
            self.assertEqual(len(cat_warns), 1)
            self.assertIn("model_catalog_json", cat_warns[0])
            self.assertEqual(
                doctor._parse_codex_fallback(codex_missing_cat.read_text(encoding="utf-8"))[2],
                "does-not-exist.json",
            )

            # v2.3.1: client gateway config check (Claude strict JSON + NO_PROXY + loopback port; OpenCode JSONC-safe)
            dead_port = 1
            fake_home = td / "home"
            (fake_home / ".claude").mkdir(parents=True)
            (fake_home / ".config" / "opencode").mkdir(parents=True)
            (fake_home / ".claude" / "settings.json").write_text(
                json.dumps({
                    "env": {
                        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{dead_port}/anthropic",
                        "HTTP_PROXY": "http://proxy.corp:3128",
                        "NO_PROXY": "localhost",
                    }
                }),
                encoding="utf-8",
            )
            # OpenCode JSONC with comments must NOT emit a false-positive JSON error
            (fake_home / ".config" / "opencode" / "opencode.json").write_text(
                '// JSONC comment\n{"provider": {"bifrost": {"options": {"baseURL": "http://127.0.0.1:8088/openai/v1"}}}}\n',
                encoding="utf-8",
            )
            gw_warns = doctor.check_client_gateway_configs(str(fake_home), timeout_s=0.2, env_override={})
            self.assertTrue(any("NO_PROXY" in w and "127.0.0.1" in w for w in gw_warns))
            self.assertTrue(any("unreachable" in w and str(dead_port) in w for w in gw_warns))
            self.assertFalse(any("opencode.json" in w and "invalid JSON" in w for w in gw_warns))

            # v2.3.1: recent 401/402/403 auth/billing errors in logs.db (even n=1, skipping cancelled/502 & old schemas)
            import sqlite3
            db_path = td / "logs.db"
            with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
                conn.execute(
                    "CREATE TABLE logs (timestamp TEXT, provider TEXT, status TEXT, error_details TEXT)"
                )
                conn.execute(
                    "INSERT INTO logs VALUES (datetime('now', '-10 minutes'), 'byesu', 'error', ?)",
                    (json.dumps({"status_code": 402, "error": {"message": "insufficient balance"}}),),
                )
                conn.execute(
                    "INSERT INTO logs VALUES (datetime('now', '-10 minutes'), 'jetapi', 'error', ?)",
                    (json.dumps({"status_code": 502}),),
                )
                conn.execute(
                    "INSERT INTO logs VALUES (datetime('now', '-10 minutes'), 'quanteex', 'cancelled', ?)",
                    (json.dumps({"status_code": 401}),),
                )
                conn.commit()
            auth_warns = doctor.check_recent_auth_billing_errors(str(db_path), hours=24)
            self.assertEqual(len(auth_warns), 1)
            self.assertIn("byesu HTTP 402 x1", auth_warns[0])

            # Missing error_details/status_code column silently skips without crashing
            old_db = td / "old_logs.db"
            with contextlib.closing(sqlite3.connect(str(old_db))) as conn:
                conn.execute("CREATE TABLE logs (timestamp TEXT, provider TEXT, status TEXT)")
                conn.commit()
            self.assertEqual(doctor.check_recent_auth_billing_errors(str(old_db), hours=24), [])

            # v2.4.0: high-output models (>131072) and future Haiku models must NOT be self-blocked
            self.assertGreaterEqual(mcp_server.MAX_MAX_TOKENS, 1_000_000)
            self.assertGreaterEqual(sync_roles.MAX_MAX_TOKENS, 1_000_000)
            self.assertEqual(mcp_server._validate_explicit_max_tokens(524288), 524288)
            self.assertEqual(mcp_server._anthropic_effort("gw/claude-haiku-5-6", "high"), "high")
            self.assertGreater(mcp_server._default_anthropic_max_tokens("gw/claude-haiku-5-6", "high"), 8192)
            self.assertIsNone(mcp_server._anthropic_effort("gw/claude-3-5-haiku", "high"))
            self.assertEqual(mcp_server._default_anthropic_max_tokens("gw/claude-3-5-haiku", "high"), 8192)


if __name__ == "__main__":
    unittest.main()
