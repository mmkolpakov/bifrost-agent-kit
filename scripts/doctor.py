#!/usr/bin/env python3
"""Health, permissions, NO_PROXY, gateway, budget, and cache diagnostics for Bifrost Agent Kit."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BIFROST_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "bifrost",
)
BIFROST_URL = os.environ.get("BIFROST_BASE_URL", "http://127.0.0.1:8088").rstrip("/")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check_mode(path: str, expected_max: int = 0o600) -> bool:
    if not os.path.exists(path):
        print(f"[SKIP] {path} (not present)")
        return True
    mode = stat.S_IMODE(os.stat(path).st_mode)
    if mode & ~expected_max:
        print(f"[WARN] {path} has mode {oct(mode)} (expected <= {oct(expected_max)})")
        return False
    print(f"[OK]   {path} (mode {oct(mode)[2:]})")
    return True


def check_systemd(unit: str) -> None:
    en = subprocess.run(["systemctl", "--user", "is-enabled", unit], capture_output=True, text=True).stdout.strip()
    ac = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True).stdout.strip()
    tag = "OK" if ac == "active" else "WARN"
    print(f"[{tag}] systemd {unit}: enabled={en or 'unknown'}, active={ac or 'unknown'}")


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(q * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


def check_provider_reachability(config_path: str, *, timeout_s: float = 1.5) -> list[str]:
    """Check configured Bifrost loopback provider base_urls (e.g. unreachable 127.0.0.1:8080)."""
    warnings: list[str] = []
    if not os.path.isfile(config_path):
        return warnings
    try:
        with open(config_path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except Exception:
        return warnings
    providers = cfg.get("providers") if isinstance(cfg, dict) else None
    if not isinstance(providers, dict):
        return warnings
    for pname, prec in sorted(providers.items()):
        if not isinstance(prec, dict):
            continue
        net = prec.get("network_config")
        net_dict = net if isinstance(net, dict) else {}
        base_url = str(net_dict.get("base_url") or prec.get("base_url") or "").strip()
        if not base_url:
            continue
        try:
            parsed = urllib.parse.urlparse(base_url)
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError:
            warnings.append(f"Provider '{pname}' has malformed base_url ({base_url})")
            continue
        if not host:
            continue
        # Only TCP-probe loopback providers synchronously so doctor stays fast and offline-safe
        if host in ("127.0.0.1", "localhost", "::1"):
            try:
                with socket.create_connection((host, port), timeout=timeout_s):
                    pass
            except OSError:
                warnings.append(
                    f"Provider '{pname}' loopback base_url ({base_url}) is currently unreachable "
                    "(ignore if on-demand, otherwise start the local service or remove dead entry)"
                )
    return warnings


def _is_anthropic_model_ref(model: str) -> bool:
    low = (model or "").strip().lower()
    return (
        "anthropic" in low
        or "/claude-" in low
        or low.startswith("claude-")
    )


def _parse_codex_fallback(text: str) -> tuple[str, str, str]:
    """Minimal Python 3.10 TOML scanner for top-level model/model_provider/model_catalog_json and [model_providers.<name>].wire_api."""
    section = ""
    top_model = ""
    top_provider = ""
    top_wire = ""
    top_catalog = ""
    provider_wires: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]") and not line.startswith("[["):
            section = line[1:-1].strip()
            continue
        m_kv = re.match(r"""^([A-Za-z0-9_-]+)\s*=\s*["']([^"']*)["']""", line)
        if not m_kv:
            continue
        k, v = m_kv.group(1), m_kv.group(2).strip()
        if not section:
            if k == "model":
                top_model = v
            elif k == "model_provider":
                top_provider = v
            elif k == "wire_api":
                top_wire = v.lower()
            elif k == "model_catalog_json":
                top_catalog = v
        elif k == "wire_api" and section.startswith("model_providers."):
            pname = section[len("model_providers."):].strip().strip('"').strip("'")
            provider_wires[pname] = v.lower()
    effective_wire = provider_wires.get(top_provider, top_wire) or "responses"
    return top_model, effective_wire, top_catalog


def _parse_codex_wire_fallback(text: str) -> tuple[str, str]:
    """Backward-compatible 2-tuple wrapper returning (model, effective_wire)."""
    mod, wire, _cat = _parse_codex_fallback(text)
    return mod, wire


def check_codex_config(codex_config_path: str) -> list[str]:
    """Check ~/.codex/config.toml for missing model_catalog_json and Anthropic-over-responses misrouting."""
    warnings: list[str] = []
    if not os.path.isfile(codex_config_path):
        return warnings
    try:
        with open(codex_config_path, "rb") as fh:
            raw_bytes = fh.read()
    except Exception:
        return warnings

    text = raw_bytes.decode("utf-8", errors="replace")
    try:
        import tomllib  # Python 3.11+ stdlib
        doc = tomllib.loads(text)
    except ImportError:
        doc = None
    except Exception as exc:
        warnings.append(f"{codex_config_path} failed TOML parse: {exc}")
        return warnings

    if isinstance(doc, dict):
        mod = str(doc.get("model") or "").strip()
        catalog_raw = str(doc.get("model_catalog_json") or "").strip()
        prov_name = str(doc.get("model_provider") or "").strip()
        providers = doc.get("model_providers")
        wire = str(doc.get("wire_api") or "").strip().lower()
        if prov_name and isinstance(providers, dict) and isinstance(providers.get(prov_name), dict):
            wire = str(providers[prov_name].get("wire_api") or wire).strip().lower()
        # Codex CLI defaults to wire_api="responses" when unset
        effective_wire = wire or "responses"
    else:
        mod, effective_wire, catalog_raw = _parse_codex_fallback(text)

    if catalog_raw:
        expanded = os.path.expandvars(os.path.expanduser(catalog_raw))
        cat_path = expanded if os.path.isabs(expanded) else os.path.join(os.path.dirname(os.path.abspath(codex_config_path)), expanded)
        if not os.path.isfile(cat_path):
            warnings.append(
                f"{codex_config_path} points model_catalog_json to missing file '{cat_path}' "
                "(run `bifrost-sync-codex-catalog`)"
            )

    if mod and _is_anthropic_model_ref(mod) and effective_wire == "responses":
        warnings.append(
            f"{codex_config_path} routes Anthropic model '{mod}' via wire_api='responses' "
            "(causes max_output_tokens failures; switch default model to an OpenAI-wire model)"
        )
    return warnings


check_codex_wire_compatibility = check_codex_config


def _no_proxy_covers_host(no_proxy_raw: str, host: str) -> bool:
    target = host.strip().lower().strip("[]")
    for raw_tok in (no_proxy_raw or "").split(","):
        tok = raw_tok.strip().lower()
        if not tok:
            continue
        if tok == "*":
            return True
        if tok.startswith("["):
            tok_host = tok[1:].split("]", 1)[0]
        elif tok.count(":") == 1:
            tok_host = tok.split(":", 1)[0]
        else:
            tok_host = tok
        if tok_host == target:
            return True
    return False


def check_client_gateway_configs(
    home: str | None = None,
    *,
    timeout_s: float = 0.5,
    env_override: dict[str, str] | None = None,
) -> list[str]:
    """Validate Claude Code (strict JSON) and OpenCode (JSONC-tolerant) loopback gateway URLs and NO_PROXY."""
    base = os.path.expanduser(home or "~")
    ambient = dict(os.environ if env_override is None else env_override)
    warnings: list[str] = []
    targets: list[tuple[str, str, dict[str, str]]] = []  # (label, url, merged_env)

    claude_path = os.path.join(base, ".claude", "settings.json")
    if os.path.isfile(claude_path):
        try:
            with open(claude_path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except json.JSONDecodeError as exc:
            warnings.append(f"{claude_path} contains invalid JSON ({exc})")
            doc = None
        except OSError:
            doc = None
        if isinstance(doc, dict):
            cenv = doc.get("env") if isinstance(doc.get("env"), dict) else {}
            merged = dict(ambient)
            for k, v in cenv.items():
                if isinstance(k, str) and isinstance(v, str):
                    merged[k] = v
            url = str(cenv.get("ANTHROPIC_BASE_URL") or "").strip()
            if url:
                targets.append((f"{claude_path} (ANTHROPIC_BASE_URL)", url, merged))

    opencode_path = os.path.join(base, ".config", "opencode", "opencode.json")
    if os.path.isfile(opencode_path):
        try:
            with open(opencode_path, encoding="utf-8") as fh:
                oc = json.load(fh)
        except Exception:
            # OpenCode accepts JSONC comments; never emit false-positive parse errors here.
            oc = None
        if isinstance(oc, dict) and isinstance(oc.get("provider"), dict):
            for pname, pspec in sorted(oc["provider"].items()):
                if not isinstance(pspec, dict):
                    continue
                opts = pspec.get("options") if isinstance(pspec.get("options"), dict) else {}
                url = str(opts.get("baseURL") or pspec.get("baseURL") or "").strip()
                if url:
                    targets.append((f"{opencode_path} (provider.{pname}.baseURL)", url, ambient))

    probed: set[tuple[str, int]] = set()
    for label, url, env_map in targets:
        try:
            parsed = urllib.parse.urlparse(url)
            host = parsed.hostname
            port = parsed.port  # Explicit port only to avoid false probes on default :80/:443
        except ValueError:
            warnings.append(f"{label} has malformed URL ({url})")
            continue
        if not host or host not in ("127.0.0.1", "localhost", "::1"):
            continue
        has_proxy = any(
            str(env_map.get(k) or "").strip()
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
        )
        if has_proxy:
            no_proxy_val = ",".join(
                str(env_map.get(k) or "") for k in ("NO_PROXY", "no_proxy") if env_map.get(k)
            )
            if not _no_proxy_covers_host(no_proxy_val, host):
                warnings.append(
                    f"{label} targets loopback {host} while proxy env is active, "
                    f"but NO_PROXY/no_proxy does not list '{host}'"
                )
        if port is not None and (host, port) not in probed and len(probed) < 4:
            probed.add((host, port))
            try:
                with socket.create_connection((host, port), timeout=timeout_s):
                    pass
            except OSError:
                warnings.append(f"{label} loopback endpoint ({url}) is currently unreachable")
    return warnings


def check_recent_auth_billing_errors(logs_db: str, *, hours: int = 24) -> list[str]:
    """Surface recent 401/402/403 auth or billing errors from Bifrost logs.db even for low sample counts."""
    if not os.path.isfile(logs_db):
        return []
    try:
        with contextlib.closing(sqlite3.connect(f"file:{logs_db}?mode=ro", uri=True, timeout=5.0)) as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(logs)").fetchall()}
            if not cols or "provider" not in cols or "timestamp" not in cols:
                return []
            code_col = next((c for c in ("status_code", "http_status", "error_code") if c in cols), None)
            has_err = "error_details" in cols
            if not code_col and not has_err:
                return []
            select_cols = ["COALESCE(provider, '')"]
            if code_col:
                select_cols.append(code_col)
            if has_err:
                select_cols.append("error_details")
            where_parts = [f"datetime(timestamp) >= datetime('now', '-{int(hours)} hours')"]
            if "status" in cols:
                where_parts.append("LOWER(COALESCE(status, '')) NOT IN ('success', 'cancelled')")
            q = f"SELECT {', '.join(select_cols)} FROM logs WHERE {' AND '.join(where_parts)}"
            rows = conn.execute(q).fetchall()
    except Exception:
        return []

    counts: dict[tuple[str, int], int] = {}
    for row in rows:
        prov = str(row[0] or "unknown").strip() or "unknown"
        idx = 1
        code: int | None = None
        if code_col:
            raw_c = row[idx]
            idx += 1
            try:
                if raw_c is not None:
                    code = int(raw_c)
            except (TypeError, ValueError):
                code = None
        if code is None and has_err:
            raw_err = row[idx]
            if isinstance(raw_err, str) and raw_err.strip().startswith("{"):
                try:
                    parsed_err = json.loads(raw_err)
                    if isinstance(parsed_err, dict) and parsed_err.get("status_code") is not None:
                        code = int(parsed_err["status_code"])
                except Exception:
                    code = None
        if code in (401, 402, 403):
            counts[(prov, code)] = counts.get((prov, code), 0) + 1

    out: list[str] = []
    for (prov, code), cnt in sorted(counts.items()):
        out.append(
            f"Auth/billing errors ({hours}h): {prov} HTTP {code} x{cnt} "
            f"(check key/balance or run `bifrost-probe-models --provider {prov}`)"
        )
    return out


def check_runtime_health(health_path: str) -> int:
    """Report active (non-expired) degraded cooldowns from health.json."""
    if not os.path.isfile(health_path):
        return 0
    try:
        with open(health_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        print(f"[WARN] Could not read {health_path}: {exc}")
        return 0
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        return 0
    now = time.time()
    degraded: list[tuple[str, str, int]] = []
    for slug, rec in sorted(entries.items()):
        if not isinstance(rec, dict) or rec.get("status") != "degraded":
            continue
        next_probe = float(rec.get("next_probe_at") or 0)
        if next_probe > now:
            rem_s = max(1, int(next_probe - now))
            degraded.append((slug, str(rec.get("reason_class") or "degraded"), rem_s))
    if not degraded:
        print("[OK]   Circuit-breaker health: 0 active degraded cooldowns")
        return 0
    for slug, reason, rem_s in degraded:
        print(f"[WARN] Degraded cooldown active: {slug} ({reason}, retry ~{rem_s}s)")
    return len(degraded)


def evaluate_slo_window(
    logs_db: str,
    *,
    hours: int = 24,
    min_samples: int = 5,
    err_rate_warn_pct: float = 15.0,
    cancel_rate_warn_pct: float = 15.0,
    p95_warn_s: float = 240.0,
    long_ctx_min_tokens: int = 4000,
    long_ctx_cache_warn_pct: float = 30.0,
) -> dict[str, Any]:
    """Compute read-only SLO metrics from logs.db over the trailing `hours` window."""
    with contextlib.closing(sqlite3.connect(f"file:{logs_db}?mode=ro", uri=True, timeout=5.0)) as conn:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(logs)").fetchall()}
        ua_expr = "user_agent" if "user_agent" in cols else "''"
        rows = conn.execute(
            f"SELECT provider, model, status, stop_reason, latency, prompt_tokens, cached_read_tokens, cost, {ua_expr} "
            "FROM logs WHERE model != '' AND datetime(timestamp) >= datetime('now', ?)",
            (f"-{max(1, int(hours))} hours",),
        ).fetchall()

    by_slug: dict[str, list[tuple[Any, ...]]] = {}
    total_cancelled = 0
    cancelled_ms = 0.0
    cancelled_cost = 0.0
    inproc_calls = 0
    for r in rows:
        slug = f"{r[0]}/{r[1]}" if r[0] else str(r[1])
        by_slug.setdefault(slug, []).append(r)
        if "transport=inproc" in str(r[8] or ""):
            inproc_calls += 1
        if str(r[2] or "").lower() == "cancelled":
            total_cancelled += 1
            cancelled_ms += float(r[4] or 0.0)
            cancelled_cost += float(r[7] or 0.0)

    breaches: list[str] = []
    model_rows: list[dict[str, Any]] = []
    for slug, items in sorted(by_slug.items(), key=lambda kv: -len(kv[1])):
        n = len(items)
        errs = sum(1 for x in items if str(x[2] or "").lower() == "error")
        cancels = sum(1 for x in items if str(x[2] or "").lower() == "cancelled")
        truncs = sum(1 for x in items if str(x[3] or "").lower() in ("length", "max_tokens", "incomplete"))
        lats = sorted(float(x[4]) / 1000.0 for x in items if x[4] is not None and float(x[4]) > 0)
        p95 = _percentile(lats, 0.95) if len(lats) >= min_samples else None

        elig = [
            x for x in items
            if str(x[2] or "").lower() == "success" and int(x[5] or 0) >= long_ctx_min_tokens
        ]
        cache_pct: float | None = None
        if len(elig) >= 3:
            tot_pt = sum(int(x[5] or 0) for x in elig)
            tot_ct = sum(int(x[6] or 0) for x in elig)
            if tot_pt > 0:
                cache_pct = tot_ct / tot_pt * 100.0

        err_pct = errs / n * 100.0 if n else 0.0
        cancel_pct = cancels / n * 100.0 if n else 0.0
        rec = {
            "slug": slug,
            "calls": n,
            "errors": errs,
            "cancelled": cancels,
            "truncations": truncs,
            "err_pct": err_pct,
            "cancel_pct": cancel_pct,
            "p95_s": p95,
            "long_ctx_calls": len(elig),
            "long_ctx_cache_pct": cache_pct,
        }
        model_rows.append(rec)

        if n >= min_samples:
            reasons: list[str] = []
            if err_pct > err_rate_warn_pct:
                reasons.append(f"err={errs}/{n} ({err_pct:.0f}% > {err_rate_warn_pct:.0f}%)")
            if cancel_pct > cancel_rate_warn_pct:
                reasons.append(f"499={cancels}/{n} ({cancel_pct:.0f}% > {cancel_rate_warn_pct:.0f}%)")
            if p95 is not None and p95 >= p95_warn_s:
                reasons.append(f"p95={p95:.0f}s >= {p95_warn_s:.0f}s")
            if cache_pct is not None and cache_pct < long_ctx_cache_warn_pct:
                reasons.append(
                    f"long_ctx_cache={cache_pct:.0f}% < {long_ctx_cache_warn_pct:.0f}% (n={len(elig)} >= {long_ctx_min_tokens} tok)"
                )
            if reasons:
                breaches.append(f"{slug}: " + ", ".join(reasons))

    if inproc_calls > 0:
        breaches.append(
            f"transport=inproc: {inproc_calls} call(s) bypassed MCP stdio via direct Python module import"
        )

    return {
        "hours": hours,
        "total_calls": len(rows),
        "total_cancelled": total_cancelled,
        "cancelled_req_minutes": cancelled_ms / 60000.0,
        "cancelled_cost": cancelled_cost,
        "inproc_calls": inproc_calls,
        "breaches": breaches,
        "models": model_rows,
    }


def check_antigravity_quota(accounts_path: str | None = None, *, emit: bool = True) -> list[str]:
    """Read non-secret cachedQuota from opencode-antigravity-auth if present."""
    candidates: list[str] = []
    if accounts_path:
        candidates.append(os.path.expanduser(accounts_path))
    else:
        for env_key, suffix in (
            ("AGY_ACCOUNTS_PATH", ""),
            ("OPENCODE_CONFIG_DIR", "antigravity-accounts.json"),
            ("XDG_CONFIG_HOME", os.path.join("opencode", "antigravity-accounts.json")),
        ):
            val = os.environ.get(env_key, "").strip()
            if val:
                candidates.append(os.path.join(os.path.expanduser(val), suffix) if suffix else os.path.expanduser(val))
        candidates.append(os.path.expanduser("~/.config/opencode/antigravity-accounts.json"))
    target = next((p for p in candidates if p and os.path.isfile(p)), "")
    if not target:
        return []
    lines: list[str] = []
    try:
        with open(target, encoding="utf-8") as fh:
            doc = json.load(fh)
        accounts = doc.get("accounts") if isinstance(doc, dict) else None
        if not isinstance(accounts, list) or not accounts:
            return []
        enabled = [a for a in accounts if isinstance(a, dict) and a.get("enabled") is not False]
        if not enabled:
            return []
        idx = doc.get("activeIndex") if isinstance(doc.get("activeIndex"), int) else 0
        primary = accounts[idx] if 0 <= idx < len(accounts) and accounts[idx].get("enabled") is not False else enabled[0]
        cq = primary.get("cachedQuota") if isinstance(primary.get("cachedQuota"), dict) else {}
        if not cq:
            return []
        now_ms = int(time.time() * 1000)
        upd_ms = primary.get("cachedQuotaUpdatedAt")
        age_str = f"{max(0, round((now_ms - upd_ms) / 60000))}m ago" if isinstance(upd_ms, (int, float)) else "unknown age"
        rl = primary.get("rateLimitResetTimes") if isinstance(primary.get("rateLimitResetTimes"), dict) else {}
        active_429 = sum(1 for v in rl.values() if isinstance(v, (int, float)) and v > now_ms)
        parts: list[str] = []
        low = False
        for gname, ginfo in sorted(cq.items()):
            if not isinstance(ginfo, dict):
                continue
            rem = ginfo.get("remainingFraction")
            rst = ginfo.get("resetTime") or ginfo.get("remainingFractionResetTime") or "?"
            if isinstance(rem, (int, float)):
                pct = rem * 100.0
                if pct < 15.0:
                    low = True
                parts.append(f"{gname}={pct:.1f}% (reset {rst})")
        if parts:
            tag = "WARN" if (low or active_429 > 0) else "OK"
            cd_note = f", active_429={active_429}" if active_429 else ""
            lines.append(f"[{tag}] Antigravity quota ({age_str}{cd_note}): " + "; ".join(parts))
    except Exception as exc:
        lines.append(f"[WARN] Could not read Antigravity cachedQuota: {exc}")
    if emit:
        for line in lines:
            print(line)
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Health, permissions, gateway, SLO, and cache diagnostics for Bifrost.")
    ap.add_argument("--slo-hours", type=int, default=24, help="Trailing SLO lookback window in hours (default: 24).")
    ap.add_argument("--min-samples", type=int, default=5, help="Minimum calls per model for SLO checks (default: 5).")
    ap.add_argument("--strict-slo", action="store_true", help="Exit non-zero if any SLO breach is detected.")
    args = ap.parse_args(argv)

    issues = 0
    slo_breaches = 0
    check_systemd("bifrost.service")

    for p in (
        os.path.join(BIFROST_DIR, "config.json"),
        os.path.join(BIFROST_DIR, "admin.env"),
    ):
        if not check_mode(p, 0o600):
            issues += 1

    prov_d = os.path.join(BIFROST_DIR, "providers.d")
    if os.path.isdir(prov_d):
        for fn in sorted(os.listdir(prov_d)):
            if fn.endswith(".env") and not check_mode(os.path.join(prov_d, fn), 0o600):
                issues += 1

    # Check live Bifrost /openai/v1/models
    try:
        with OPENER.open(f"{BIFROST_URL}/openai/v1/models", timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
            n = len(data.get("data") or [])
            print(f"[OK]   {BIFROST_URL}/openai/v1/models -> HTTP {r.status} ({n} models)")
    except Exception as e:
        print(f"[FAIL] {BIFROST_URL}/openai/v1/models -> {e}")
        issues += 1

    # Check /api/config auth protection
    try:
        OPENER.open(f"{BIFROST_URL}/api/config", timeout=5)
        print(f"[WARN] {BIFROST_URL}/api/config returned HTTP 200 without auth")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            print(f"[OK]   Bifrost Web UI /api/config auth-protected (HTTP {e.code})")
        else:
            print(f"[WARN] {BIFROST_URL}/api/config -> HTTP {e.code}")
    except Exception as e:
        print(f"[WARN] Could not check /api/config: {e}")

    # Check SSOT policy drift if sync-ai-policy is installed
    sync_bin = ""
    for env_key in ("BIFROST_BIN_DIR", "AGENT_BIN_DIR"):
        bdir = os.environ.get(env_key, "").strip()
        if bdir:
            cand = os.path.join(os.path.expanduser(bdir), "sync-ai-policy")
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                sync_bin = cand
                break
    if not sync_bin:
        for pref_key in ("BIFROST_PREFIX", "PREFIX"):
            pref = os.environ.get(pref_key, "").strip()
            if pref:
                cand = os.path.join(os.path.expanduser(pref), "bin", "sync-ai-policy")
                if os.path.isfile(cand) and os.access(cand, os.X_OK):
                    sync_bin = cand
                    break
    if not sync_bin:
        sync_bin = shutil.which("sync-ai-policy") or os.path.expanduser("~/.local/bin/sync-ai-policy")
    if os.path.isfile(sync_bin) and os.access(sync_bin, os.X_OK):
        r = subprocess.run([sync_bin, "--check"], capture_output=True, text=True)
        if r.returncode == 0:
            print("[OK]   SSOT policy targets are in sync")
        else:
            print(f"[WARN] SSOT policy drift: {r.stdout.strip() or r.stderr.strip()}")

    # Check v1.0 schema compatibility across roles.json and health.json
    schema_checks = [
        ("roles.json", os.path.join(BIFROST_DIR, "roles.json"), 1),
        ("health.json", os.path.expanduser(os.environ.get("BIFROST_HEALTH_PATH", "~/.cache/bifrost/health.json")), 1),
    ]
    for label, spath, max_v in schema_checks:
        if not os.path.isfile(spath):
            continue
        try:
            with open(spath, encoding="utf-8") as fh:
                sv = json.load(fh).get("schema_version", 1)
            if not isinstance(sv, int) or isinstance(sv, bool) or sv < 1 or sv > max_v:
                print(f"[FAIL] {label} has unsupported schema_version={sv!r} (max supported: {max_v})")
                issues += 1
            else:
                print(f"[OK]   {label} schema_version={sv}")
        except Exception as e:
            print(f"[WARN] Could not verify {label} schema: {e}")

    # Read-only SQLite summary
    cfg_db = os.path.join(BIFROST_DIR, "config.db")
    if os.path.isfile(cfg_db):
        try:
            with contextlib.closing(sqlite3.connect(f"file:{cfg_db}?mode=ro", uri=True)) as conn:
                po = conn.execute("SELECT COUNT(*) FROM governance_pricing_overrides").fetchone()[0]
                bg = conn.execute("SELECT COUNT(*) FROM governance_budgets").fetchone()[0]
                rr = conn.execute("SELECT COUNT(*) FROM routing_rules").fetchone()[0]
                print(f"[OK]   Bifrost governance: {po} pricing overrides, {bg} budgets, {rr} routing rules")
                try:
                    unbudgeted = [
                        r[0]
                        for r in conn.execute(
                            "SELECT name FROM config_providers "
                            "WHERE (budget_id IS NULL OR trim(budget_id) = '') "
                            "AND lower(name) NOT IN ('local', 'ollama') ORDER BY name"
                        ).fetchall()
                    ]
                    if unbudgeted:
                        print(f"[WARN] Unbudgeted provider(s) in config.db (no daily cap): {', '.join(unbudgeted)}")
                except sqlite3.OperationalError:
                    pass
        except Exception as e:
            print(f"[WARN] Could not read config.db: {e}")

    health_path = os.path.expanduser(os.environ.get("BIFROST_HEALTH_PATH", "~/.cache/bifrost/health.json"))
    check_runtime_health(health_path)
    check_antigravity_quota()

    for w in check_provider_reachability(os.path.join(BIFROST_DIR, "config.json")):
        print(f"[WARN] {w}")
    codex_cfg = os.path.expanduser(os.environ.get("CODEX_CONFIG_PATH", "~/.codex/config.toml"))
    for w in check_codex_config(codex_cfg):
        print(f"[WARN] {w}")
    for w in check_client_gateway_configs():
        print(f"[WARN] {w}")

    logs_db = os.path.join(BIFROST_DIR, "logs.db")
    if os.path.isfile(logs_db):
        for w in check_recent_auth_billing_errors(logs_db, hours=args.slo_hours):
            print(f"[WARN] {w}")
        try:
            slo = evaluate_slo_window(logs_db, hours=args.slo_hours, min_samples=args.min_samples)
            if slo["total_calls"] == 0:
                print(f"[OK]   SLO ({slo['hours']}h): no traffic recorded")
            else:
                if slo["total_cancelled"] > 0:
                    print(
                        f"[INFO] SLO ({slo['hours']}h): {slo['total_calls']} calls, "
                        f"{slo['total_cancelled']} cancelled/499 "
                        f"({slo['cancelled_req_minutes']:.1f} cumulative req-min, ${slo['cancelled_cost']:.2f})"
                    )
                if slo["breaches"]:
                    slo_breaches = len(slo["breaches"])
                    tag = "FAIL" if args.strict_slo else "WARN"
                    for b in slo["breaches"]:
                        print(f"[{tag}] SLO ({slo['hours']}h) {b}")
                else:
                    print(f"[OK]   SLO ({slo['hours']}h): 0 breaches across {slo['total_calls']} calls")
        except Exception as e:
            print(f"[WARN] Could not evaluate SLO window from logs.db: {e}")

        try:
            with contextlib.closing(sqlite3.connect(f"file:{logs_db}?mode=ro", uri=True, timeout=5.0)) as conn:
                rows = conn.execute(
                    "SELECT provider, model, COUNT(*), "
                    "COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(cached_read_tokens), 0), "
                    "COALESCE(SUM(cost), 0.0) "
                    "FROM logs WHERE model != '' AND status='success' "
                    "AND datetime(timestamp) >= datetime('now', '-7 days') "
                    "GROUP BY provider, model ORDER BY COUNT(*) DESC LIMIT 12"
                ).fetchall()
                mcp_rows = conn.execute(
                    "SELECT provider, model, COUNT(*), "
                    "COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(cached_read_tokens), 0), "
                    "COALESCE(SUM(cost), 0.0) "
                    "FROM logs WHERE model != '' AND status='success' "
                    "AND user_agent LIKE 'bifrost-mcp/%' "
                    "AND datetime(timestamp) >= datetime('now', '-7 days') "
                    "GROUP BY provider, model ORDER BY COUNT(*) DESC LIMIT 8"
                ).fetchall()
                total_usd_row = conn.execute(
                    "SELECT COALESCE(SUM(cost), 0.0) FROM logs "
                    "WHERE model != '' AND datetime(timestamp) >= datetime('now', '-7 days')"
                ).fetchone()
            total_7d_usd = float(total_usd_row[0]) if total_usd_row else 0.0
            if rows:
                print(f"\n=== 7-day cache & spend summary (top 12, total=${total_7d_usd:.2f}) ===")
                for prov, mod, cnt, ptok, ctok, usd in rows:
                    pct = (ctok / ptok * 100.0) if ptok else 0.0
                    share = (usd / total_7d_usd * 100.0) if total_7d_usd > 0 else 0.0
                    print(
                        f"  {prov:20s} {mod:32s} calls={cnt:4d} in={ptok:11,d} "
                        f"cached={ctok:11,d} ({pct:5.1f}%) ${usd:7.2f} ({share:4.1f}%)"
                    )
            if mcp_rows:
                print("\n=== 7-day MCP council cache summary (bifrost-mcp/* only) ===")
                for prov, mod, cnt, ptok, ctok, usd in mcp_rows:
                    pct = (ctok / ptok * 100.0) if ptok else 0.0
                    print(
                        f"  {prov:20s} {mod:32s} calls={cnt:4d} in={ptok:10,d} "
                        f"cached={ctok:10,d} ({pct:5.1f}%) ${usd:6.3f}"
                    )
        except Exception as e:
            print(f"[WARN] Could not read logs.db: {e}")

    if args.strict_slo and slo_breaches:
        issues += slo_breaches
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
