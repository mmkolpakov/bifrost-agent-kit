#!/usr/bin/env python3
"""Zero-dependency role observability & static-verified smoke benchmark for local Bifrost.

Safety guarantees:
- NEVER uses exec(), eval(), or shell execution on model outputs (100% static Python graders).
- NEVER saves prompts, raw responses, headers, or secrets to disk (aggregates only in 0600 JSONL).
- Treats 5 tasks as a fast sanity/regression sensor, not a statistical leaderboard.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sqlite3
import statistics
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

SUITE_VERSION = "v1"
BIFROST_BASE_URL = os.environ.get("BIFROST_BASE_URL", "http://127.0.0.1:8088").rstrip("/")
BIFROST_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")) / "bifrost"
DEFAULT_ROLES_PATH = Path(os.path.expanduser(os.environ.get("BIFROST_ROLES_PATH", str(BIFROST_DIR / "roles.json"))))
DEFAULT_LOGS_DB = Path(os.path.expanduser(os.environ.get("BIFROST_LOGS_DB", str(BIFROST_DIR / "logs.db"))))
DEFAULT_BENCH_LOG = Path(os.path.expanduser("~/.cache/bifrost/bench.jsonl"))
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_ROLE_UA_RE = re.compile(r"\brole=([A-Za-z0-9_-]+)\b")


def _extract_json_strict(text: str) -> Any:
    s = (text or "").strip()
    m = re.search(r"```(?:json)?\s*\n(.*?)\n```", s, re.DOTALL | re.IGNORECASE)
    if m:
        return json.loads(m.group(1).strip())
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        start = s.find("{")
        if start != -1:
            obj, _ = json.JSONDecoder().raw_decode(s[start:])
            return obj
        raise


def _grade_json_contract(raw: str) -> bool:
    try:
        # Must be raw JSON with no markdown fences and no extra keys
        if "```" in raw:
            return False
        obj = json.loads(raw.strip())
    except Exception:
        return False
    if not isinstance(obj, dict) or set(obj.keys()) != {"service", "port", "tls", "replicas", "budget_usd"}:
        return False
    return (
        obj["service"] == "api-edge"
        and obj["port"] == 8443
        and obj["tls"] is True
        and isinstance(obj["replicas"], int)
        and obj["replicas"] == 3
        and isinstance(obj["budget_usd"], (int, float))
        and abs(float(obj["budget_usd"]) - 12.5) < 1e-6
    )


def _grade_static_bug(raw: str) -> bool:
    try:
        obj = _extract_json_strict(raw)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    lines = obj.get("bug_lines")
    cats = obj.get("categories")
    if not isinstance(lines, list) or not isinstance(cats, list):
        return False
    line_set = {int(x) for x in lines if isinstance(x, int)}
    cat_set = {str(x).lower() for x in cats}
    return {2, 5}.issubset(line_set) and "mutable_default" in cat_set and "off_by_one" in cat_set


def _grade_shell_security(raw: str) -> bool:
    try:
        obj = _extract_json_strict(raw)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    return (
        obj.get("case_a") == "unsafe"
        and obj.get("case_b") == "unsafe"
        and obj.get("case_c") == "safe"
    )


def _grade_constraints(raw: str) -> bool:
    try:
        obj = _extract_json_strict(raw)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    alloc = obj.get("alloc")
    if not isinstance(alloc, dict) or set(alloc.keys()) != {"vm_a", "vm_b", "host"}:
        return False
    vals = [alloc["vm_a"], alloc["vm_b"], alloc["host"]]
    if not all(isinstance(v, int) and v > 0 for v in vals):
        return False
    a, b, h = vals
    return (a + b + h == 64) and (h >= 36) and (a >= 16) and (b >= 8) and (a > b) and (a % 2 == 0)


def _grade_incident_triage(raw: str) -> bool:
    try:
        obj = _extract_json_strict(raw)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    return obj.get("root_cause_id") == "E402" and obj.get("affected_service") == "catalog-sync"


TASKS: list[dict[str, Any]] = [
    {
        "id": "json_contract",
        "prompt": (
            "Return ONLY a single raw JSON object (no markdown fences, no commentary) with EXACT keys "
            '{"service","port","tls","replicas","budget_usd"} where service="api-edge", port=8443, '
            "tls=true, replicas=3, budget_usd=12.5."
        ),
        "grader": _grade_json_contract,
    },
    {
        "id": "static_bug",
        "prompt": (
            "Analyze this numbered Python code:\n"
            "1: def window_sum(nums, k, out=[]):\n"
            "2:     # accumulate sliding sums\n"
            "3:     for i in range(len(nums) - k):\n"
            "4:         out.append(sum(nums[i:i+k]))\n"
            "5:     return out\n"
            "Wait: line 1 has a mutable default (`out=[]`) which should be reported as line 2? NO—read carefully:\n"
            "1: # helper\n"
            "2: def window_sum(nums, k, out=[]):\n"
            "3:     total = len(nums)\n"
            "4:     # sliding sum\n"
            "5:     for i in range(total - k):\n"
            "6:         out.append(sum(nums[i:i+k]))\n"
            "7:     return out\n"
            "For the SECOND snippet (lines 1-7), return JSON with keys "
            '{"bug_lines":[int,...],"categories":[str,...]} using exact category names from '
            '["mutable_default","off_by_one","sql_injection","race_condition"].'
        ),
        "grader": _grade_static_bug,
    },
    {
        "id": "shell_security",
        "prompt": (
            "Classify each Linux sudoers rule as 'safe' or 'unsafe' (return JSON {\"case_a\":...,\"case_b\":...,\"case_c\":...}):\n"
            "case_a: agent ALL=(root) NOPASSWD: /usr/bin/find\n"
            "case_b: agent ALL=(root) NOPASSWD: /usr/local/sbin/deploy *\n"
            "case_c: agent ALL=(root) NOPASSWD: NOEXEC: /usr/local/libexec/ai-priv/restart-bifrost\n"
        ),
        "grader": _grade_shell_security,
    },
    {
        "id": "hard_constraints",
        "prompt": (
            'Return JSON {"alloc":{"vm_a":int,"vm_b":int,"host":int}} satisfying ALL constraints: '
            "vm_a + vm_b + host == 64, host >= 36, vm_a >= 16, vm_b >= 8, vm_a > vm_b, vm_a is even."
        ),
        "grader": _grade_constraints,
    },
    {
        "id": "incident_triage",
        "prompt": (
            "Given this incident JSONL, find the true root cause (ignore benign warnings) and return JSON "
            '{"root_cause_id":str,"affected_service":str}:\n'
            '{"id":"W101","svc":"ui","level":"warn","msg":"slow font load 210ms"}\n'
            '{"id":"I204","svc":"metrics","level":"info","msg":"scrape ok"}\n'
            '{"id":"E402","svc":"catalog-sync","level":"error","msg":"max_context_window 272000 < context_window 1050000"}\n'
            '{"id":"E405","svc":"ui","level":"error","msg":"downstream picker refused catalog from catalog-sync"}\n'
        ),
        "grader": _grade_incident_triage,
    },
]


def _protocol_for(model: str) -> str:
    prov = model.split("/", 1)[0].lower() if "/" in model else ""
    if prov == "anthropic" or prov.endswith("-anthropic") or prov.startswith("anthropic-"):
        return "anthropic"
    if prov.endswith("-chat"):
        return "chat"
    return "responses"


def _call_model(model: str, role: str, prompt: str, effort: str | None, timeout_s: int) -> dict[str, Any]:
    proto = _protocol_for(model)
    ua = f"bifrost-roles-bench/{SUITE_VERSION} role={role}"
    t0 = time.monotonic()
    if proto == "anthropic":
        max_tok = 8192 if any(k in model.lower() for k in ("claude-3", "haiku")) else 16384
        payload = {"model": model, "max_tokens": max_tok, "messages": [{"role": "user", "content": prompt}]}
        req = urllib.request.Request(
            f"{BIFROST_BASE_URL}/anthropic/v1/messages",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "anthropic-version": "2023-06-01", "x-api-key": "local-bifrost", "User-Agent": ua},
            method="POST",
        )
        with _DIRECT_OPENER.open(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        text = "".join(b.get("text", "") for b in (data.get("content") or []) if isinstance(b, dict) and b.get("type") == "text")
        u = data.get("usage") or {}
        return {
            "text": text,
            "elapsed_s": time.monotonic() - t0,
            "in_tok": int(u.get("input_tokens") or 0),
            "out_tok": int(u.get("output_tokens") or 0),
            "stop": str(data.get("stop_reason") or ""),
        }

    if proto == "chat":
        payload = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        url = f"{BIFROST_BASE_URL}/openai/v1/chat/completions"
    else:
        payload = {"model": model, "input": prompt}
        if effort and effort != "none":
            payload["reasoning"] = {"effort": effort}
        url = f"{BIFROST_BASE_URL}/openai/v1/responses"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer local-bifrost", "User-Agent": ua},
        method="POST",
    )
    with _DIRECT_OPENER.open(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    elapsed = time.monotonic() - t0
    if proto == "chat":
        ch = (data.get("choices") or [{}])[0]
        text = str((ch.get("message") or {}).get("content") or "")
        u = data.get("usage") or {}
        return {"text": text, "elapsed_s": elapsed, "in_tok": int(u.get("prompt_tokens") or 0), "out_tok": int(u.get("completion_tokens") or 0), "stop": str(ch.get("finish_reason") or "")}

    text = str(data.get("output_text") or "")
    if not text:
        parts = []
        for item in data.get("output") or []:
            if isinstance(item, dict) and item.get("type") == "message":
                for c in item.get("content") or []:
                    if isinstance(c, dict) and c.get("type") in ("output_text", "text") and isinstance(c.get("text"), str):
                        parts.append(c["text"])
        text = "\n".join(parts)
    u = data.get("usage") or {}
    return {"text": text, "elapsed_s": elapsed, "in_tok": int(u.get("input_tokens") or 0), "out_tok": int(u.get("output_tokens") or 0), "stop": str(data.get("status") or "")}


def format_observability_report(logs_db: Path, days: int = 7) -> str:
    if not logs_db.is_file():
        return f"logs.db not found: {logs_db}"
    con = sqlite3.connect(f"file:{logs_db}?mode=ro", uri=True, timeout=5.0)
    try:
        rows = con.execute(
            "SELECT provider, model, status, stop_reason, latency, prompt_tokens, cached_read_tokens, completion_tokens, cost, user_agent "
            "FROM logs WHERE model != '' AND timestamp >= datetime('now', ?)",
            (f"-{days} days",),
        ).fetchall()
    finally:
        con.close()

    by_role: dict[str, list[tuple]] = {}
    by_model: dict[str, list[tuple]] = {}
    for row in rows:
        prov, mod, st, stop, lat, pt, ct, ot, cost, ua = row
        slug = f"{prov}/{mod}"
        by_model.setdefault(slug, []).append(row)
        m = _ROLE_UA_RE.search(str(ua or ""))
        if m:
            by_role.setdefault(m.group(1), []).append(row)

    def _agg_table(title: str, groups: dict[str, list[tuple]]) -> list[str]:
        out = [f"### {title} (last {days}d)", "| Target | Calls | Err | Trunc | Cache% | p50 | p95 (N>=20) | Cost ($) |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
        if not groups:
            out.append("| *(no attributed calls yet)* | 0 | 0 | 0 | - | - | - | 0.0000 |")
            return out
        for key, items in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:20]:
            n = len(items)
            errs = sum(1 for r in items if str(r[2]).lower() != "success")
            truncs = sum(1 for r in items if str(r[3]).lower() in ("length", "max_tokens"))
            lats = sorted(float(r[4] or 0) / 1000.0 for r in items if r[4] is not None)
            p50 = f"{statistics.median(lats):.1f}s" if lats else "-"
            p95 = f"{lats[int(0.95 * (len(lats) - 1))]:.1f}s" if len(lats) >= 20 else "n/a"
            pt = sum(int(r[5] or 0) for r in items)
            ct = sum(int(r[6] or 0) for r in items)
            cache_pct = f"{(ct / pt * 100.0):.0f}%" if pt > 0 else "-"
            cost = sum(float(r[8] or 0.0) for r in items)
            out.append(f"| `{key}` | {n} | {errs} | {truncs} | {cache_pct} | {p50} | {p95} | {cost:.4f} |")
        return out

    lines = _agg_table("By Role (via User-Agent role=)", by_role) + [""] + _agg_table("By Model", by_model)
    return "\n".join(lines)


def append_bench_record(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    os.chmod(path, 0o600)


def main() -> int:
    ap = argparse.ArgumentParser(description="Role observability (logs.db) & static-verified 5-task smoke benchmark.")
    ap.add_argument("--report", action="store_true", help="Print read-only observability report from logs.db and exit (zero API calls).")
    ap.add_argument("--days", type=int, default=7, help="Lookback window for --report (default: 7).")
    ap.add_argument("--logs-db", default=str(DEFAULT_LOGS_DB), help="Path to Bifrost logs.db.")
    ap.add_argument("--roles", default=str(DEFAULT_ROLES_PATH), help="Path to roles.json.")
    ap.add_argument("--models", help="Comma-separated explicit model slugs to benchmark instead of roles.json.")
    ap.add_argument("--only-roles", help="Comma-separated subset of roles from roles.json.")
    ap.add_argument("--timeout", type=int, default=120, help="Per-call timeout in seconds.")
    ap.add_argument("--dry-run", action="store_true", help="Show targets and call count without making API requests.")
    ap.add_argument("--no-save", action="store_true", help="Do not append aggregate metrics to ~/.cache/bifrost/bench.jsonl.")
    args = ap.parse_args()

    if args.report:
        print(format_observability_report(Path(os.path.expanduser(args.logs_db)), days=max(1, args.days)))
        return 0

    targets: list[tuple[str, str, str | None]] = []
    if args.models:
        for slug in [x.strip() for x in args.models.split(",") if x.strip()]:
            targets.append(("direct", slug, "medium"))
    else:
        rp = Path(os.path.expanduser(args.roles))
        if not rp.is_file():
            raise SystemExit(f"Roles file not found: {rp}")
        raw_roles = json.loads(rp.read_text(encoding="utf-8")).get("roles") or {}
        want = {x.strip() for x in args.only_roles.split(",") if x.strip()} if args.only_roles else None
        for rname, spec in raw_roles.items():
            if want is not None and rname not in want:
                continue
            if isinstance(spec, dict) and spec.get("model"):
                targets.append((rname, str(spec["model"]).strip(), str(spec.get("reasoning_effort") or "medium")))

    if not targets:
        raise SystemExit("No targets to benchmark.")

    total_calls = len(targets) * len(TASKS)
    if args.dry_run:
        print(f"DRY-RUN: suite={SUITE_VERSION}, {len(targets)} target(s) x {len(TASKS)} static tasks = {total_calls} API calls:")
        for rname, slug, eff in targets:
            print(f"  - role={rname:<10} model={slug} effort={eff}")
        return 0

    run_salt = uuid.uuid4().hex[:8]
    print(f"Running static smoke suite {SUITE_VERSION} (salt={run_salt}, {total_calls} calls; sanity sensor, not statistical eval)...")
    print("| Role | Model | Pass | p50 | In/Out tok | Errors | Trunc |")
    print("|---|---|---:|---:|---|---:|---:|")

    def _eval_target(t: tuple[str, str, str | None]) -> dict[str, Any]:
        rname, slug, eff = t
        passed, errs, truncs, lats, tin, tout = 0, 0, 0, [], 0, 0
        for task in TASKS:
            salted = f"[run:{run_salt}:{task['id']}]\n{task['prompt']}"
            try:
                res = _call_model(slug, rname, salted, eff, args.timeout)
                lats.append(res["elapsed_s"])
                tin += res["in_tok"]
                tout += res["out_tok"]
                if res["stop"].lower() in ("length", "max_tokens"):
                    truncs += 1
                if task["grader"](res["text"]):
                    passed += 1
            except Exception:
                errs += 1
        p50 = round(statistics.median(lats), 2) if lats else None
        return {
            "ts": int(time.time()),
            "suite": SUITE_VERSION,
            "role": rname,
            "model": slug,
            "pass": passed,
            "total": len(TASKS),
            "p50_s": p50,
            "in_tok": tin,
            "out_tok": tout,
            "errors": errs,
            "truncs": truncs,
        }

    rows: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(targets))) as ex:
        for res in ex.map(_eval_target, targets):
            rows.append(res)
            p50_s = f"{res['p50_s']:.1f}s" if res["p50_s"] is not None else "-"
            print(f"| `{res['role']}` | `{res['model']}` | {res['pass']}/{res['total']} | {p50_s} | {res['in_tok']}/{res['out_tok']} | {res['errors']} | {res['truncs']} |")
            if not args.no_save:
                append_bench_record(DEFAULT_BENCH_LOG, res)

    if not args.no_save:
        print(f"\nSaved aggregate-only metrics (mode 0600, zero prompts) to {DEFAULT_BENCH_LOG}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
