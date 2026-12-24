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
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

SUPPORTED_CLIENTS = ("codex", "claude-code", "qwen-code", "antigravity")
DEFAULT_BASE_URL = os.environ.get("BIFROST_BASE_URL", "http://127.0.0.1:8088").rstrip("/")
DEFAULT_NO_PROXY = "127.0.0.1,localhost,::1"
CODEX_BEGIN = "# BEGIN BIFROST_CLIENT (managed by bifrost-install-clients)"
CODEX_END = "# END BIFROST_CLIENT"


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
        default=os.path.expanduser("~/.local/bin/bifrost-mcp-server"),
        help="Absolute path to bifrost-mcp-server executable.",
    )
    ap.add_argument("--antigravity-config", default=None, help="Explicit Antigravity mcp_config.json path.")
    ap.add_argument("--create-missing", action="store_true", help="Create missing client directories even with --client all.")
    ap.add_argument("--check", action="store_true", help="Report OK/MISSING/STALE/SKIPPED without writing.")
    ap.add_argument("--dry-run", action="store_true", help="Preview changes without writing files.")
    ap.add_argument("--uninstall", action="store_true", help="Remove Bifrost entries managed by this installer.")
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
    skip_missing = is_all and not args.create_missing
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
