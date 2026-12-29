#!/usr/bin/env python3
"""Health, permissions, NO_PROXY, gateway, budget, and cache diagnostics for Bifrost Agent Kit."""

from __future__ import annotations

import argparse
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


def _parse_codex_wire_fallback(text: str) -> tuple[str, str]:
    """Minimal Python 3.10 TOML scanner for top-level model/model_provider and [model_providers.<name>].wire_api."""
    section = ""
    top_model = ""
    top_provider = ""
    top_wire = ""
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
        elif k == "wire_api" and section.startswith("model_providers."):
            pname = section[len("model_providers."):].strip().strip('"').strip("'")
            provider_wires[pname] = v.lower()
    effective_wire = provider_wires.get(top_provider, top_wire) or "responses"
    return top_model, effective_wire


def check_codex_wire_compatibility(codex_config_path: str) -> list[str]:
    """Warn if ~/.codex/config.toml routes an Anthropic/Claude default model via wire_api='responses'."""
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
        if not mod or not _is_anthropic_model_ref(mod):
            return warnings
        prov_name = str(doc.get("model_provider") or "").strip()
        providers = doc.get("model_providers")
        wire = str(doc.get("wire_api") or "").strip().lower()
        if prov_name and isinstance(providers, dict) and isinstance(providers.get(prov_name), dict):
            wire = str(providers[prov_name].get("wire_api") or wire).strip().lower()
        # Codex CLI defaults to wire_api="responses" when unset
        effective_wire = wire or "responses"
    else:
        mod, effective_wire = _parse_codex_wire_fallback(text)
        if not mod or not _is_anthropic_model_ref(mod):
            return warnings

    if effective_wire == "responses":
        warnings.append(
            f"{codex_config_path} routes Anthropic model '{mod}' via wire_api='responses' "
            "(causes max_output_tokens failures; switch default model to an OpenAI-wire model)"
        )
    return warnings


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
    with sqlite3.connect(f"file:{logs_db}?mode=ro", uri=True, timeout=5.0) as conn:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(logs)").fetchall()}
        ua_expr = "user_agent" if "user_agent" in cols else "''"
        rows = conn.execute(
            f"SELECT provider, model, status, stop_reason, latency, prompt_tokens, cached_read_tokens, cost, {ua_expr} "
            "FROM logs WHERE model != '' AND timestamp >= datetime('now', ?)",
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
            with sqlite3.connect(f"file:{cfg_db}?mode=ro", uri=True) as conn:
                po = conn.execute("SELECT COUNT(*) FROM governance_pricing_overrides").fetchone()[0]
                bg = conn.execute("SELECT COUNT(*) FROM governance_budgets").fetchone()[0]
                rr = conn.execute("SELECT COUNT(*) FROM routing_rules").fetchone()[0]
                print(f"[OK]   Bifrost governance: {po} pricing overrides, {bg} budgets, {rr} routing rules")
        except Exception as e:
            print(f"[WARN] Could not read config.db: {e}")

    health_path = os.path.expanduser(os.environ.get("BIFROST_HEALTH_PATH", "~/.cache/bifrost/health.json"))
    check_runtime_health(health_path)

    for w in check_provider_reachability(os.path.join(BIFROST_DIR, "config.json")):
        print(f"[WARN] {w}")
    codex_cfg = os.path.expanduser(os.environ.get("CODEX_CONFIG_PATH", "~/.codex/config.toml"))
    for w in check_codex_wire_compatibility(codex_cfg):
        print(f"[WARN] {w}")

    logs_db = os.path.join(BIFROST_DIR, "logs.db")
    if os.path.isfile(logs_db):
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
            with sqlite3.connect(f"file:{logs_db}?mode=ro", uri=True, timeout=5.0) as conn:
                rows = conn.execute(
                    "SELECT provider, model, COUNT(*), "
                    "COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(cached_read_tokens), 0) "
                    "FROM logs WHERE model != '' AND status='success' "
                    "AND timestamp >= datetime('now', '-7 days') "
                    "GROUP BY provider, model ORDER BY COUNT(*) DESC LIMIT 12"
                ).fetchall()
            if rows:
                print("\n=== 7-day cache summary (top 12) ===")
                for prov, mod, cnt, ptok, ctok in rows:
                    pct = (ctok / ptok * 100.0) if ptok else 0.0
                    print(f"  {prov:20s} {mod:36s} calls={cnt:4d} in={ptok:11,d} cached={ctok:11,d} ({pct:5.1f}%)")
        except Exception as e:
            print(f"[WARN] Could not read logs.db: {e}")

    if args.strict_slo and slo_breaches:
        issues += slo_breaches
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
