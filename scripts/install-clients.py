#!/usr/bin/env python3
"""Idempotent 4-client installer & status checker for bifrost-agent-kit.

Reuses the four existing client presets (Codex CLI, Claude Code, Qwen Code,
Antigravity) using Python stdlib only. Creates timestamped backups before any
modification, writes atomically (mode 0600), and reports OK/MISSING/STALE/SKIPPED
explicitly on --check.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None

SUPPORTED_CLIENTS = ("codex", "claude-code", "qwen-code", "antigravity")
DEFAULT_BASE_URL = os.environ.get("BIFROST_BASE_URL", "http://127.0.0.1:8088").rstrip("/")
DEFAULT_NO_PROXY = "127.0.0.1,localhost,::1"
CODEX_BEGIN = "# BEGIN BIFROST_CLIENT (managed by bifrost-install-clients)"
CODEX_END = "# END BIFROST_CLIENT"
PRESET_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
MCP_PROBE_UA = "bifrost-mcp-probe/1.9.0"
MCP_TOOL_BUDGET_WARN = 80
MCP_TOOL_BUDGET_DEFER = 100
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _atomic_write(path: Path, content: str, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = (path.stat().st_mode & 0o777) if path.exists() else mode
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=str(path.parent), prefix=f".{path.name}.", delete=False
        ) as tf:
            tmp = tf.name
            tf.write(content)
            tf.flush()
            os.fsync(tf.fileno())
        os.chmod(tmp, existing_mode)
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _backup_file(path: Path) -> Path | None:
    if not path.is_file():
        return None
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    bak = path.parent / f"{path.name}.bak-{stamp}"
    shutil.copy2(path, bak)
    try:
        os.chmod(bak, 0o600)
    except OSError:
        pass
    return bak


def _merge_no_proxy(existing: Any, required: str = DEFAULT_NO_PROXY) -> str:
    tokens: list[str] = []
    if isinstance(existing, str):
        for tok in existing.split(","):
            t = tok.strip()
            if t and t not in tokens:
                tokens.append(t)
    for tok in required.split(","):
        t = tok.strip()
        if t and t not in tokens:
            tokens.append(t)
    return ",".join(tokens)


def _has_no_proxy_tokens(value: Any, required: str = DEFAULT_NO_PROXY) -> bool:
    if not isinstance(value, str):
        return False
    present = {t.strip() for t in value.split(",") if t.strip()}
    needed = {t.strip() for t in required.split(",") if t.strip()}
    return needed.issubset(present)


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return raw


def _codex_block(base_url: str, mcp_bin: str) -> str:
    return (
        f"{CODEX_BEGIN}\n"
        "[model_providers.bifrost]\n"
        'name = "Bifrost"\n'
        f"base_url = {json.dumps(f'{base_url}/openai/v1')}\n"
        'wire_api = "responses"\n'
        "supports_websockets = false\n\n"
        "[mcp_servers.bifrost-models]\n"
        f"command = {json.dumps(mcp_bin)}\n"
        "tool_timeout_sec = 300\n"
        "required = false\n"
        f"{CODEX_END}\n"
    )


def _find_codex_block_bounds(lines: list[str]) -> tuple[int, int] | None:
    begin_idx: int | None = None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s == CODEX_BEGIN:
            if begin_idx is not None:
                raise ValueError("Malformed Codex config: duplicate managed BEGIN marker")
            begin_idx = i
        elif s == CODEX_END:
            if begin_idx is not None:
                return begin_idx, i
    if begin_idx is not None:
        raise ValueError("Malformed Codex config: unterminated managed BEGIN marker (missing END)")
    return None


def _strip_codex_block(text: str) -> str:
    lines = text.splitlines(keepends=True)
    bounds = _find_codex_block_bounds(lines)
    if bounds is None:
        return text
    start, end = bounds
    out = lines[:start] + lines[end + 1 :]
    return "".join(out).rstrip() + ("\n" if "".join(out).strip() else "")


def _has_toml_table(lines: list[str], header: str) -> bool:
    return any(ln.strip() == header for ln in lines)


def sync_codex(
    home: Path,
    *,
    base_url: str,
    mcp_bin: str,
    check: bool,
    dry_run: bool,
    uninstall: bool,
    skip_missing: bool = False,
) -> tuple[str, str]:
    cdir = home / ".codex"
    cfg = cdir / "config.toml"
    if not cdir.is_dir() and (check or uninstall or skip_missing):
        return "SKIPPED", f"{cdir} not found"
    existing = cfg.read_text(encoding="utf-8") if cfg.is_file() else ""
    lines = existing.splitlines(keepends=True)
    bounds = _find_codex_block_bounds(lines)
    has_block = bounds is not None

    if uninstall:
        if not has_block:
            return "SKIPPED", f"no managed block in {cfg}"
        updated = _strip_codex_block(existing)
        if not dry_run:
            _backup_file(cfg)
            _atomic_write(cfg, updated)
        return "REMOVED" if not dry_run else "DRY-RUN", f"removed managed block from {cfg}"

    has_provider = _has_toml_table(lines, "[model_providers.bifrost]")
    has_mcp = _has_toml_table(lines, "[mcp_servers.bifrost-models]")
    desired_block = _codex_block(base_url, mcp_bin)

    if (has_provider or has_mcp) and not has_block:
        # User already configured one or both Codex tables manually; never append duplicate tables.
        stale: list[str] = []
        if not has_provider:
            stale.append("[model_providers.bifrost]")
        if not has_mcp:
            stale.append("[mcp_servers.bifrost-models]")
        if json.dumps(f"{base_url}/openai/v1") not in existing:
            stale.append("base_url")
        if json.dumps(mcp_bin) not in existing:
            stale.append("mcp_bin")
        if stale:
            return "STALE", f"{cfg} manual config differs on: {', '.join(stale)} (update manually)"
        return "OK", f"{cfg} already wired"

    if has_block:
        base_text = _strip_codex_block(existing)
    else:
        base_text = existing.rstrip()
    sep = "\n\n" if base_text.strip() else ""
    updated = (base_text.rstrip() + sep + desired_block) if base_text.strip() else desired_block

    if updated == existing:
        return "OK", f"{cfg} in sync"
    if check:
        return "MISSING" if not (has_provider and has_mcp) else "STALE", f"{cfg} needs sync"
    if dry_run:
        return "DRY-RUN", f"would update {cfg}"
    _backup_file(cfg)
    _atomic_write(cfg, updated)
    return "UPDATED", f"wired {cfg}"


def sync_claude(
    home: Path,
    *,
    base_url: str,
    check: bool,
    dry_run: bool,
    uninstall: bool,
    skip_missing: bool = False,
) -> tuple[str, str]:
    cdir = home / ".claude"
    cfg = cdir / "settings.json"
    if not cdir.is_dir() and (check or uninstall or skip_missing):
        return "SKIPPED", f"{cdir} not found"
    data = _load_json(cfg) if cfg.is_file() else {}
    raw_env = data.get("env")
    if raw_env is None:
        env: dict[str, Any] = {}
    elif isinstance(raw_env, dict):
        env = dict(raw_env)
    else:
        raise ValueError(f"Expected 'env' JSON object in {cfg}")

    exact_expected = {
        "ANTHROPIC_BASE_URL": f"{base_url}/anthropic",
        "ANTHROPIC_AUTH_TOKEN": "local-bifrost",
        "ENABLE_TOOL_SEARCH": "auto",
    }
    if uninstall:
        removed: list[str] = []
        for k, v in exact_expected.items():
            if env.get(k) == v:
                env.pop(k, None)
                removed.append(k)
        for k in ("NO_PROXY", "no_proxy"):
            if env.get(k) == DEFAULT_NO_PROXY:
                env.pop(k, None)
                removed.append(k)
        if not removed:
            return "SKIPPED", f"no Bifrost-managed env keys in {cfg}"
        data["env"] = env
        if not dry_run:
            _backup_file(cfg)
            _atomic_write(cfg, json.dumps(data, indent=2) + "\n")
        return "REMOVED" if not dry_run else "DRY-RUN", f"removed {len(removed)} key(s) from {cfg}"

    diffs = [k for k, v in exact_expected.items() if env.get(k) != v]
    for k in ("NO_PROXY", "no_proxy"):
        if not _has_no_proxy_tokens(env.get(k)):
            diffs.append(k)
    if not diffs:
        return "OK", f"{cfg} in sync"
    if check:
        state = "MISSING" if "ANTHROPIC_BASE_URL" not in env else "STALE"
        return state, f"{cfg} differs on: {', '.join(diffs)}"
    if dry_run:
        return "DRY-RUN", f"would update {cfg} ({', '.join(diffs)})"
    merged_env = dict(env)
    merged_env.update(exact_expected)
    merged_env["NO_PROXY"] = _merge_no_proxy(env.get("NO_PROXY"))
    merged_env["no_proxy"] = _merge_no_proxy(env.get("no_proxy"))
    data["env"] = merged_env
    _backup_file(cfg)
    _atomic_write(cfg, json.dumps(data, indent=2) + "\n")
    return "UPDATED", f"wired {cfg}"


def sync_qwen(
    home: Path, *, check: bool, dry_run: bool, uninstall: bool, skip_missing: bool = False
) -> tuple[str, str]:
    cdir = home / ".qwen"
    cfg = cdir / "settings.json"
    if not cdir.is_dir() and (check or uninstall or skip_missing):
        return "SKIPPED", f"{cdir} not found"
    data = _load_json(cfg) if cfg.is_file() else {}
    sec = data.get("security") if isinstance(data.get("security"), dict) else {}
    auth = sec.get("auth") if isinstance(sec.get("auth"), dict) else {}

    if uninstall:
        if auth.get("selectedType") != "openai":
            return "SKIPPED", f"no openai auth setting in {cfg}"
        auth.pop("selectedType", None)
        sec["auth"] = auth
        data["security"] = sec
        if not dry_run:
            _backup_file(cfg)
            _atomic_write(cfg, json.dumps(data, indent=2) + "\n")
        return "REMOVED" if not dry_run else "DRY-RUN", f"removed auth.selectedType from {cfg}"

    if auth.get("selectedType") == "openai":
        return "OK", f"{cfg} in sync"
    if check:
        return "MISSING" if not auth.get("selectedType") else "STALE", f"{cfg} security.auth.selectedType != 'openai'"
    if dry_run:
        return "DRY-RUN", f"would update {cfg}"
    auth["selectedType"] = "openai"
    sec["auth"] = auth
    data["security"] = sec
    _backup_file(cfg)
    _atomic_write(cfg, json.dumps(data, indent=2) + "\n")
    return "UPDATED", f"wired {cfg}"


def sync_antigravity(
    home: Path,
    *,
    base_url: str,
    mcp_bin: str,
    antigravity_config: str | None,
    check: bool,
    dry_run: bool,
    uninstall: bool,
    skip_missing: bool = False,
) -> tuple[str, str]:
    cfg = (
        Path(os.path.expanduser(antigravity_config))
        if antigravity_config
        else home / ".gemini" / "antigravity" / "mcp_config.json"
    )
    if not cfg.parent.is_dir() and (check or uninstall or skip_missing):
        return "SKIPPED", f"{cfg.parent} not found"
    data = _load_json(cfg) if cfg.is_file() else {}
    servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else {}

    desired = {
        "command": mcp_bin,
        "args": [],
        "env": {
            "BIFROST_BASE_URL": base_url,
            "NO_PROXY": DEFAULT_NO_PROXY,
            "no_proxy": DEFAULT_NO_PROXY,
        },
        "timeoutSeconds": 300,
    }
    if uninstall:
        if "bifrost-models" not in servers:
            return "SKIPPED", f"no bifrost-models entry in {cfg}"
        servers.pop("bifrost-models", None)
        data["mcpServers"] = servers
        if not dry_run:
            _backup_file(cfg)
            _atomic_write(cfg, json.dumps(data, indent=2) + "\n")
        return "REMOVED" if not dry_run else "DRY-RUN", f"removed bifrost-models from {cfg}"

    cur = servers.get("bifrost-models")
    if (
        isinstance(cur, dict)
        and cur.get("command") == mcp_bin
        and cur.get("args", []) == []
        and cur.get("timeoutSeconds") == 300
        and isinstance(cur.get("env"), dict)
        and cur["env"].get("BIFROST_BASE_URL") == base_url
        and _has_no_proxy_tokens(cur["env"].get("NO_PROXY"))
        and _has_no_proxy_tokens(cur["env"].get("no_proxy"))
    ):
        return "OK", f"{cfg} in sync"
    if check:
        state = "MISSING" if "bifrost-models" not in servers else "STALE"
        return state, f"{cfg} bifrost-models entry needs sync"
    if dry_run:
        return "DRY-RUN", f"would update {cfg}"
    merged = dict(cur) if isinstance(cur, dict) else {}
    existing_env = dict(merged["env"]) if isinstance(merged.get("env"), dict) else {}
    existing_env["BIFROST_BASE_URL"] = base_url
    existing_env["NO_PROXY"] = _merge_no_proxy(existing_env.get("NO_PROXY"))
    existing_env["no_proxy"] = _merge_no_proxy(existing_env.get("no_proxy"))
    merged["command"] = mcp_bin
    merged["args"] = []
    merged["env"] = existing_env
    merged["timeoutSeconds"] = 300
    servers["bifrost-models"] = merged
    data["mcpServers"] = servers
    _backup_file(cfg)
    _atomic_write(cfg, json.dumps(data, indent=2) + "\n")
    return "UPDATED", f"wired {cfg}"


def _preset_markers(preset_name: str) -> tuple[str, str]:
    return (
        f"# BEGIN BIFROST_MCP_PRESET:{preset_name} (managed by bifrost-install-clients)",
        f"# END BIFROST_MCP_PRESET:{preset_name}",
    )


def _find_block_bounds(lines: list[str], begin_marker: str, end_marker: str) -> tuple[int, int] | None:
    begin_idx: int | None = None
    found: tuple[int, int] | None = None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s == begin_marker:
            if begin_idx is not None or found is not None:
                raise ValueError(f"Malformed Codex config: duplicate managed marker {begin_marker!r}")
            begin_idx = i
        elif s == end_marker:
            if begin_idx is not None:
                found = (begin_idx, i)
                begin_idx = None
    if begin_idx is not None:
        raise ValueError(f"Malformed Codex config: unterminated managed marker {begin_marker!r} (missing END)")
    return found


def _strip_marked_block(text: str, begin_marker: str, end_marker: str) -> str:
    lines = text.splitlines(keepends=True)
    bounds = _find_block_bounds(lines, begin_marker, end_marker)
    if bounds is None:
        return text
    start, end = bounds
    out = lines[:start] + lines[end + 1 :]
    return "".join(out).rstrip() + ("\n" if "".join(out).strip() else "")


def discover_presets_dir(explicit: str | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(os.path.expanduser(explicit)).resolve())
    script_repo = Path(__file__).resolve().parent.parent / "presets" / "mcp"
    candidates.append(script_repo)
    candidates.append(Path(os.path.expanduser("~/.config/bifrost/mcp-presets")).resolve())
    for c in candidates:
        if c.is_dir():
            return c
    return None


def list_mcp_presets(presets_dir: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in sorted(presets_dir.glob("*.json")):
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(raw, dict) and isinstance(raw.get("servers"), dict):
            out.append(raw)
    return out


def load_mcp_preset(name: str, presets_dir: Path) -> dict[str, Any]:
    clean = str(name or "").strip()
    if not PRESET_NAME_RE.fullmatch(clean):
        raise ValueError(f"Invalid MCP preset name {name!r}: use [A-Za-z0-9][A-Za-z0-9_-]*.")
    p = (presets_dir / f"{clean}.json").resolve()
    if p.parent != presets_dir.resolve() or not p.is_file():
        avail = ", ".join(sorted(x.stem for x in presets_dir.glob("*.json"))) or "(none)"
        raise FileNotFoundError(f"Unknown MCP preset {clean!r} in {presets_dir}. Available: {avail}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("servers"), dict) or not data["servers"]:
        raise ValueError(f"Invalid MCP preset JSON in {p}: missing non-empty 'servers' object.")
    for srv_name, spec in data["servers"].items():
        if not isinstance(srv_name, str) or not srv_name.strip() or not isinstance(spec, dict):
            raise ValueError(f"Invalid server spec {srv_name!r} in preset {p}: expected object.")
    return data


def _toml_key(name: str) -> str:
    return name if re.match(r"\A[A-Za-z0-9_-]+\Z", name) else json.dumps(name)


def _render_codex_preset_block(preset_name: str, servers: dict[str, dict[str, Any]]) -> str:
    begin_m, end_m = _preset_markers(preset_name)
    blocks: list[str] = [begin_m]
    for srv_name, spec in servers.items():
        if not isinstance(spec, dict):
            continue
        lines = [f"[mcp_servers.{_toml_key(srv_name)}]"]
        transport = str(spec.get("transport") or ("http" if spec.get("url") else "stdio")).lower()
        if transport == "http" and spec.get("url"):
            lines.append(f"url = {json.dumps(str(spec['url']))}")
        elif spec.get("command"):
            lines.append(f"command = {json.dumps(str(spec['command']))}")
            args = spec.get("args")
            if isinstance(args, list) and args:
                lines.append("args = [" + ", ".join(json.dumps(str(a)) for a in args) + "]")
        env_vars = spec.get("env_vars")
        if isinstance(env_vars, list) and env_vars:
            lines.append("env_vars = [" + ", ".join(json.dumps(str(e)) for e in env_vars) + "]")
        if isinstance(spec.get("startup_timeout_sec"), int):
            lines.append(f"startup_timeout_sec = {int(spec['startup_timeout_sec'])}")
        if isinstance(spec.get("tool_timeout_sec"), int):
            lines.append(f"tool_timeout_sec = {int(spec['tool_timeout_sec'])}")
        enabled_tools = spec.get("enabled_tools")
        if isinstance(enabled_tools, list) and enabled_tools:
            lines.append("enabled_tools = [" + ", ".join(json.dumps(str(t)) for t in enabled_tools) + "]")
        req = bool(spec.get("required", False))
        lines.append(f"required = {'true' if req else 'false'}")
        if spec.get("enabled") is False:
            lines.append("enabled = false")
        blocks.append("\n".join(lines))
    blocks.append(end_m)
    return "\n\n".join(blocks) + "\n"


def _render_json_server_entry(client: str, spec: dict[str, Any]) -> dict[str, Any]:
    transport = str(spec.get("transport") or ("http" if spec.get("url") else "stdio")).lower()
    entry: dict[str, Any] = {}
    if transport == "http" and spec.get("url"):
        if client == "claude-code":
            entry["type"] = "http"
            entry["url"] = str(spec["url"])
        elif client == "antigravity":
            entry["serverUrl"] = str(spec["url"])
        else:
            entry["httpUrl"] = str(spec["url"])
    elif spec.get("command"):
        entry["command"] = str(spec["command"])
        entry["args"] = [str(a) for a in (spec.get("args") or [])]
        if isinstance(spec.get("tool_timeout_sec"), int) and client == "antigravity":
            entry["timeoutSeconds"] = int(spec["tool_timeout_sec"])
    return entry


def sync_mcp_preset_codex(
    home: Path,
    preset_name: str,
    servers: dict[str, dict[str, Any]],
    *,
    check: bool,
    dry_run: bool,
    uninstall: bool,
    skip_missing: bool,
) -> tuple[str, str]:
    cdir = home / ".codex"
    cfg = cdir / "config.toml"
    if not cdir.is_dir() and (check or uninstall or skip_missing):
        return "SKIPPED", f"{cdir} not found"
    existing = cfg.read_text(encoding="utf-8") if cfg.is_file() else ""
    begin_m, end_m = _preset_markers(preset_name)
    lines = existing.splitlines(keepends=True)
    bounds = _find_block_bounds(lines, begin_m, end_m)
    has_block = bounds is not None

    if uninstall:
        if not has_block:
            return "SKIPPED", f"no managed preset '{preset_name}' in {cfg}"
        updated = _strip_marked_block(existing, begin_m, end_m)
        if not dry_run:
            _backup_file(cfg)
            _atomic_write(cfg, updated)
        return ("DRY-RUN" if dry_run else "REMOVED"), f"removed preset '{preset_name}' from {cfg}"

    outside_text = _strip_marked_block(existing, begin_m, end_m) if has_block else existing
    outside_lines = outside_text.splitlines(keepends=True)
    manual_conflicts = [
        srv for srv in servers if _has_toml_table(outside_lines, f"[mcp_servers.{_toml_key(srv)}]")
    ]
    if manual_conflicts and not has_block:
        parsed_manual = _parse_codex_mcp_servers(cfg)
        mismatches: list[str] = []
        for srv, spec in servers.items():
            cur = parsed_manual.get(srv)
            if not isinstance(cur, dict):
                mismatches.append(srv)
                continue
            bad = False
            if spec.get("url") and cur.get("url") != str(spec["url"]):
                bad = True
            if spec.get("command") and cur.get("command") != str(spec["command"]):
                bad = True
            if isinstance(spec.get("args"), list) and cur.get("args", []) != [str(a) for a in spec["args"]]:
                bad = True
            if isinstance(spec.get("env_vars"), list) and cur.get("env_vars", []) != [str(e) for e in spec["env_vars"]]:
                bad = True
            if isinstance(spec.get("enabled_tools"), list) and cur.get("enabled_tools") != spec["enabled_tools"]:
                bad = True
            if spec.get("enabled") is False and cur.get("enabled") is not False:
                bad = True
            if bad:
                mismatches.append(srv)
        if not mismatches:
            return "OK", f"{cfg} already defines matching manual section(s): {', '.join(manual_conflicts)}"
        return (
            "STALE",
            f"{cfg} manual section(s) differ on {', '.join(mismatches)} (preserved; update manually)",
        )
    if manual_conflicts:
        return "STALE", f"{cfg} has both manual and managed sections for: {', '.join(manual_conflicts)}"

    desired_block = _render_codex_preset_block(preset_name, servers)
    if has_block:
        assert bounds is not None
        start, end = bounds
        current_block = "".join(lines[start : end + 1])
        if current_block == desired_block:
            return "OK", f"{cfg} preset '{preset_name}' in sync"
        if check:
            return "STALE", f"{cfg} preset '{preset_name}' needs sync"
        if dry_run:
            return "DRY-RUN", f"would update preset '{preset_name}' in {cfg}"
        updated = "".join(lines[:start]) + desired_block + "".join(lines[end + 1 :])
        _backup_file(cfg)
        _atomic_write(cfg, updated)
        return "UPDATED", f"updated preset '{preset_name}' in {cfg}"

    base_text = existing.rstrip()
    sep = "\n\n" if base_text.strip() else ""
    updated = (base_text + sep + desired_block) if base_text.strip() else desired_block
    if check:
        return "MISSING", f"{cfg} preset '{preset_name}' missing"
    if dry_run:
        return "DRY-RUN", f"would wire preset '{preset_name}' into {cfg}"
    _backup_file(cfg)
    _atomic_write(cfg, updated)
    return "UPDATED", f"wired preset '{preset_name}' into {cfg}"


def _json_mcp_config_path(client: str, home: Path, antigravity_config: str | None) -> Path:
    if client == "claude-code":
        return home / ".claude.json"
    if client == "qwen-code":
        return home / ".qwen" / "settings.json"
    if client == "antigravity":
        return (
            Path(os.path.expanduser(antigravity_config))
            if antigravity_config
            else home / ".gemini" / "antigravity" / "mcp_config.json"
        )
    raise ValueError(f"Unsupported JSON MCP client: {client!r}")


def sync_mcp_preset_json(
    client: str,
    home: Path,
    preset_name: str,
    servers: dict[str, dict[str, Any]],
    *,
    antigravity_config: str | None,
    check: bool,
    dry_run: bool,
    uninstall: bool,
    skip_missing: bool,
) -> tuple[str, str]:
    cfg = _json_mcp_config_path(client, home, antigravity_config)
    parent_exists = cfg.is_file() if client == "claude-code" else cfg.parent.is_dir()
    if not parent_exists and (check or uninstall or skip_missing):
        return "SKIPPED", f"{cfg if client == 'claude-code' else cfg.parent} not found"
    data = _load_json(cfg) if cfg.is_file() else {}
    raw_ms = data.get("mcpServers")
    if raw_ms is None:
        ms: dict[str, Any] = {}
    elif isinstance(raw_ms, dict):
        ms = dict(raw_ms)
    else:
        raise ValueError(f"Expected 'mcpServers' JSON object in {cfg}")

    if uninstall:
        removed = [k for k in servers if k in ms]
        if not removed:
            return "SKIPPED", f"no servers from preset '{preset_name}' in {cfg}"
        for k in removed:
            ms.pop(k, None)
        data["mcpServers"] = ms
        if not dry_run:
            _backup_file(cfg)
            _atomic_write(cfg, json.dumps(data, indent=2) + "\n")
        return ("DRY-RUN" if dry_run else "REMOVED"), f"removed {', '.join(removed)} from {cfg}"

    transport_keys = ("command", "args", "url", "serverUrl", "httpUrl", "type")
    diffs: list[str] = []
    missing_all = True
    desired_map: dict[str, dict[str, Any]] = {}
    for srv_name, spec in servers.items():
        desired = _render_json_server_entry(client, spec)
        desired_map[srv_name] = desired
        cur = ms.get(srv_name)
        if srv_name in ms:
            missing_all = False
        stale_transport = isinstance(cur, dict) and any(k in cur and k not in desired for k in transport_keys)
        if not isinstance(cur, dict) or stale_transport or any(cur.get(k) != v for k, v in desired.items()):
            diffs.append(srv_name)

    if not diffs:
        return "OK", f"{cfg} preset '{preset_name}' in sync"
    if check:
        return ("MISSING" if missing_all else "STALE"), f"{cfg} preset '{preset_name}' differs on: {', '.join(diffs)}"
    if dry_run:
        return "DRY-RUN", f"would wire preset '{preset_name}' ({', '.join(diffs)}) into {cfg}"

    for srv_name, desired in desired_map.items():
        cur = ms.get(srv_name)
        merged = dict(cur) if isinstance(cur, dict) else {}
        for tk in transport_keys:
            if tk not in desired:
                merged.pop(tk, None)
        merged.update(desired)
        ms[srv_name] = merged
    data["mcpServers"] = ms
    _backup_file(cfg)
    _atomic_write(cfg, json.dumps(data, indent=2) + "\n")
    return "UPDATED", f"wired preset '{preset_name}' into {cfg}"


def _parse_codex_mcp_servers(cfg_path: Path) -> dict[str, dict[str, Any]]:
    if not cfg_path.is_file():
        return {}
    text = cfg_path.read_text(encoding="utf-8")
    if tomllib is not None:
        raw = tomllib.loads(text)
        ms = raw.get("mcp_servers")
        return {str(k): v for k, v in ms.items() if isinstance(v, dict)} if isinstance(ms, dict) else {}
    # Minimal Python 3.10 fallback for [mcp_servers.<name>] tables
    out: dict[str, dict[str, Any]] = {}
    cur_name: str | None = None
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("#"):
            continue
        if ln.startswith("[") and ln.endswith("]"):
            hdr = ln[1:-1].strip()
            if hdr.startswith("mcp_servers.") and hdr.count(".") == 1:
                cur_name = hdr.split(".", 1)[1].strip('"')
                out.setdefault(cur_name, {})
            else:
                cur_name = None
        elif cur_name and "=" in ln:
            k, v = [x.strip() for x in ln.split("=", 1)]
            if v in ("true", "false"):
                out[cur_name][k] = v == "true"
            elif v.startswith('"') or v.startswith("["):
                try:
                    out[cur_name][k] = json.loads(v)
                except Exception:
                    pass
    return out


def _load_client_mcp_servers(client: str, home: Path, antigravity_config: str | None) -> tuple[Path, dict[str, dict[str, Any]]]:
    if client == "codex":
        p = home / ".codex" / "config.toml"
        return p, _parse_codex_mcp_servers(p)
    p = _json_mcp_config_path(client, home, antigravity_config)
    if not p.is_file():
        return p, {}
    data = _load_json(p)
    ms = data.get("mcpServers")
    return p, ({str(k): v for k, v in ms.items() if isinstance(v, dict)} if isinstance(ms, dict) else {})


def _is_loopback_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _parse_mcp_json_or_sse(body: str) -> dict[str, Any] | None:
    stripped = body.strip()
    if not stripped:
        return None
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None
    for ln in stripped.splitlines():
        if ln.startswith("data:"):
            payload = ln[5:].strip()
            if payload.startswith("{"):
                try:
                    obj = json.loads(payload)
                    if isinstance(obj, dict):
                        return obj
                except Exception:
                    continue
    return None


def _effective_tool_count(raw_tools: list[str] | None, spec: dict[str, Any]) -> int | None:
    enabled = spec.get("enabled_tools")
    disabled = spec.get("disabled_tools")
    if raw_tools is None:
        if isinstance(enabled, list):
            dis = set(str(x) for x in disabled) if isinstance(disabled, list) else set()
            return len([t for t in enabled if str(t) not in dis])
        return None
    names = list(raw_tools)
    if isinstance(enabled, list):
        allow = set(str(x) for x in enabled)
        names = [n for n in names if n in allow]
    if isinstance(disabled, list):
        deny = set(str(x) for x in disabled)
        names = [n for n in names if n not in deny]
    return len(names)


def probe_single_mcp(name: str, spec: dict[str, Any], *, timeout_s: float = 5.0) -> dict[str, Any]:
    """Read-only live MCP handshake + tools/list probe."""
    if spec.get("enabled") is False:
        return {"name": name, "status": "DISABLED", "ms": 0, "raw_tools": None, "effective_tools": 0, "detail": "enabled=false"}
    if name == "node_repl":
        return {"name": name, "status": "INTERNAL", "ms": 0, "raw_tools": None, "effective_tools": None, "detail": "client-internal runtime"}

    url = spec.get("url") or spec.get("serverUrl") or spec.get("httpUrl")
    cmd = spec.get("command")
    init_msg = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "bifrost-mcp-probe", "version": "1.9.0"},
        },
    }
    t0 = time.monotonic()

    if isinstance(url, str) and url.strip():
        opener = _DIRECT_OPENER if _is_loopback_url(url) else urllib.request.build_opener()
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": MCP_PROBE_UA,
        }
        req = urllib.request.Request(url.strip(), data=json.dumps(init_msg).encode("utf-8"), headers=headers, method="POST")
        try:
            with opener.open(req, timeout=timeout_s) as resp:
                body = resp.read(65536).decode("utf-8", errors="replace")
                sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
            raw_tools: list[str] | None = None
            # Best-effort follow-up tools/list
            t_headers = dict(headers)
            if sid:
                t_headers["Mcp-Session-Id"] = sid
            t_req = urllib.request.Request(
                url.strip(),
                data=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).encode("utf-8"),
                headers=t_headers,
                method="POST",
            )
            try:
                with opener.open(t_req, timeout=max(1.0, timeout_s / 2)) as tresp:
                    tbody = tresp.read(131072).decode("utf-8", errors="replace")
                parsed = _parse_mcp_json_or_sse(tbody)
                if parsed and isinstance(parsed.get("result"), dict) and isinstance(parsed["result"].get("tools"), list):
                    raw_tools = [str(t.get("name")) for t in parsed["result"]["tools"] if isinstance(t, dict) and t.get("name")]
            except Exception:
                pass
            ms = int((time.monotonic() - t0) * 1000)
            eff = _effective_tool_count(raw_tools, spec)
            return {
                "name": name,
                "status": "OK",
                "ms": ms,
                "raw_tools": len(raw_tools) if raw_tools is not None else None,
                "effective_tools": eff,
                "detail": url.strip(),
            }
        except urllib.error.HTTPError as exc:
            ms = int((time.monotonic() - t0) * 1000)
            if exc.code in (401, 403):
                eff = _effective_tool_count(None, spec)
                return {
                    "name": name,
                    "status": "AUTH_REQUIRED",
                    "ms": ms,
                    "raw_tools": None,
                    "effective_tools": eff,
                    "detail": f"HTTP {exc.code} ({exc.reason})",
                }
            return {"name": name, "status": "ERR", "ms": ms, "raw_tools": None, "effective_tools": None, "detail": f"HTTP {exc.code} ({exc.reason})"}
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return {"name": name, "status": "ERR", "ms": ms, "raw_tools": None, "effective_tools": None, "detail": f"{type(exc).__name__}: {exc}"}

    if isinstance(cmd, str) and cmd.strip():
        resolved = shutil.which(cmd.strip())
        if not resolved:
            return {"name": name, "status": "MISSING_BIN", "ms": 0, "raw_tools": None, "effective_tools": None, "detail": f"command not found: {cmd}"}
        argv = [resolved] + [str(a) for a in (spec.get("args") or [])]
        proc_env = os.environ.copy()
        proc_env.setdefault("NO_PROXY", DEFAULT_NO_PROXY)
        proc_env.setdefault("no_proxy", DEFAULT_NO_PROXY)
        if isinstance(spec.get("env"), dict):
            for ek, ev in spec["env"].items():
                if isinstance(ek, str) and isinstance(ev, str):
                    proc_env[ek] = ev
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=proc_env,
                bufsize=0,
            )
            assert proc.stdin and proc.stdout
            proc.stdin.write((json.dumps(init_msg) + "\n").encode("utf-8"))
            proc.stdin.write((json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode("utf-8"))
            proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n").encode("utf-8"))
            proc.stdin.flush()
            deadline = time.monotonic() + timeout_s
            got_init = False
            raw_tools_list: list[str] | None = None
            out_fd = proc.stdout.fileno()
            buf = bytearray()
            while time.monotonic() < deadline and raw_tools_list is None:
                rem = max(0.05, deadline - time.monotonic())
                ready, _, _ = select.select([out_fd], [], [], rem)
                if not ready:
                    break
                chunk = os.read(out_fd, 65536)
                if not chunk:
                    break
                buf.extend(chunk)
                while b"\n" in buf:
                    raw_ln, _, rest = buf.partition(b"\n")
                    buf = bytearray(rest)
                    try:
                        msg = json.loads(raw_ln.decode("utf-8", errors="replace"))
                    except Exception:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("id") == 1 and "result" in msg:
                        got_init = True
                    elif msg.get("id") == 2 and isinstance(msg.get("result"), dict) and isinstance(msg["result"].get("tools"), list):
                        raw_tools_list = [str(t.get("name")) for t in msg["result"]["tools"] if isinstance(t, dict) and t.get("name")]
            ms = int((time.monotonic() - t0) * 1000)
            if got_init or raw_tools_list is not None:
                eff = _effective_tool_count(raw_tools_list, spec)
                return {
                    "name": name,
                    "status": "OK",
                    "ms": ms,
                    "raw_tools": len(raw_tools_list) if raw_tools_list is not None else None,
                    "effective_tools": eff,
                    "detail": cmd.strip(),
                }
            return {"name": name, "status": "ERR", "ms": ms, "raw_tools": None, "effective_tools": None, "detail": "no MCP initialize response before timeout"}
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return {"name": name, "status": "ERR", "ms": ms, "raw_tools": None, "effective_tools": None, "detail": f"{type(exc).__name__}: {exc}"}
        finally:
            if proc is not None:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass

    return {"name": name, "status": "ERR", "ms": 0, "raw_tools": None, "effective_tools": None, "detail": "missing command/url"}


def check_client_mcps(
    targets: list[str],
    home: Path,
    *,
    antigravity_config: str | None,
    timeout_s: float = 5.0,
    strict: bool = False,
) -> int:
    had_err = False
    for client in targets:
        cfg_path, servers = _load_client_mcp_servers(client, home, antigravity_config)
        if not cfg_path.is_file():
            print(f"[SKIPPED] {client:12s} {cfg_path} not found")
            continue
        if not servers:
            print(f"[EMPTY  ] {client:12s} no MCP servers in {cfg_path}")
            continue
        print(f"=== MCP Probe: {client} ({cfg_path}) ===")
        total_eff = 0
        unknown_counts = 0
        for srv_name in sorted(servers.keys()):
            res = probe_single_mcp(srv_name, servers[srv_name], timeout_s=timeout_s)
            st = res["status"]
            if st in ("ERR", "MISSING_BIN"):
                had_err = True
            eff = res["effective_tools"]
            raw = res["raw_tools"]
            if isinstance(eff, int):
                total_eff += eff
            elif st in ("OK", "AUTH_REQUIRED"):
                unknown_counts += 1
            if raw is not None and eff is not None and raw != eff:
                t_str = f"tools={eff}/{raw}"
            elif eff is not None:
                t_str = f"tools={eff}"
            else:
                t_str = "tools=?"
            print(f"  [{st:13s}] {srv_name:18s} {res['ms']:5d}ms {t_str:12s} {res['detail']}")
        suffix = f" (+{unknown_counts} server(s) with uncounted tools)" if unknown_counts else ""
        print(f"  Total active MCP tools ({client}): {total_eff}{suffix}")
        if total_eff >= MCP_TOOL_BUDGET_WARN:
            print(
                f"  [WARN] Active MCP tool count ({total_eff}) approaches/exceeds Codex's ~{MCP_TOOL_BUDGET_DEFER}-tool "
                "deferred threshold; trim noisy servers with `enabled_tools`."
            )
    return 1 if (strict and had_err) else 0


def load_client_manifest(manifest_path: str | Path | None = None) -> dict[str, Any]:
    """Load the declarative `presets/clients.json` manifest (Zero Dead JSON)."""
    candidates: list[Path] = []
    if manifest_path:
        candidates.append(Path(os.path.expanduser(str(manifest_path))))
    here = Path(__file__).resolve().parent
    candidates.extend([
        here.parent / "presets" / "clients.json",
        Path(os.path.expanduser("~/.config/bifrost/clients.json")),
    ])
    for cand in candidates:
        if cand.is_file():
            data = json.loads(cand.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("clients"), dict):
                return data
    return {"schema_version": 1, "clients": {}}


def format_mcp_snippets(
    clients: list[str],
    *,
    mcp_bin: str,
    http_url: str = "http://127.0.0.1:8089/mcp",
    manifest_path: str | Path | None = None,
) -> str:
    """Emit zero-mutation copy-paste MCP snippets and native CLI commands driven by `presets/clients.json`."""
    manifest = load_client_manifest(manifest_path)
    cm = manifest.get("clients") or {}
    lines: list[str] = ["# Bifrost MCP Integration Snippets (read-only; generated from presets/clients.json)"]
    for cid in clients:
        meta = cm.get(cid) if isinstance(cm.get(cid), dict) else {}
        cfg_path = str(meta.get("mcp_config") or "(see client docs)")
        fmt = str(meta.get("mcp_format") or "json")
        lines.append(f"\n## {cid} ({fmt}: {cfg_path})")
        if cid == "claude-code":
            lines.append(f"# Native CLI (stdio): claude mcp add bifrost-models -- {mcp_bin}")
            lines.append(f"# Native CLI (HTTP):  claude mcp add --transport http bifrost-models {http_url}")
        elif cid == "codex":
            lines.append(f"# Native CLI (stdio): codex mcp add bifrost-models -- {mcp_bin}")
            lines.append(f"[mcp_servers.bifrost-models]\ncommand = \"{mcp_bin}\"\nenabled = true")
        else:
            snippet = {"mcpServers": {"bifrost-models": {"command": mcp_bin, "args": []}}}
            lines.append(json.dumps(snippet, indent=2))
    return "\n".join(lines) + "\n"


def _default_mcp_bin() -> str:
    for env_key in ("BIFROST_BIN_DIR", "AGENT_BIN_DIR"):
        bdir = os.environ.get(env_key, "").strip()
        if bdir:
            return os.path.abspath(os.path.join(os.path.expanduser(bdir), "bifrost-mcp-server"))
    for pref_key in ("BIFROST_PREFIX", "PREFIX"):
        pref = os.environ.get(pref_key, "").strip()
        if pref:
            return os.path.abspath(os.path.join(os.path.expanduser(pref), "bin", "bifrost-mcp-server"))
    found = shutil.which("bifrost-mcp-server")
    if found:
        return os.path.abspath(found)
    return os.path.expanduser("~/.local/bin/bifrost-mcp-server")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Idempotently wire or check the 4 supported Bifrost clients (codex, claude-code, qwen-code, antigravity)."
    )
    ap.add_argument(
        "--client",
        default="all",
        help="Comma-separated clients (codex,claude-code,qwen-code,antigravity) or 'all' (default).",
    )
    ap.add_argument("--home", default=os.path.expanduser("~"), help="Target home directory (default: ~).")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"Bifrost gateway URL (default: {DEFAULT_BASE_URL}).")
    ap.add_argument(
        "--mcp-bin",
        default=_default_mcp_bin(),
        help="Absolute path to bifrost-mcp-server executable.",
    )
    ap.add_argument("--antigravity-config", default=None, help="Explicit Antigravity mcp_config.json path.")
    ap.add_argument(
        "--mcp-preset",
        default=None,
        help="Comma-separated domain MCP preset name(s) from presets/mcp/ (or 'list' to show available presets).",
    )
    ap.add_argument("--presets-dir", default=None, help="Explicit directory containing MCP preset JSON files.")
    ap.add_argument("--check-mcp", action="store_true", help="Live read-only MCP handshake + tools/list smoke probe.")
    ap.add_argument("--probe-timeout", type=float, default=5.0, help="Per-server timeout in seconds for --check-mcp (default: 5.0).")
    ap.add_argument("--strict", action="store_true", help="With --check-mcp, exit 1 if any enabled MCP returns ERR or MISSING_BIN.")
    ap.add_argument("--create-missing", action="store_true", help="Create missing client directories even with --client all.")
    ap.add_argument("--check", action="store_true", help="Report OK/MISSING/STALE/SKIPPED without writing.")
    ap.add_argument("--dry-run", action="store_true", help="Preview changes without writing files.")
    ap.add_argument("--emit-snippet", action="store_true", help="Emit zero-mutation MCP config snippets / native `mcp add` commands from presets/clients.json.")
    ap.add_argument("--uninstall", action="store_true", help="Remove Bifrost entries (or named --mcp-preset) managed by this installer.")
    args = ap.parse_args(argv)

    is_all = args.client.strip().lower() == "all"
    if is_all:
        targets = list(SUPPORTED_CLIENTS)
    else:
        targets = [c.strip().lower() for c in args.client.split(",") if c.strip()]
        bad = [c for c in targets if c not in SUPPORTED_CLIENTS]
        if bad:
            print(f"Error: unsupported client(s): {', '.join(bad)} (choose from {', '.join(SUPPORTED_CLIENTS)})", file=sys.stderr)
            return 2

    home = Path(os.path.expanduser(args.home)).resolve()
    base_url = args.base_url.rstrip("/")
    mcp_bin = str(Path(os.path.expanduser(args.mcp_bin)).resolve())
    if args.emit_snippet:
        sys.stdout.write(format_mcp_snippets(targets, mcp_bin=mcp_bin))
        return 0
    skip_missing = is_all and not args.create_missing

    if args.check_mcp:
        return check_client_mcps(
            targets,
            home,
            antigravity_config=args.antigravity_config,
            timeout_s=args.probe_timeout,
            strict=args.strict,
        )

    if args.mcp_preset:
        pdir = discover_presets_dir(args.presets_dir)
        if pdir is None:
            print("Error: could not locate presets/mcp directory (pass --presets-dir).", file=sys.stderr)
            return 2
        raw_req = args.mcp_preset.strip()
        if raw_req.lower() == "list":
            for item in list_mcp_presets(pdir):
                srvs = ",".join(sorted((item.get("servers") or {}).keys()))
                print(f"- {item.get('preset', '?'):18s} [{item.get('domain', '')}] servers={srvs} — {item.get('description', '')}")
            return 0
        preset_names = [x.strip() for x in raw_req.split(",") if x.strip()]
        drift = 0
        for pname in preset_names:
            preset_data = load_mcp_preset(pname, pdir)
            srvs = preset_data["servers"]
            for client in targets:
                if client == "codex":
                    st, msg = sync_mcp_preset_codex(
                        home,
                        pname,
                        srvs,
                        check=args.check,
                        dry_run=args.dry_run,
                        uninstall=args.uninstall,
                        skip_missing=skip_missing,
                    )
                else:
                    st, msg = sync_mcp_preset_json(
                        client,
                        home,
                        pname,
                        srvs,
                        antigravity_config=args.antigravity_config,
                        check=args.check,
                        dry_run=args.dry_run,
                        uninstall=args.uninstall,
                        skip_missing=skip_missing,
                    )
                print(f"[{st:7s}] {client:12s} [{pname}] {msg}")
                if args.check and st in ("MISSING", "STALE"):
                    drift += 1
        return 1 if (args.check and drift) else 0

    drift = 0

    for client in targets:
        if client == "codex":
            st, msg = sync_codex(
                home, base_url=base_url, mcp_bin=mcp_bin, check=args.check, dry_run=args.dry_run, uninstall=args.uninstall, skip_missing=skip_missing
            )
        elif client == "claude-code":
            st, msg = sync_claude(
                home, base_url=base_url, check=args.check, dry_run=args.dry_run, uninstall=args.uninstall, skip_missing=skip_missing
            )
        elif client == "qwen-code":
            st, msg = sync_qwen(
                home, check=args.check, dry_run=args.dry_run, uninstall=args.uninstall, skip_missing=skip_missing
            )
        else:
            st, msg = sync_antigravity(
                home,
                base_url=base_url,
                mcp_bin=mcp_bin,
                antigravity_config=args.antigravity_config,
                check=args.check,
                dry_run=args.dry_run,
                uninstall=args.uninstall,
                skip_missing=skip_missing,
            )
        print(f"[{st:7s}] {client:12s} {msg}")
        if args.check and st in ("MISSING", "STALE"):
            drift += 1

    return 1 if (args.check and drift) else 0


if __name__ == "__main__":
    raise SystemExit(main())
