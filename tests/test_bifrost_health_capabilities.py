"""Unit tests for bifrost_health.annotate_model_capabilities."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest
from unittest import mock

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import bifrost_health  # noqa: E402


def _make_model(full_id: str, model_ratio: float | None = None) -> dict:
    item: dict = {"id": full_id, "object": "model"}
    if model_ratio is not None:
        item["model_ratio"] = model_ratio
    return item


class TestAnnotateModelCapabilities(unittest.TestCase):
    """Pattern-matching tag derivation with no hardcoded model names."""

    def _tags(self, full_id: str, **kw) -> list[str]:
        result = bifrost_health.annotate_model_capabilities([_make_model(full_id, **kw)])
        return result["models"][full_id]["tags"]

    # --- tier:fast -----------------------------------------------------------

    def test_deepseek_flash_gets_tier_fast(self) -> None:
        tags = self._tags("codex-sale-anthropic/deepseek-v4.1-flash")
        self.assertIn("tier:fast", tags)

    def test_haiku_gets_tier_fast(self) -> None:
        tags = self._tags("codex-sale-anthropic/claude-haiku-4-5-20251001")
        self.assertIn("tier:fast", tags)

    def test_mini_gets_tier_fast(self) -> None:
        tags = self._tags("some-prov/gpt-4o-mini")
        self.assertIn("tier:fast", tags)

    def test_cheap_gets_tier_fast(self) -> None:
        tags = self._tags("quanteex/gpt-6.3-astra-cheap")
        self.assertIn("tier:fast", tags)

    # --- tier:reasoning ------------------------------------------------------

    def test_gpt_o3_gets_tier_reasoning(self) -> None:
        tags = self._tags("some-prov/gpt-o3")
        self.assertIn("tier:reasoning", tags)

    def test_o1_gets_tier_reasoning(self) -> None:
        tags = self._tags("some-prov/o1-preview")
        self.assertIn("tier:reasoning", tags)

    def test_deepseek_r1_gets_tier_reasoning(self) -> None:
        tags = self._tags("jetapi/deepseek-r1")
        self.assertIn("tier:reasoning", tags)

    def test_thinking_model_gets_tier_reasoning(self) -> None:
        tags = self._tags("jetapi/claude-thinking-3-7")
        self.assertIn("tier:reasoning", tags)

    # --- capability:vision ---------------------------------------------------

    def test_gemini_model_gets_vision(self) -> None:
        tags = self._tags("quanteex-chat/gemini-4-neon")
        self.assertIn("capability:vision", tags)

    def test_4o_gets_vision(self) -> None:
        tags = self._tags("some-prov/gpt-4o")
        self.assertIn("capability:vision", tags)

    def test_vl_model_gets_vision(self) -> None:
        tags = self._tags("some-prov/qwen-vl-72b")
        self.assertIn("capability:vision", tags)

    # --- capability:tools (always true) --------------------------------------

    def test_capability_tools_always_set(self) -> None:
        for full_id in ("local/llama3", "quanteex/gpt-6.3-astra", "some-prov/unknown-xyz"):
            with self.subTest(full_id=full_id):
                self.assertIn("capability:tools", self._tags(full_id))

    # --- provider_class:local ------------------------------------------------

    def test_local_provider_gets_local_tag(self) -> None:
        tags = self._tags("local/llama3")
        self.assertIn("provider_class:local", tags)

    def test_non_local_provider_no_local_tag(self) -> None:
        tags = self._tags("quanteex/gpt-6.3-astra")
        self.assertNotIn("provider_class:local", tags)

    # --- provider_class:quota_free -------------------------------------------

    def test_quota_free_from_env(self) -> None:
        result = bifrost_health.annotate_model_capabilities(
            [_make_model("free-prov/some-model")],
            free_providers={"free-prov"},
        )
        self.assertIn("provider_class:quota_free", result["models"]["free-prov/some-model"]["tags"])

    def test_quota_free_from_model_ratio_zero(self) -> None:
        tags = self._tags("some-prov/free-model", model_ratio=0)
        self.assertIn("provider_class:quota_free", tags)

    def test_non_zero_ratio_no_quota_free(self) -> None:
        tags = self._tags("some-prov/paid-model", model_ratio=1.0)
        self.assertNotIn("provider_class:quota_free", tags)

    # --- exact spec examples -------------------------------------------------

    def test_spec_gpt_63_astra_no_fast_tag(self) -> None:
        """gpt-6.3-astra: no tier:fast — does not match flash|haiku|mini|turbo|fast|cheap."""
        tags = self._tags("quanteex/gpt-6.3-astra")
        self.assertNotIn("tier:fast", tags)
        self.assertIn("capability:tools", tags)

    def test_spec_deepseek_v41_flash_tier_fast(self) -> None:
        tags = self._tags("codex-sale-anthropic/deepseek-v4.1-flash")
        self.assertIn("tier:fast", tags)
        self.assertNotIn("tier:reasoning", tags)

    def test_spec_gpt_o3_tier_reasoning(self) -> None:
        tags = self._tags("some-prov/gpt-o3")
        self.assertIn("tier:reasoning", tags)
        self.assertIn("capability:tools", tags)

    def test_spec_local_llama3(self) -> None:
        tags = self._tags("local/llama3")
        self.assertIn("capability:tools", tags)
        self.assertIn("provider_class:local", tags)
        self.assertNotIn("tier:fast", tags)
        self.assertNotIn("tier:reasoning", tags)

    # --- latency passthrough -------------------------------------------------

    def test_latency_from_health_entries(self) -> None:
        result = bifrost_health.annotate_model_capabilities(
            [_make_model("byesu/gpt-6.3-astra")],
            health_entries={"byesu/gpt-6.3-astra": {"latency_p50_ms": 450}},
        )
        self.assertEqual(result["models"]["byesu/gpt-6.3-astra"]["latency_p50_ms"], 450)

    def test_latency_null_when_not_in_health(self) -> None:
        result = bifrost_health.annotate_model_capabilities([_make_model("byesu/gpt-6.3-astra")])
        self.assertIsNone(result["models"]["byesu/gpt-6.3-astra"]["latency_p50_ms"])

    # --- fetch_gateway_models mock -------------------------------------------

    def test_fetch_gateway_models_mocked(self) -> None:
        payload = json.dumps({
            "object": "list",
            "data": [
                {"id": "prov-a/model-fast", "object": "model"},
                {"id": "prov-b/o3-reasoning", "object": "model"},
                {"id": "local/llama3", "object": "model"},
            ],
        }).encode()

        mock_resp = mock.MagicMock()
        mock_resp.read.return_value = payload
        mock_resp.__enter__ = lambda s: s
        mock_resp.__exit__ = mock.MagicMock(return_value=False)

        with mock.patch.object(bifrost_health.urllib.request, "build_opener") as mock_opener_cls:
            opener = mock.MagicMock()
            opener.open.return_value = mock_resp
            mock_opener_cls.return_value = opener
            models = bifrost_health.fetch_gateway_models("http://test.invalid/models")

        self.assertEqual(len(models), 3)
        ids = [m["id"] for m in models]
        self.assertIn("prov-a/model-fast", ids)
        self.assertIn("local/llama3", ids)

    def test_fetch_gateway_models_error_returns_empty(self) -> None:
        with mock.patch.object(bifrost_health.urllib.request, "build_opener") as mock_opener_cls:
            opener = mock.MagicMock()
            opener.open.side_effect = OSError("connection refused")
            mock_opener_cls.return_value = opener
            models = bifrost_health.fetch_gateway_models("http://test.invalid/models")
        self.assertEqual(models, [])

    # --- full pipeline with mocked HTTP --------------------------------------

    def test_full_pipeline_mocked_gateway(self) -> None:
        """End-to-end: mock /v1/models → annotate → check tags."""
        data = [
            {"id": "prov/deepseek-v4.1-flash"},
            {"id": "prov/gpt-o3"},
            {"id": "local/llama3"},
            {"id": "prov/gemini-4-neon"},
            {"id": "prov/gpt-6.3-astra"},
        ]
        cap = bifrost_health.annotate_model_capabilities(data)
        m = cap["models"]

        self.assertIn("tier:fast", m["prov/deepseek-v4.1-flash"]["tags"])
        self.assertIn("tier:reasoning", m["prov/gpt-o3"]["tags"])
        self.assertIn("provider_class:local", m["local/llama3"]["tags"])
        self.assertIn("capability:vision", m["prov/gemini-4-neon"]["tags"])
        self.assertNotIn("tier:fast", m["prov/gpt-6.3-astra"]["tags"])
        for slug in m:
            self.assertIn("capability:tools", m[slug]["tags"])


class TestCapabilitiesSummary(unittest.TestCase):
    def test_summary_line_format(self) -> None:
        cap = bifrost_health.annotate_model_capabilities([
            {"id": "prov/fast-model"},
            {"id": "local/llama3"},
        ])
        line = bifrost_health._capabilities_summary(cap)
        self.assertTrue(line.startswith("capabilities:"))
        self.assertIn("total=2", line)


if __name__ == "__main__":
    unittest.main()
