#!/usr/bin/env python3
"""Ephemeral TTL-based adaptive model health store for local Bifrost.

Separates static Git configuration (providers/protocols/presets) from live
runtime health state (~/.cache/bifrost/health.json). No model is ever
permanently banned: degraded entries expire automatically after an exponential
cooldown (or clear immediately on a successful active/passive signal).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import urllib.request
from typing import Any, Iterator

DEFAULT_HEALTH_PATH = os.path.expanduser(
    os.environ.get("BIFROST_HEALTH_PATH", "~/.cache/bifrost/health.json")
)
DEFAULT_LOGS_DB = os.path.expanduser(
    os.environ.get("BIFROST_LOGS_DB", "~/.config/bifrost/logs.db")
)

# Exponential cooldown ladders (seconds) by error class — always bounded, never permanent.
BACKOFF_LADDERS: dict[str, tuple[int, ...]] = {
    "transient_5xx": (300, 900, 3600, 7200),
    "rate_limit_429": (300, 900, 3600, 7200),
    "timeout": (300, 900, 3600, 7200),
    "auth_billing": (1800, 7200, 21600, 43200),
    "bad_request_400": (1800, 7200, 21600, 43200),
}
OK_TTL_SECONDS = 86400  # 24h informational freshness window for healthy probes
SCHEMA_VERSION = 1

GATEWAY_MODELS_URL = "http://127.0.0.1:8088/openai/v1/models"

# (tag, pattern) ordered by priority; each pattern is searched case-insensitively against model_id only.
CAPABILITY_PATTERNS: list[tuple[str, str]] = [
    ("tier:reasoning", r"o[0-9]|thinking|reasoner|r1|deepthink"),
    ("tier:fast", r"flash|haiku|mini|turbo|fast|cheap"),
    ("capability:vision", r"vision|vl\b|vlm|multimodal|4o|gemini"),
]


def classify_error(http_status: int, message: str = "") -> str:
    msg = (message or "").lower()
    if http_status in (401, 402, 403) or any(
        k in msg for k in ("credentials_exhausted", "insufficient", "quota", "billing", "payment", "unauthorized")
    ):
        return "auth_billing"
    if http_status == 429 or "rate_limit" in msg or "too many requests" in msg:
        return "rate_limit_429"
    if http_status in (400, 404, 422):
        return "bad_request_400"
    if http_status in (408, 499, 504) or "timed out" in msg or "timeout" in msg:
        return "timeout"
    return "transient_5xx"


def compute_cooldown(
    reason_class: str,
    consecutive_failures: int,
    ladder: tuple[int, ...] | None = None,
) -> int:
    use_ladder = ladder or BACKOFF_LADDERS.get(reason_class, BACKOFF_LADDERS["transient_5xx"])
    idx = max(0, min(consecutive_failures - 1, len(use_ladder) - 1))
    return use_ladder[idx]


@contextlib.contextmanager
def _health_lock(path: str = DEFAULT_HEALTH_PATH) -> Iterator[None]:
    """Serialize cross-process read-modify-write updates to health.json via flock."""
    resolved = os.path.abspath(os.path.expanduser(path))
    parent = os.path.dirname(resolved)
    os.makedirs(parent, exist_ok=True)
    lock_path = os.path.join(parent, f".{os.path.basename(resolved)}.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def load_health(path: str = DEFAULT_HEALTH_PATH) -> dict[str, Any]:
    if not os.path.isfile(path):
        return {"schema_version": SCHEMA_VERSION, "entries": {}}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {"schema_version": SCHEMA_VERSION, "entries": {}}
    if isinstance(data, dict) and isinstance(data.get("entries"), dict):
        sv = data.get("schema_version", 1)
        if not isinstance(sv, int) or isinstance(sv, bool) or sv < 1 or sv > SCHEMA_VERSION:
            raise SystemExit(
                f"Unsupported health.json schema_version={sv!r} (max supported: {SCHEMA_VERSION}): {path}"
            )
        data["schema_version"] = SCHEMA_VERSION
        return data
    return {"schema_version": SCHEMA_VERSION, "entries": {}}


def save_health(data: dict[str, Any], path: str = DEFAULT_HEALTH_PATH) -> None:
    data["schema_version"] = SCHEMA_VERSION
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent,
            prefix=".health.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = tf.name
            json.dump(data, tf, indent=2, sort_keys=True)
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


def record_result(
    store: dict[str, Any],
    slug: str,
    *,
    ok: bool,
    http_status: int = 200,
    message: str = "",
    source: str = "active",
    now_ts: float | None = None,
    min_failures_to_degrade: int = 1,
    cooldown_ladder: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    now = time.time() if now_ts is None else now_ts
    entries = store.setdefault("entries", {})
    prev = entries.get(slug) or {}

    if ok:
        rec = {
            "status": "ok",
            "reason_class": "ok",
            "http_status": http_status or 200,
            "consecutive_failures": 0,
            "last_checked_at": int(now),
            "last_success_at": int(now),
            "next_probe_at": int(now + OK_TTL_SECONDS),
            "ttl_seconds": OK_TTL_SECONDS,
            "source": source,
            "detail": "",
        }
    else:
        reason = classify_error(http_status, message)
        fails = int(prev.get("consecutive_failures") or 0) + 1
        threshold = max(1, int(min_failures_to_degrade))
        if fails < threshold:
            rec = {
                "status": "ok" if prev.get("status") == "ok" else "unknown",
                "reason_class": reason,
                "http_status": http_status,
                "consecutive_failures": fails,
                "last_checked_at": int(now),
                "last_success_at": prev.get("last_success_at"),
                "next_probe_at": int(now),
                "ttl_seconds": 0,
                "source": source,
                "detail": (message or "")[:120],
            }
        else:
            step = fails - threshold + 1
            ttl = compute_cooldown(reason, step, ladder=cooldown_ladder)
            rec = {
                "status": "degraded",
                "reason_class": reason,
                "http_status": http_status,
                "consecutive_failures": fails,
                "last_checked_at": int(now),
                "last_success_at": prev.get("last_success_at"),
                "next_probe_at": int(now + ttl),
                "ttl_seconds": ttl,
                "source": source,
                "detail": (message or "")[:120],
            }
    entries[slug] = rec
    return rec


def update_health_entry(
    slug: str,
    *,
    ok: bool,
    http_status: int = 200,
    message: str = "",
    source: str = "runtime",
    path: str = DEFAULT_HEALTH_PATH,
    now_ts: float | None = None,
    min_failures_to_degrade: int = 2,
    cooldown_ladder: tuple[int, ...] | None = (60, 180, 300),
) -> dict[str, Any]:
    """Process-safe locked read-modify-write update of a single model entry in health.json."""
    with _health_lock(path):
        store = load_health(path)
        rec = record_result(
            store,
            slug,
            ok=ok,
            http_status=http_status,
            message=message,
            source=source,
            now_ts=now_ts,
            min_failures_to_degrade=min_failures_to_degrade,
            cooldown_ladder=cooldown_ladder,
        )
        save_health(store, path)
        return rec


def effective_status(entry: dict[str, Any] | None, now_ts: float | None = None) -> tuple[str, str]:
    """Return `(effective_status, badge_detail)` honoring automatic TTL expiry."""
    if not isinstance(entry, dict):
        return "unknown", ""
    now = time.time() if now_ts is None else now_ts
    status = str(entry.get("status") or "unknown")
    next_probe = float(entry.get("next_probe_at") or 0)
    if status == "degraded":
        if next_probe > now:
            rem_min = max(1, int((next_probe - now + 59) // 60))
            reason = str(entry.get("reason_class") or "degraded")
            return "degraded", f"{reason}, retry ~{rem_min}m"
        # Cooldown expired: automatically returns to unknown (eligible again).
        return "unknown", "cooldown expired"
    if status == "ok":
        return "ok", ""
    return "unknown", ""


def ingest_from_logs(
    store: dict[str, Any],
    logs_db: str = DEFAULT_LOGS_DB,
    *,
    lookback_hours: float = 6.0,
    min_consecutive_errors: int = 2,
    now_ts: float | None = None,
) -> int:
    """Passively update health state from recent Bifrost SQLite logs (bounded lookback)."""
    if not os.path.isfile(logs_db):
        return 0
    now = time.time() if now_ts is None else now_ts
    cutoff = dt.datetime.fromtimestamp(now - lookback_hours * 3600, tz=dt.timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    con = sqlite3.connect(f"file:{logs_db}?mode=ro", uri=True)
    try:
        rows = con.execute(
            """
            SELECT provider, model, status, COALESCE(error_details, ''), timestamp
            FROM logs
            WHERE object_type != 'list' AND model != '' AND datetime(timestamp) >= datetime(?)
            ORDER BY datetime(timestamp) ASC
            """,
            (cutoff,),
        ).fetchall()
    finally:
        con.close()

    # Aggregate consecutive trailing outcomes per slug within the lookback window.
    by_slug: dict[str, list[tuple[str, str]]] = {}
    for prov, model, status, err_det, _ts in rows:
        slug = model if (not prov or model.startswith(f"{prov}/")) else f"{prov}/{model}"
        by_slug.setdefault(slug, []).append((status, err_det))

    updated = 0
    for slug, events in by_slug.items():
        last_status, last_err = events[-1]
        if last_status == "success":
            record_result(store, slug, ok=True, http_status=200, source="passive", now_ts=now)
            updated += 1
            continue
        trailing_errs = 0
        for st, _e in reversed(events):
            if st == "success":
                break
            trailing_errs += 1
        if trailing_errs >= min_consecutive_errors:
            http_code = 0
            msg = last_err
            try:
                j = json.loads(last_err)
                http_code = int(j.get("status_code") or 0)
                err_obj = j.get("error")
                if isinstance(err_obj, dict):
                    msg = str(err_obj.get("message") or err_obj.get("error") or last_err)
            except Exception:
                pass
            record_result(
                store,
                slug,
                ok=False,
                http_status=http_code,
                message=msg,
                source="passive",
                now_ts=now,
            )
            updated += 1
    return updated


def fetch_gateway_models(url: str = GATEWAY_MODELS_URL, timeout: float = 5.0) -> list[dict[str, Any]]:
    """Fetch the model list from the local Bifrost gateway with proxy bypass.

    Returns the ``data`` array from the /openai/v1/models response, or an empty list on error.
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return []
    return [item for item in payload.get("data", []) if isinstance(item, dict) and "id" in item]


def annotate_model_capabilities(
    providers: list[dict[str, Any]],
    health_entries: dict[str, Any] | None = None,
    free_providers: set[str] | None = None,
) -> dict[str, Any]:
    """Derive capability tags for each model from pattern matching on the model ID.

    Pure and testable: accepts the ``data`` list from /openai/v1/models directly.
    No hardcoded model names — only patterns.

    Args:
        providers:      list of model objects, each with at least ``"id"`` (``"provider/model"``).
        health_entries: health store entries dict (for latency_p50_ms if recorded).
        free_providers: provider keys that are quota-free (from BIFROST_MCP_FREE_PROVIDERS env var).

    Returns:
        ``{"models": {"provider/model": {"tags": [...], "latency_p50_ms": N|null}}}``
    """
    health_entries = health_entries or {}
    free_providers = free_providers or set()
    models: dict[str, Any] = {}

    for item in providers:
        full_id: str = str(item.get("id", ""))
        if not full_id:
            continue

        if "/" in full_id:
            provider_key, model_id = full_id.split("/", 1)
        else:
            provider_key, model_id = "", full_id

        tags: list[str] = []

        for tag, pattern in CAPABILITY_PATTERNS:
            if re.search(pattern, model_id, re.IGNORECASE):
                tags.append(tag)

        # capability:tools — conservative default; always true.
        tags.append("capability:tools")

        if provider_key == "local":
            tags.append("provider_class:local")

        if free_providers and provider_key in free_providers:
            if "provider_class:quota_free" not in tags:
                tags.append("provider_class:quota_free")

        model_ratio = item.get("model_ratio")
        if isinstance(model_ratio, (int, float)) and not isinstance(model_ratio, bool) and model_ratio == 0:
            if "provider_class:quota_free" not in tags:
                tags.append("provider_class:quota_free")

        entry = health_entries.get(full_id) or {}
        latency_p50_ms: int | None = entry.get("latency_p50_ms")

        models[full_id] = {"tags": tags, "latency_p50_ms": latency_p50_ms}

    return {"models": models}


def _capabilities_summary(cap: dict[str, Any]) -> str:
    """Compact one-line summary of annotated capability data."""
    models = cap.get("models", {})
    total = len(models)
    counters: dict[str, int] = {}
    for entry in models.values():
        for tag in entry.get("tags", []):
            counters[tag] = counters.get(tag, 0) + 1
    parts = [f"total={total}"]
    for tag in ("tier:reasoning", "tier:fast", "capability:vision", "capability:tools",
                "provider_class:local", "provider_class:quota_free"):
        n = counters.get(tag)
        if n:
            parts.append(f"{tag.split(':', 1)[-1]}={n}")
    return "capabilities: " + "  ".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or update Bifrost ephemeral model health state.")
    parser.add_argument("--health", default=DEFAULT_HEALTH_PATH, help="Path to health.json.")
    parser.add_argument("--logs-db", default=DEFAULT_LOGS_DB, help="Path to Bifrost logs.db.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("show", help="Print current effective health states (honoring TTL expiry).")

    p_ing = sub.add_parser("ingest-logs", help="Passively update health state from recent logs.db.")
    p_ing.add_argument("--hours", type=float, default=6.0)
    p_ing.add_argument("--min-errors", type=int, default=2)

    p_clr = sub.add_parser("clear", help="Clear degraded cooldowns (all or matching prefix/slug).")
    p_clr.add_argument("prefix", nargs="?", default="", help="Optional provider/model prefix to clear.")

    p_cap = sub.add_parser("capabilities", help="Annotate live gateway models with capability tags.")
    p_cap.add_argument("--gateway", default=GATEWAY_MODELS_URL, help="Bifrost /openai/v1/models URL.")
    p_cap.add_argument("--timeout", type=float, default=5.0, help="HTTP fetch timeout in seconds.")

    args = parser.parse_args()
    store = load_health(args.health)

    if args.cmd == "ingest-logs":
        with _health_lock(args.health):
            store = load_health(args.health)
            n = ingest_from_logs(
                store, args.logs_db, lookback_hours=args.hours, min_consecutive_errors=args.min_errors
            )
            save_health(store, args.health)
        print(f"Updated {n} model health record(s) from {args.logs_db} -> {args.health}")
        return 0

    if args.cmd == "clear":
        with _health_lock(args.health):
            store = load_health(args.health)
            entries = store.get("entries", {})
            if not args.prefix:
                removed = len(entries)
                store["entries"] = {}
            else:
                keep = {k: v for k, v in entries.items() if not k.startswith(args.prefix)}
                removed = len(entries) - len(keep)
                store["entries"] = keep
            save_health(store, args.health)
        print(f"Cleared {removed} health record(s) from {args.health}")
        return 0

    if args.cmd == "capabilities":
        raw_models = fetch_gateway_models(url=args.gateway, timeout=args.timeout)
        free_env = os.environ.get("BIFROST_MCP_FREE_PROVIDERS", "")
        free_set = {p.strip() for p in free_env.split(",") if p.strip()}
        cap = annotate_model_capabilities(raw_models, health_entries=store.get("entries", {}), free_providers=free_set)
        if args.json:
            print(json.dumps({"model_capabilities": cap}, indent=2))
        else:
            print(_capabilities_summary(cap))
            for slug in sorted(cap["models"]):
                tags = ", ".join(cap["models"][slug]["tags"])
                lat = cap["models"][slug]["latency_p50_ms"]
                lat_s = f" latency={lat}ms" if lat is not None else ""
                print(f"  {slug}: {tags}{lat_s}")
        return 0

    # show (default)
    entries = store.get("entries", {})
    if args.json:
        raw_models = fetch_gateway_models()
        free_env = os.environ.get("BIFROST_MCP_FREE_PROVIDERS", "")
        free_set = {p.strip() for p in free_env.split(",") if p.strip()}
        cap = annotate_model_capabilities(raw_models, health_entries=entries, free_providers=free_set)
        print(json.dumps({
            "schema_version": store.get("schema_version", SCHEMA_VERSION),
            "entries": entries,
            "model_capabilities": cap,
        }, indent=2))
        return 0
    if not entries:
        print(f"No health records in {args.health}.")
        return 0
    for slug in sorted(entries):
        eff, detail = effective_status(entries[slug])
        src = entries[slug].get("source", "?")
        suffix = f" ({detail})" if detail else ""
        print(f"  {eff:8s} [{src:7s}] {slug}{suffix}")
    # Compact capability summary at the bottom of human-readable show output.
    raw_models = fetch_gateway_models()
    free_env = os.environ.get("BIFROST_MCP_FREE_PROVIDERS", "")
    free_set = {p.strip() for p in free_env.split(",") if p.strip()}
    cap = annotate_model_capabilities(raw_models, health_entries=entries, free_providers=free_set)
    if cap["models"]:
        print(_capabilities_summary(cap))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
