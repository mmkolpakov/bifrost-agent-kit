#!/usr/bin/env python3
"""Provider-agnostic Codex CLI / Desktop App catalog generator for local Bifrost.

Discovers models dynamically from GET <bifrost>/openai/v1/models and merges
ephemeral TTL health state (~/.cache/bifrost/health.json). Never uses permanent
model blocklists or hardcoded provider/payment assumptions.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from typing import Any

# Support running both from repo `scripts/` and installed `~/.local/bin/`
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bifrost_health import (  # noqa: E402
    DEFAULT_HEALTH_PATH,
    DEFAULT_LOGS_DB,
    effective_status,
    ingest_from_logs,
    load_health,
    save_health,
)

DEFAULT_BIFROST_URL = os.environ.get("BIFROST_BASE_URL", "http://127.0.0.1:8088").rstrip("/")
DEFAULT_OUT_PATH = os.path.expanduser(
    os.environ.get("CODEX_BIFROST_CATALOG", "~/.codex/bifrost-catalog.json")
)
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

NON_CHAT_KEYWORDS = (
    "-image-",
    "gpt-image",
    "-video-",
    "kling-",
    "wan-",
    "seedance-",
    "tts",
    "transcribe",
    "embedding",
    "whisper",
    "moderation",
)

REASONING_DESCRIPTIONS = {
    "none": "Use the model's default behavior without configurable reasoning",
    "low": "Fast responses with lighter reasoning",
    "medium": "Balanced reasoning for most coding tasks",
    "high": "Greater reasoning depth for coding and agent tasks",
    "xhigh": "Extra-high reasoning depth for difficult tasks",
    "max": "Maximum reasoning depth for complex tasks",
}


def _provider_badge(provider: str) -> str:
    if not provider:
        return "B"
    parts = [p for p in provider.replace("_", "-").split("-") if p]
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def _infer_context_window(model_id: str, meta: dict[str, Any]) -> int:
    for key in ("context_window", "context_length", "max_context_tokens", "max_input_tokens"):
        val = meta.get(key)
        if isinstance(val, int) and val > 0:
            return val
    low = model_id.lower()
    if low.startswith(("claude-", "gpt-6", "gpt-5", "gemini-", "kimi-")):
        return 1_000_000
    if low.startswith("grok-"):
        return 500_000
    if low.startswith("deepseek-"):
        return 128_000
    return 272_000


def _infer_efforts(model_id: str, meta: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
    low = model_id.lower()
    if low.startswith(("claude-", "gpt-", "o1", "o3", "o4")):
        effs = ["low", "medium", "high", "xhigh", "max"]
    elif meta.get("supports_reasoning") or any(k in low for k in ("grok", "deepseek", "kimi", "glm", "qwen")):
        effs = ["low", "medium", "high"]
    else:
        effs = ["none"]
    levels = [{"effort": e, "description": REASONING_DESCRIPTIONS[e]} for e in effs]
    default = "medium" if "medium" in effs else effs[0]
    return default, levels


def _infer_modalities(model_id: str, meta: dict[str, Any]) -> list[str]:
    raw = meta.get("input_modalities")
    if isinstance(raw, list):
        mods = [m for m in ("text", "image") if m in raw]
        if mods:
            return mods
    low = model_id.lower()
    if low.startswith(("claude-", "gpt-", "gemini-", "grok-")):
        return ["text", "image"]
    return ["text"]


def build_catalog_entries(
    raw_models: list[dict[str, Any]],
    health_store: dict[str, Any],
    *,
    show_all: bool = False,
    now_ts: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    now = time.time() if now_ts is None else now_ts
    entries_health = health_store.get("entries") or {}
    merged: list[dict[str, Any]] = []
    stats = {"included": 0, "hidden_degraded": 0, "skipped_non_chat": 0}

    for idx, m in enumerate(sorted(raw_models, key=lambda x: str(x.get("id") or ""))):
        slug = str(m.get("id") or "").strip()
        if not slug:
            continue
        prov, model_id = slug.split("/", 1) if "/" in slug else ("", slug)
        if any(k in model_id.lower() for k in NON_CHAT_KEYWORDS):
            stats["skipped_non_chat"] += 1
            continue

        eff_status, detail = effective_status(entries_health.get(slug), now_ts=now)
        if eff_status == "degraded" and not show_all:
            stats["hidden_degraded"] += 1
            continue

        badge = _provider_badge(prov)
        status_tag = f" [! {detail}]" if eff_status == "degraded" else ""
        default_eff, levels = _infer_efforts(model_id, m)
        desc = f"{model_id} via {prov or 'bifrost'}"
        if eff_status == "degraded":
            desc += f" (temporarily degraded: {detail})"

        merged.append(
            {
                "slug": slug,
                "display_name": f"{badge}·{model_id}{status_tag}",
                "description": desc,
                "default_reasoning_level": default_eff,
                "supported_reasoning_levels": levels,
                "shell_type": "unified_exec",
                "visibility": "list",
                "supported_in_api": True,
                "priority": idx,
                "web_search_tool_type": "text",
                "context_window": _infer_context_window(model_id, m),
                "effective_context_window_percent": 95,
                "input_modalities": _infer_modalities(model_id, m),
                "service_tiers": [],
            }
        )
        stats["included"] += 1
    return merged, stats


def atomic_write_json(path: str, payload: dict[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent,
            prefix=".bifrost-catalog.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = tf.name
            json.dump(payload, tf, indent=2)
            tf.write("\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate ~/.codex/bifrost-catalog.json dynamically from local Bifrost + TTL health state."
    )
    parser.add_argument("--base-url", default=DEFAULT_BIFROST_URL, help="Local Bifrost base URL.")
    parser.add_argument("--out", default=DEFAULT_OUT_PATH, help="Output catalog JSON path.")
    parser.add_argument("--health", default=DEFAULT_HEALTH_PATH, help="Path to ephemeral health.json.")
    parser.add_argument("--logs-db", default=DEFAULT_LOGS_DB, help="Bifrost logs.db for passive health.")
    parser.add_argument(
        "--from-logs",
        action="store_true",
        help="Passively ingest recent Bifrost logs.db outcomes before generating catalog.",
    )
    parser.add_argument(
        "--show-all",
        action="store_true",
        help="Include models currently in degraded TTL cooldown with a status badge.",
    )
    parser.add_argument(
        "--if-stale",
        type=int,
        default=0,
        help="Skip sync if output catalog was updated fewer than N seconds ago.",
    )
    parser.add_argument("--timeout", type=int, default=15, help="HTTP timeout in seconds.")
    args = parser.parse_args()

    out_path = os.path.abspath(os.path.expanduser(args.out))
    if args.if_stale > 0 and os.path.isfile(out_path):
        age = time.time() - os.path.getmtime(out_path)
        if age < args.if_stale:
            return 0

    req = urllib.request.Request(
        args.base_url.rstrip("/") + "/openai/v1/models",
        headers={"Accept": "application/json"},
    )
    try:
        with _DIRECT_OPENER.open(req, timeout=args.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"Warning: failed to query {args.base_url}/openai/v1/models ({exc}); keeping existing catalog.", file=sys.stderr)
        return 0 if os.path.isfile(out_path) else 1

    raw_models = data.get("data") or data.get("models") or []
    health_store = load_health(args.health)
    if args.from_logs:
        ingest_from_logs(health_store, args.logs_db)
        save_health(health_store, args.health)

    merged, stats = build_catalog_entries(raw_models, health_store, show_all=args.show_all)
    if not merged and os.path.isfile(out_path):
        print("Warning: 0 models left after sync; keeping previous catalog.", file=sys.stderr)
        return 1

    atomic_write_json(out_path, {"models": merged})
    print(
        f"Wrote {out_path}: {stats['included']} models "
        f"(hidden_degraded={stats['hidden_degraded']}, skipped_non_chat={stats['skipped_non_chat']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
