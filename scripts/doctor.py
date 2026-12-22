#!/usr/bin/env python3
"""Health, permissions, NO_PROXY, gateway, budget, and cache diagnostics for Bifrost Agent Kit."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import urllib.error
import urllib.request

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


def main() -> int:
    issues = 0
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
    sync_bin = os.path.expanduser("~/.local/bin/sync-ai-policy")
    if os.path.isfile(sync_bin) and os.access(sync_bin, os.X_OK):
        r = subprocess.run([sync_bin, "--check"], capture_output=True, text=True)
        if r.returncode == 0:
            print("[OK]   SSOT policy targets are in sync")
        else:
            print(f"[WARN] SSOT policy drift: {r.stdout.strip() or r.stderr.strip()}")

    # Check v1.0 schema compatibility across roles.json, health.json, and skills.lock
    shared_lock = os.path.join(os.environ.get("AI_SKILLS_SHARED_DIR", "/usr/local/share/ai-skills"), "skills.lock")
    local_lock = os.path.join(
        os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "ai", "skills.lock"
    )
    lock_path = shared_lock if os.path.isfile(shared_lock) else local_lock
    hdr_re = re.compile(r"^#\s*schema_version\s*=\s*(\d+)(?:\s*(?:#.*)?)?$")
    schema_checks = [
        ("roles.json", os.path.join(BIFROST_DIR, "roles.json"), "json", 1),
        ("health.json", os.path.expanduser(os.environ.get("BIFROST_HEALTH_PATH", "~/.cache/bifrost/health.json")), "json", 1),
        ("skills.lock", lock_path, "tsv", 1),
    ]
    for label, spath, kind, max_v in schema_checks:
        if not os.path.isfile(spath):
            continue
        try:
            if kind == "json":
                with open(spath, encoding="utf-8") as fh:
                    sv = json.load(fh).get("schema_version", 1)
            else:
                sv = 1
                with open(spath, encoding="utf-8") as fh:
                    for ln in fh:
                        m = hdr_re.match(ln.strip())
                        if m:
                            sv = int(m.group(1))
                            break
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

    logs_db = os.path.join(BIFROST_DIR, "logs.db")
    if os.path.isfile(logs_db):
        try:
            with sqlite3.connect(f"file:{logs_db}?mode=ro", uri=True) as conn:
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

    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
