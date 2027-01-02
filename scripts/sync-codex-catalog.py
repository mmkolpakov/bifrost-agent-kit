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
import shutil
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


def _active_degraded(
    raw_models: list[dict[str, Any]],
    store: dict[str, Any],
    *,
    now_ts: float | None = None,
) -> set[str]:
    """Return currently degraded slugs from the health store for visible models."""
    entries = store.get("entries") if isinstance(store, dict) else {}
    if not isinstance(entries, dict):
        entries = {}
    out: set[str] = set()
    for item in raw_models:
        slug = str((item or {}).get("id") or (item or {}).get("slug") or "").strip()
        if not slug:
            continue
        entry = entries.get(slug)
        status = effective_status(entry, now_ts=now_ts)[0]
        if status == "degraded":
            out.add(slug)
    return out


def _provider_badge(provider: str) -> str:
    if not provider:
        return "B"
    parts = [p for p in provider.replace("_", "-").split("-") if p]
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def _load_models_dev_index(path: str | None = None) -> dict[str, dict[str, Any]]:
    """Load optional local models.dev JSON (e.g. ~/.cache/opencode/models.json) offline for metadata enrichment."""
    candidates: list[str] = []
    if path is not None:
        if path.strip():
            candidates.append(os.path.expanduser(path.strip()))
    else:
        env_p = os.environ.get("MODELS_DEV_JSON", "").strip()
        if env_p:
            candidates.append(os.path.expanduser(env_p))
        else:
            candidates.extend([
                os.path.expanduser("~/.cache/opencode/models.json"),
                os.path.expanduser("~/.cache/models.dev/api.json"),
            ])
    src_path = next((p for p in candidates if os.path.isfile(p)), None)
    if not src_path:
        return {}
    try:
        with open(src_path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    index: dict[str, dict[str, Any]] = {}
    for pinfo in raw.values():
        if not isinstance(pinfo, dict):
            continue
        models_map = pinfo.get("models")
        if not isinstance(models_map, dict):
            continue
        for mid, minfo in models_map.items():
            if not isinstance(minfo, dict):
                continue
            bare = str(mid).split("/")[-1].split("@", 1)[0].strip().lower()
            if not bare:
                continue
            cur = index.setdefault(bare, {"context": 0, "input_modalities": [], "reasoning": False})
            lim = minfo.get("limit")
            if isinstance(lim, dict):
                ctx = lim.get("context")
                if isinstance(ctx, int) and ctx > cur["context"]:
                    cur["context"] = ctx
            mods = minfo.get("modalities")
            if isinstance(mods, dict) and isinstance(mods.get("input"), list):
                for m in ("text", "image"):
                    if m in mods["input"] and m not in cur["input_modalities"]:
                        cur["input_modalities"].append(m)
            if minfo.get("reasoning") is True:
                cur["reasoning"] = True
    return index


def _infer_context_window(
    model_id: str,
    meta: dict[str, Any],
    md_meta: dict[str, Any] | None = None,
) -> int:
    for key in ("context_window", "context_length", "max_context_tokens", "max_input_tokens"):
        val = meta.get(key)
        if isinstance(val, int) and val > 0:
            return val
    if isinstance(md_meta, dict) and isinstance(md_meta.get("context"), int) and md_meta["context"] > 0:
        return md_meta["context"]
    low = model_id.lower()
    if low.startswith(("claude-3-", "claude-3.")):
        return 200_000
    if low.startswith(("gpt-4-", "gpt-4o", "gpt-3.5")):
        return 128_000
    if low.startswith(("claude-", "gpt-", "gemini-", "kimi-", "deepseek-", "glm-", "minimax-", "qwen")):
        return 1_000_000
    if low.startswith("grok-"):
        return 500_000
    return 272_000


def _infer_efforts(
    model_id: str,
    meta: dict[str, Any],
    md_meta: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, str]]]:
    low = model_id.lower()
    if low.startswith(("claude-", "gpt-", "o1", "o3", "o4")):
        effs = ["low", "medium", "high", "xhigh", "max"]
    elif (
        meta.get("supports_reasoning")
        or (isinstance(md_meta, dict) and md_meta.get("reasoning") is True)
        or any(k in low for k in ("grok", "deepseek", "kimi", "glm", "qwen", "minimax"))
    ):
        effs = ["low", "medium", "high"]
    else:
        effs = ["none"]
    levels = [{"effort": e, "description": REASONING_DESCRIPTIONS[e]} for e in effs]
    default = "medium" if "medium" in effs else effs[0]
    return default, levels


def _infer_modalities(
    model_id: str,
    meta: dict[str, Any],
    md_meta: dict[str, Any] | None = None,
) -> list[str]:
    raw = meta.get("input_modalities")
    if not isinstance(raw, list):
        caps = meta.get("capabilities")
        if isinstance(caps, dict) and isinstance(caps.get("modalities"), list):
            raw = caps["modalities"]
    if isinstance(raw, list):
        mods = [m for m in ("text", "image") if m in raw]
        if mods:
            return mods
    if isinstance(md_meta, dict) and isinstance(md_meta.get("input_modalities"), list):
        mods = [m for m in ("text", "image") if m in md_meta["input_modalities"]]
        if mods:
            return mods
    low = model_id.lower()
    if low.startswith(("claude-", "gpt-", "gemini-", "grok-", "qwen", "deepseek-", "minimax-")):
        return ["text", "image"]
    return ["text"]


def _resolve_auto_compact_limit(cw: int, auto_compact_token_limit: int) -> int | None:
    if auto_compact_token_limit < 0:
        return None
    if auto_compact_token_limit == 0:
        pct85 = int(cw * 85 // 100)
        headroom = cw - 33_000
        return max(1, min(pct85, headroom) if headroom > 0 else pct85)
    return max(1, min(auto_compact_token_limit, cw))


def _is_responses_wire_incompatible(provider: str, model_id: str) -> bool:
    """Anthropic models/providers break on Codex CLI wire_api='responses' (max_output_tokens)."""
    p = provider.lower()
    m = model_id.lower()
    return (
        p == "anthropic"
        or p.endswith("-anthropic")
        or p.startswith("anthropic-")
        or m.startswith("claude-")
        or "/claude-" in m
        or m.startswith("anthropic/")
        or "/anthropic/" in m
    )


def build_catalog_entries(
    raw_models: list[dict[str, Any]],
    health_store: dict[str, Any],
    *,
    show_all: bool = False,
    include_anthropic: bool = False,
    default_context_window: int = 0,
    effective_context_percent: int = 95,
    auto_compact_token_limit: int = -1,
    tool_mode: str = "",
    experimental_supported_tools: list[str] | None = None,
    models_dev_index: dict[str, dict[str, Any]] | None = None,
    now_ts: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    now = time.time() if now_ts is None else now_ts
    entries_health = health_store.get("entries") or {}
    merged: list[dict[str, Any]] = []
    stats = {"included": 0, "hidden_degraded": 0, "skipped_non_chat": 0, "skipped_incompatible_wire": 0}

    for idx, m in enumerate(sorted(raw_models, key=lambda x: str(x.get("id") or ""))):
        slug = str(m.get("id") or "").strip()
        if not slug:
            continue
        prov, model_id = slug.split("/", 1) if "/" in slug else ("", slug)
        if any(k in model_id.lower() for k in NON_CHAT_KEYWORDS):
            stats["skipped_non_chat"] += 1
            continue
        if not include_anthropic and _is_responses_wire_incompatible(prov, model_id):
            stats["skipped_incompatible_wire"] += 1
            continue

        eff_status, detail = effective_status(entries_health.get(slug), now_ts=now)
        if eff_status == "degraded" and not show_all:
            stats["hidden_degraded"] += 1
            continue

        badge = _provider_badge(prov)
        status_tag = f" [! {detail}]" if eff_status == "degraded" else ""
        bare_id = model_id.split("/")[-1].split("@", 1)[0].strip().lower()
        md_meta = models_dev_index.get(bare_id) if isinstance(models_dev_index, dict) else None
        default_eff, levels = _infer_efforts(model_id, m, md_meta)
        desc = f"{model_id} via {prov or 'bifrost'}"
        if eff_status == "degraded":
            desc += f" (temporarily degraded: {detail})"

        max_cw = _infer_context_window(model_id, m, md_meta)
        cw = min(max_cw, default_context_window) if default_context_window > 0 else max_cw
        prio = idx + 10000 if eff_status == "degraded" else idx
        eff_pct = max(1, min(100, int(effective_context_percent)))
        exp_tools = list(experimental_supported_tools) if experimental_supported_tools else []
        entry: dict[str, Any] = {
            "slug": slug,
            "display_name": f"{badge}·{model_id}{status_tag}",
            "description": desc,
            "base_instructions": "",
            "default_reasoning_level": default_eff,
            "supported_reasoning_levels": levels,
            "default_reasoning_summary": "auto",
            "supports_reasoning_effort_updates": True,
            "support_verbosity": False,
            "default_verbosity": None,
            "truncation_policy": {"mode": "tokens", "limit": 10000},
            "apply_patch_tool_type": "freeform",
            "experimental_supported_tools": exp_tools,
            "additional_speed_tiers": [],
            "supports_search_tool": False,
            "supports_image_detail_original": False,
            "supports_experimental_context": False,
            "include_apps_usage_instructions": False,
            "include_plugin_usage_instructions": False,
            "include_skills_usage_instructions": False,
            "use_responses_lite": False,
            "shell_type": "unified_exec",
            "visibility": "list",
            "supported_in_api": True,
            "priority": prio,
            "web_search_tool_type": "text",
            "context_window": cw,
            "max_context_window": max_cw,
            "effective_context_window_percent": eff_pct,
            "input_modalities": _infer_modalities(model_id, m, md_meta),
            "service_tiers": [],
        }
        compact_lim = _resolve_auto_compact_limit(cw, auto_compact_token_limit)
        if compact_lim is not None:
            entry["auto_compact_token_limit"] = compact_lim
        if tool_mode.strip():
            entry["tool_mode"] = tool_mode.strip()
        merged.append(entry)
        stats["included"] += 1
    return merged, stats


def send_desktop_notification(title: str, body: str) -> None:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        return
    try:
        subprocess.run(
            ["notify-send", "-a", "Bifrost Catalog", "-u", "normal", title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        pass


def restart_desktop_app() -> None:
    uid = str(os.getuid())
    is_running = subprocess.run(
        ["pgrep", "-u", uid, "-f", "/usr/lib/chatgpt/ChatGPT"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    if not is_running:
        return
    for pat in ("/usr/lib/chatgpt/ChatGPT", "/usr/lib/chatgpt/resources/codex"):
        subprocess.run(["pkill", "-u", uid, "-f", pat], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 5.0
    while time.time() < deadline:
        still_up = any(
            subprocess.run(["pgrep", "-u", uid, "-f", pat], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
            for pat in ("/usr/lib/chatgpt/ChatGPT", "/usr/lib/chatgpt/resources/codex")
        )
        if not still_up:
            break
        time.sleep(0.25)
    launcher = ""
    for env_key in ("BIFROST_BIN_DIR", "AGENT_BIN_DIR"):
        bdir = os.environ.get(env_key, "").strip()
        if bdir:
            cand = os.path.join(os.path.expanduser(bdir), "chatgpt")
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                launcher = cand
                break
    if not launcher:
        for pref_key in ("BIFROST_PREFIX", "PREFIX"):
            pref = os.environ.get(pref_key, "").strip()
            if pref:
                cand = os.path.join(os.path.expanduser(pref), "bin", "chatgpt")
                if os.path.isfile(cand) and os.access(cand, os.X_OK):
                    launcher = cand
                    break
    if not launcher:
        wrapper = os.path.expanduser("~/.local/bin/chatgpt")
        if os.path.isfile(wrapper) and os.access(wrapper, os.X_OK):
            launcher = wrapper
        else:
            launcher = shutil.which("chatgpt") or "/usr/bin/chatgpt"
    subprocess.Popen(
        [launcher],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    print(f"Restarted Codex/ChatGPT desktop app + app-server via {launcher}.")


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
    parser.add_argument(
        "--default-context-window",
        type=int,
        default=0,
        help="Optional default context_window cap (e.g. 272000) while keeping max_context_window at full model capacity.",
    )
    parser.add_argument(
        "--effective-context-percent",
        type=int,
        default=95,
        help="effective_context_window_percent written into catalog entries (1..100, default: 95).",
    )
    parser.add_argument(
        "--auto-compact-token-limit",
        type=int,
        default=-1,
        help="Optional auto_compact_token_limit (-1: omit [default], 0: dynamic min(85%% cw, cw-33000), >0: explicit limit).",
    )
    parser.add_argument(
        "--tool-mode",
        default="",
        help="Optional Codex tool_mode override (e.g. 'code_mode_only'). Omitted by default.",
    )
    parser.add_argument(
        "--experimental-supported-tools",
        default="",
        help="Optional comma-separated experimental_supported_tools (e.g. 'multi_agent_v2_in_code_mode'). Empty by default.",
    )
    parser.add_argument(
        "--notify",
        action="store_true",
        help="Send a desktop notify-send alert when models enter or exit degraded TTL state.",
    )
    parser.add_argument(
        "--restart-app",
        action="store_true",
        help="Restart running Codex/ChatGPT Desktop app and its codex app-server child to reload the catalog.",
    )
    parser.add_argument(
        "--include-anthropic",
        action="store_true",
        help="Include Anthropic/Claude models in Codex catalog (off by default: Codex wire_api='responses' breaks on Anthropic max_output_tokens).",
    )
    parser.add_argument(
        "--models-dev-json",
        default=None,
        help="Optional local models.dev JSON path for context/modality/reasoning enrichment (auto-checks ~/.cache/opencode/models.json; pass '' to disable).",
    )
    parser.add_argument("--timeout", type=int, default=15, help="HTTP timeout in seconds.")
    args = parser.parse_args()
    if args.default_context_window < 0:
        parser.error("--default-context-window must be >= 0")
    if not (1 <= args.effective_context_percent <= 100):
        parser.error("--effective-context-percent must be between 1 and 100")
    if args.auto_compact_token_limit < -1:
        parser.error("--auto-compact-token-limit must be >= -1")

    out_path = os.path.abspath(os.path.expanduser(args.out))
    if args.if_stale > 0 and os.path.isfile(out_path):
        age = time.time() - os.path.getmtime(out_path)
        if age < args.if_stale:
            return 0

    prev_degraded: set[str] = set()
    prev_payload: dict[str, Any] | None = None
    if os.path.isfile(out_path):
        try:
            with open(out_path, encoding="utf-8") as fh:
                prev_payload = json.load(fh)
            prev_models = (prev_payload or {}).get("models") or []
            prev_degraded = {
                str(m.get("slug") or "")
                for m in prev_models
                if "[!" in str(m.get("display_name") or "")
            }
        except Exception:
            pass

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
    now = time.time()

    prev_degraded |= _active_degraded(raw_models, health_store, now_ts=now)
    if args.from_logs:
        ingest_from_logs(health_store, args.logs_db)
        save_health(health_store, args.health)

    exp_tools = [t.strip() for t in args.experimental_supported_tools.split(",") if t.strip()]
    md_index = _load_models_dev_index(args.models_dev_json)
    merged, stats = build_catalog_entries(
        raw_models,
        health_store,
        show_all=args.show_all,
        include_anthropic=args.include_anthropic,
        default_context_window=args.default_context_window,
        effective_context_percent=args.effective_context_percent,
        auto_compact_token_limit=args.auto_compact_token_limit,
        tool_mode=args.tool_mode,
        experimental_supported_tools=exp_tools,
        models_dev_index=md_index,
    )
    if not merged and os.path.isfile(out_path):
        print("Warning: 0 models left after sync; keeping previous catalog.", file=sys.stderr)
        return 1

    new_payload = {"models": merged}
    if prev_payload != new_payload:
        atomic_write_json(out_path, new_payload)

    if args.notify:
        curr_degraded = _active_degraded(raw_models, health_store, now_ts=now)
        newly_down = sorted(curr_degraded - prev_degraded)
        newly_up = sorted(prev_degraded - curr_degraded)
        if newly_down or newly_up:
            lines = []
            if newly_down:
                lines.append(f"Degraded ({len(newly_down)}): " + ", ".join(newly_down[:4]))
            if newly_up:
                lines.append(f"Recovered ({len(newly_up)}): " + ", ".join(newly_up[:4]))
            lines.append("Codex Desktop reloads catalog after `bifrost-sync-codex-catalog --restart-app`.")
            send_desktop_notification("Bifrost model health changed", "\n".join(lines))

    print(
        f"Wrote {out_path}: {stats['included']} models "
        f"(hidden_degraded={stats['hidden_degraded']}, skipped_non_chat={stats['skipped_non_chat']}, "
        f"skipped_incompatible_wire={stats['skipped_incompatible_wire']})."
    )
    if args.restart_app:
        restart_desktop_app()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
