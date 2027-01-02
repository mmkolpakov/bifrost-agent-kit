#!/usr/bin/env python3
"""Observed per-(provider, model) profiles derived from Bifrost gateway logs.

Unlike assumed capability names or static catalogues, these profiles are
computed from what the gateway actually served in a bounded lookback window
(~/.cache/bifrost/profiles.json by default). Read-only on logs.db.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sqlite3
import sys
import tempfile
from typing import Any, Iterable

DEFAULT_LOGS_DB = os.path.expanduser(
    os.environ.get("BIFROST_LOGS_DB", "~/.config/bifrost/logs.db")
)
DEFAULT_OUT = os.path.expanduser(
    os.environ.get(
        "BIFROST_PROFILES_PATH",
        os.path.join(os.environ.get("XDG_CACHE_HOME", "~/.cache"), "bifrost", "profiles.json"),
    )
)


def parse_token_usage(raw: Any) -> tuple[int, int] | None:
    """Return (prompt_tokens, cached_read_tokens) from a token_usage JSON string.

    Returns None when the value is empty, not JSON, or has no numeric prompt_tokens.
    """
    if not raw or not isinstance(raw, str):
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    prompt = data.get("prompt_tokens")
    if not isinstance(prompt, (int, float)) or isinstance(prompt, bool) or prompt < 0:
        return None
    details = data.get("prompt_tokens_details")
    cached = 0
    if isinstance(details, dict):
        raw_cached = details.get("cached_read_tokens")
        if isinstance(raw_cached, (int, float)) and not isinstance(raw_cached, bool) and raw_cached >= 0:
            cached = int(raw_cached)
    return int(prompt), cached


def percentile(values: Iterable[float], pct: float) -> float | None:
    """Linear-interpolated percentile; None for an empty input."""
    vals = sorted(float(v) for v in values)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    rank = (pct / 100.0) * (len(vals) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return vals[lo]
    frac = rank - lo
    return vals[lo] + (vals[hi] - vals[lo]) * frac


def summarize_rows(rows: Iterable[tuple[str, Any, Any]]) -> dict[str, Any]:
    """Compute one model's profile from (status, latency, token_usage) rows.

    `errors` counts rows with status == 'error'; `success_rate` is successes
    divided by all requests (so cancelled rows lower it without being errors).
    Latency percentiles use successful rows only. Cache ratio sums cached read
    tokens over prompt tokens across all rows with parsable token_usage.
    """
    statuses: list[str] = []
    latencies: list[float] = []
    total_prompt = 0
    total_cached = 0
    saw_tokens = False
    for status, latency, token_usage in rows:
        st = (status or "").strip()
        statuses.append(st)
        if st == "success" and isinstance(latency, (int, float)) and not isinstance(latency, bool) and latency >= 0:
            latencies.append(float(latency))
        parsed = parse_token_usage(token_usage)
        if parsed is not None:
            saw_tokens = True
            total_prompt += parsed[0]
            total_cached += parsed[1]

    requests = len(statuses)
    successes = sum(1 for st in statuses if st == "success")
    errors = sum(1 for st in statuses if st == "error")

    p50 = percentile(latencies, 50)
    p95 = percentile(latencies, 95)
    cache_ratio: float | None = None
    if saw_tokens and total_prompt > 0:
        cache_ratio = round(total_cached / total_prompt, 4)

    return {
        "requests": requests,
        "success_rate": round(successes / requests, 4) if requests else None,
        "latency_p50_ms": round(p50, 2) if p50 is not None else None,
        "latency_p95_ms": round(p95, 2) if p95 is not None else None,
        "cache_hit_ratio": cache_ratio,
        "errors": errors,
    }


def load_rows(
    logs_db: str = DEFAULT_LOGS_DB,
    hours: float = 24,
    now: dt.datetime | None = None,
) -> list[tuple[str, str, str, Any, Any]]:
    """Read (provider, model, status, latency, token_usage) rows from the last N hours."""
    if not os.path.isfile(logs_db):
        return []
    ref = now or dt.datetime.now(dt.timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=dt.timezone.utc)
    cutoff = (ref.astimezone(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    con = sqlite3.connect(f"file:{logs_db}?mode=ro", uri=True)
    try:
        return con.execute(
            """
            SELECT provider, model, status, latency, token_usage
            FROM logs
            WHERE object_type != 'list' AND model != '' AND datetime(timestamp) >= datetime(?)
            ORDER BY datetime(timestamp) ASC
            """,
            (cutoff,),
        ).fetchall()
    finally:
        con.close()


def build_profiles(
    rows: Iterable[tuple[str, str, str, Any, Any]],
    window_hours: float = 24,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Group rows by (provider, model) and compute observed profiles."""
    grouped: dict[str, list[tuple[str, Any, Any]]] = {}
    for provider, model, status, latency, token_usage in rows:
        prov = (provider or "").strip()
        mod = (model or "").strip()
        if not mod:
            continue
        key = f"{prov}/{mod}" if prov else mod
        grouped.setdefault(key, []).append((status, latency, token_usage))

    ref = now or dt.datetime.now(dt.timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=dt.timezone.utc)
    return {
        "generated_at": ref.astimezone(dt.timezone.utc).isoformat(),
        "window_hours": window_hours,
        "models": {key: summarize_rows(vals) for key, vals in sorted(grouped.items())},
    }


def write_profiles(data: dict[str, Any], out_path: str = DEFAULT_OUT) -> None:
    """Write profiles.json atomically (temp file + rename in the same directory)."""
    resolved = os.path.abspath(os.path.expanduser(out_path))
    parent = os.path.dirname(resolved)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".profiles.", suffix=".json", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_path, resolved)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def format_table(data: dict[str, Any]) -> str:
    models = data.get("models") or {}
    if not models:
        return f"No observed models in the last {data.get('window_hours')}h."
    header = ("model", "req", "ok%", "p50ms", "p95ms", "cache", "err")
    lines = ["  ".join(header)]
    for key, p in sorted(models.items()):
        ok = "-" if p.get("success_rate") is None else f"{p['success_rate'] * 100:.1f}"
        p50 = "-" if p.get("latency_p50_ms") is None else f"{p['latency_p50_ms']:.0f}"
        p95 = "-" if p.get("latency_p95_ms") is None else f"{p['latency_p95_ms']:.0f}"
        cache = "-" if p.get("cache_hit_ratio") is None else f"{p['cache_hit_ratio']:.2f}"
        lines.append(
            "  ".join(
                (
                    str(key),
                    str(p.get("requests", 0)),
                    ok,
                    p50,
                    p95,
                    cache,
                    str(p.get("errors", 0)),
                )
            )
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build observed per-(provider, model) profiles from Bifrost logs.db."
    )
    parser.add_argument("--logs-db", default=DEFAULT_LOGS_DB, help="Path to Bifrost logs.db.")
    parser.add_argument("--hours", type=float, default=24.0, help="Lookback window in hours.")
    parser.add_argument("--out", default=DEFAULT_OUT, help="Output profiles.json path.")
    parser.add_argument("--json", action="store_true", help="Print the profile JSON to stdout.")
    args = parser.parse_args(argv)

    if args.hours <= 0:
        print("Error: --hours must be positive.", file=sys.stderr)
        return 2
    if not os.path.isfile(args.logs_db):
        print(f"Warning: logs db not found: {args.logs_db}", file=sys.stderr)

    rows = load_rows(args.logs_db, hours=args.hours)
    data = build_profiles(rows, window_hours=args.hours)
    write_profiles(data, args.out)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(format_table(data))
        print(f"\nWrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
