#!/usr/bin/env python3
"""Provider-agnostic local stdio MCP bridge for Bifrost."""

from __future__ import annotations

import base64
from collections import OrderedDict
import concurrent.futures
import datetime as _dt
import hashlib
import http.client
import importlib.util
import json
import math
import os
import re
import shutil
import sqlite3
import socket
import ssl
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

_ROLE_UA_RE = re.compile(r"\brole=([A-Za-z0-9_-]+)\b")

BIFROST_BASE_URL = (
    os.environ.get("GATEWAY_BASE_URL") or os.environ.get("BIFROST_BASE_URL") or "http://127.0.0.1:8088"
).rstrip("/")
BIFROST_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "bifrost",
)
AGENT_CONFIG_DIR = os.path.expanduser(
    os.environ.get("AGENT_CONFIG_HOME")
    or os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "agent")
)
AGENT_GATEWAY_CONFIG_PATH = os.path.expanduser(
    os.environ.get("AGENT_GATEWAY_CONFIG") or os.path.join(AGENT_CONFIG_DIR, "gateway.json")
)
BIFROST_CATALOG_PATH = os.path.expanduser(
    os.environ.get("BIFROST_CATALOG_PATH", "~/.codex/bifrost-catalog.json")
)
BIFROST_CONFIG_DB = os.path.expanduser(
    os.environ.get("BIFROST_CONFIG_DB", os.path.join(BIFROST_DIR, "config.db"))
)
BIFROST_LOGS_DB = os.path.expanduser(
    os.environ.get("BIFROST_LOGS_DB", os.path.join(BIFROST_DIR, "logs.db"))
)
BIFROST_POLICY_PATH = os.path.expanduser(
    os.environ.get("BIFROST_POLICY_PATH", os.path.join(BIFROST_DIR, "ai-providers-policy.md"))
)
BIFROST_ROLES_PATH = os.path.expanduser(
    os.environ.get("AGENT_ROLES_PATH")
    or os.environ.get("BIFROST_ROLES_PATH")
    or os.path.join(BIFROST_DIR, "roles.json")
)
_DEFAULT_BIFROST_ROLES_PATH = BIFROST_ROLES_PATH
BIFROST_HEALTH_PATH = os.path.expanduser(
    os.environ.get("BIFROST_HEALTH_PATH", "~/.cache/bifrost/health.json")
)
CODEX_CONFIG_PATH = os.path.expanduser(
    os.environ.get("CODEX_CONFIG_PATH", "~/.codex/config.toml")
)
CODEX_DIR = os.path.dirname(CODEX_CONFIG_PATH)
MIN_MAX_TOKENS = 256
MAX_MAX_TOKENS = 131072
DEFAULT_TIMEOUT_S = 300
MIN_TIMEOUT_S = 10
MAX_TIMEOUT_S = 3600


def _parse_bounded_int(raw: str | None, default: int, lo: int = 1, hi: int = 32) -> int:
    try:
        val = int((raw or "").strip())
    except ValueError:
        return default
    return max(lo, min(val, hi))


DEFAULT_ANTHROPIC_MAX_TOKENS = _parse_bounded_int(
    os.environ.get("BIFROST_ANTHROPIC_MAX_TOKENS"),
    default=32768,
    lo=MIN_MAX_TOKENS,
    hi=MAX_MAX_TOKENS,
)
DEFAULT_ANTHROPIC_HIGH_MAX_TOKENS = _parse_bounded_int(
    os.environ.get("BIFROST_ANTHROPIC_HIGH_MAX_TOKENS"),
    default=49152,
    lo=MIN_MAX_TOKENS,
    hi=MAX_MAX_TOKENS,
)


def _parse_nonneg_float(raw: str | None, default: float = 0.0, hi: float = float(MAX_TIMEOUT_S)) -> float:
    try:
        val = float((raw or "").strip())
    except ValueError:
        return default
    if not math.isfinite(val) or val < 0:
        return default
    return min(val, hi)


DEFAULT_STREAM_IDLE_TIMEOUT_S = _parse_nonneg_float(os.environ.get("BIFROST_STREAM_IDLE_TIMEOUT_S"), default=0.0)


def _parse_max_workers(raw: str | None, default: int = 8) -> int:
    return _parse_bounded_int(raw, default=default, lo=2, hi=32)


def _parse_provider_limits(raw: str | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in (raw or "").split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        prov = k.strip().lower()
        if not prov:
            continue
        try:
            lim = int(v.strip())
        except ValueError:
            continue
        if lim >= 1:
            out[prov] = min(lim, 32)
    return out


MAX_CONCURRENT_REQUESTS = _parse_max_workers(os.environ.get("BIFROST_MCP_MAX_WORKERS"))
DEFAULT_PROVIDER_CONCURRENCY = _parse_bounded_int(
    os.environ.get("BIFROST_PROVIDER_CONCURRENCY"), default=4, lo=1, hi=32
)
PROVIDER_CONCURRENCY_LIMITS = _parse_provider_limits(os.environ.get("BIFROST_PROVIDER_LIMITS"))
BREAKER_FAIL_THRESHOLD = 2
BREAKER_COOLDOWNS = (60, 180, 300)
MAX_IMAGES_PER_CALL = 8
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 25 * 1024 * 1024
def _default_codex_bin() -> str:
    explicit = os.environ.get("CODEX_BIN", "").strip()
    if explicit:
        return os.path.expanduser(explicit)
    for env_key in ("BIFROST_BIN_DIR", "AGENT_BIN_DIR"):
        bdir = os.environ.get(env_key, "").strip()
        if bdir:
            cand = os.path.join(os.path.expanduser(bdir), "codex")
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    for pref_key in ("BIFROST_PREFIX", "PREFIX"):
        pref = os.environ.get(pref_key, "").strip()
        if pref:
            cand = os.path.join(os.path.expanduser(pref), "bin", "codex")
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    found = shutil.which("codex")
    if found:
        return found
    return os.path.expanduser("~/.local/bin/codex")


CODEX_BIN = _default_codex_bin()

ANTHROPIC_PROVIDERS = {
    x.strip().lower()
    for x in os.environ.get("BIFROST_ANTHROPIC_PROVIDERS", "").split(",")
    if x.strip()
}
CHAT_PROVIDERS = {
    x.strip().lower()
    for x in os.environ.get("BIFROST_CHAT_PROVIDERS", "").split(",")
    if x.strip()
}

SERVER_NAME = "bifrost-models"
SERVER_VERSION = "2.2.1"
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
DEFAULT_DETACH_AFTER_S = 230.0
MAX_DETACH_AFTER_S = 290.0
DEFAULT_BG_TIMEOUT_S = 600
MAX_ASYNC_JOBS = 64
MAX_RUNNING_JOBS = 32
ASYNC_JOB_TTL_S = 3600.0
LCP_MIN_STABLE_CHARS = 4096
LCP_MAX_PREFIX_CHARS = 512_000
LCP_LRU_PER_MODEL = 8
_TRANSPORT_MODE = "inproc"  # Flipped to "mcp-stdio" ONLY inside main()
_SCRIPT_PATH = os.path.abspath(__file__)
_SERVER_VER_RE = re.compile(r'^SERVER_VERSION\s*=\s*"([^"]+)"', re.MULTILINE)
_ON_DISK_VER_CACHE: list[Any] = [0.0, None]
_ON_DISK_VER_TTL_S = 30.0
BIFROST_QUORUM_RECEIPTS_PATH = os.path.expanduser(
    os.environ.get("BIFROST_QUORUM_RECEIPTS_PATH", "~/.cache/bifrost/quorum-receipts.jsonl")
)
BIFROST_LOGS_DB_PATH = os.path.expanduser(
    os.environ.get("BIFROST_LOGS_DB_PATH", os.path.join(BIFROST_DIR, "logs.db"))
)
_RECEIPTS_LOCK = threading.Lock()
_EVENT_LOG_LOCK = threading.Lock()
CACHE_HINT_MIN_CHARS = 16000
ANTHROPIC_AUTO_CACHE_SYSTEM_CHARS = 4096
MAX_CACHE_PREFIX_FILES = 16
MAX_CACHE_PREFIX_FILE_BYTES = 512 * 1024
MAX_CACHE_PREFIX_TOTAL_BYTES = 1024 * 1024
MAX_THREADS = 64
MAX_THREAD_TURNS = 40
_THREAD_ID_RE = re.compile(r"\A[A-Za-z0-9_.:-]{1,64}\Z")
_TRANSIENT_STATUS_CODES = frozenset({429, 500, 502, 503, 504}) | frozenset(range(520, 530))
_TRANSIENT_ERROR_CODES = frozenset({
    "upstream_error",
    "overloaded",
    "overloaded_error",
    "server_error",
    "rate_limit_exceeded",
    "service_unavailable",
    "timeout",
    "connection_error",
})


def _is_transient_status_or_code(status_code: int | None, error_code: str | None) -> bool:
    if status_code is not None:
        if status_code in _TRANSIENT_STATUS_CODES:
            return True
        if 400 <= status_code < 500:
            return False
    if error_code and error_code.strip().lower() in _TRANSIENT_ERROR_CODES:
        return True
    return False


class BifrostUpstreamError(RuntimeError):
    """Typed HTTP/SSE/transport failure carrying structured status & transience (no regex scraping)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        transient: bool | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.payload = payload
        self.transient = (
            _is_transient_status_or_code(status_code, error_code)
            if transient is None
            else bool(transient)
        )


class StreamDeadlineError(TimeoutError):
    """Wall-clock deadline expired after upstream accepted the stream (prefill/thinking started)."""


class BudgetExceededError(RuntimeError):
    """Hard 100% spend cap hit (Paperclip hard-pause semantics; never cascades fallback)."""


def _emit_mcp_event(event: str, **fields: Any) -> None:
    path = os.environ.get("BIFROST_MCP_EVENT_LOG", "").strip()
    if not path:
        return
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "event": event,
        **fields,
    }
    try:
        expanded = os.path.expanduser(path)
        parent = os.path.dirname(os.path.abspath(expanded))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with _EVENT_LOG_LOCK:
            with open(expanded, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            try:
                os.chmod(expanded, 0o600)
            except OSError:
                pass
    except OSError:
        pass


def _query_rolling_24h_spend(logs_db_path: str | None = None) -> float | None:
    db_path = os.path.expanduser(logs_db_path or os.environ.get("BIFROST_LOGS_DB_PATH") or BIFROST_LOGS_DB_PATH)
    if not os.path.isfile(db_path):
        return None
    con = None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        row = con.execute(
            "SELECT COALESCE(SUM(COALESCE(cost, 0.0)), 0.0) FROM logs "
            "WHERE datetime(substr(replace(timestamp, 'T', ' '), 1, 19)) >= datetime('now', '-1 day')"
        ).fetchone()
        return float(row[0]) if row and row[0] is not None else 0.0
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass


def _check_daily_budget_guard(role: str | None, model: str) -> None:
    raw = os.environ.get("BIFROST_MCP_DAILY_BUDGET_USD", "").strip()
    if not raw:
        return
    try:
        cap = float(raw)
    except ValueError:
        return
    if cap <= 0.0:
        return
    try:
        spent = _query_rolling_24h_spend()
    except sqlite3.Error as exc:
        # Fail-closed when a daily budget cap is explicitly configured
        _emit_mcp_event("budget_error", role=role, model=model, error=str(exc))
        raise BudgetExceededError(
            f"[budget-paused] Failed to read rolling 24h spend from logs.db ({exc}); "
            "failing closed because BIFROST_MCP_DAILY_BUDGET_USD is active."
        ) from exc
    if spent is not None and spent >= cap:
        _emit_mcp_event("budget_paused", role=role, model=model, spent_usd=round(spent, 4), cap_usd=cap)
        raise BudgetExceededError(
            f"[budget-paused] Rolling 24h spend ${spent:.4f} >= cap ${cap:.2f} "
            f"(BIFROST_MCP_DAILY_BUDGET_USD); hard-pausing call to prevent runaway overnight spend."
        )


def _safe_int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _mask_prior_observations(
    prior_history: list[dict[str, str]],
    *,
    enabled: bool | None = None,
    keep_turns: int | None = None,
    min_chars: int | None = None,
) -> list[dict[str, str]]:
    """JetBrains Observation Masking (arXiv:2508.21433) for older bulky user turns in stateful threads.

    Preserves static `cache_prefix` and `system` byte-identically while replacing older
    bulky user observations outside the trailing `keep_turns` window with deterministic placeholders.
    """
    if enabled is None:
        enabled = os.environ.get("BIFROST_MCP_OBSERVATION_MASKING", "").strip().lower() in ("1", "true", "yes")
    if not enabled or not prior_history:
        return prior_history
    kt = keep_turns if keep_turns is not None else _safe_int_env("BIFROST_MCP_MASK_KEEP_TURNS", 3)
    mc = min_chars if min_chars is not None else _safe_int_env("BIFROST_MCP_MASK_MIN_CHARS", 1200)
    user_indices = [idx for idx, m in enumerate(prior_history) if m.get("role") == "user"]
    if len(user_indices) <= max(0, kt):
        return prior_history
    maskable = set(user_indices[: len(user_indices) - max(0, kt)])
    masked: list[dict[str, str]] = []
    for idx, msg in enumerate(prior_history):
        if idx in maskable:
            txt = str(msg.get("content") or "")
            if len(txt) >= max(1, mc):
                digest = hashlib.sha256(txt.encode("utf-8", errors="replace")).hexdigest()[:12]
                masked.append({
                    "role": "user",
                    "content": f"[masked observation: {len(txt)} chars, sha256={digest}, msg_idx={idx}]",
                })
                continue
        masked.append(msg)
    return masked


class _CallResult(tuple):
    """2-tuple `(display_text, footer)` carrying structured `visible_text` and `truncated` bool."""

    visible_text: str
    truncated: bool

    def __new__(
        cls,
        display_text: str,
        footer: str,
        *,
        visible_text: str = "",
        truncated: bool = False,
    ) -> _CallResult:
        obj = super().__new__(cls, (display_text, footer))
        obj.visible_text = visible_text
        obj.truncated = bool(truncated)
        return obj


def _extract_error_fields(data: dict[str, Any]) -> tuple[int | None, str | None]:
    """Extract `(status_code, error_code)` directly from a parsed JSON error dict."""
    status_code: int | None = None
    err_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
    resp_obj = data.get("response") if isinstance(data.get("response"), dict) else {}
    resp_err = resp_obj.get("error") if isinstance(resp_obj.get("error"), dict) else {}

    for cand in (
        data.get("status_code"),
        err_obj.get("status_code"),
        resp_obj.get("status_code"),
        resp_err.get("status_code"),
    ):
        if isinstance(cand, int) and not isinstance(cand, bool) and 100 <= cand <= 599:
            status_code = cand
            break
        if isinstance(cand, str) and cand.strip().isdigit():
            val = int(cand.strip())
            if 100 <= val <= 599:
                status_code = val
                break

    error_code: str | None = None
    for cand in (
        err_obj.get("code"),
        err_obj.get("type"),
        resp_err.get("code"),
        resp_err.get("type"),
        data.get("code"),
    ):
        if isinstance(cand, str) and cand.strip():
            error_code = cand.strip()
            break
    return status_code, error_code


def _raise_sse_error(data: dict[str, Any]) -> None:
    status_code, error_code = _extract_error_fields(data)
    raise BifrostUpstreamError(
        f"Streaming error: {json.dumps(data, ensure_ascii=False)}",
        status_code=status_code,
        error_code=error_code,
        payload=data,
    )

DEFAULT_SERVER_INSTRUCTIONS = (
    f"Local stdio MCP bridge to Bifrost ({BIFROST_BASE_URL}). "
    "Use list_models to discover available <provider>/<model> slugs dynamically, "
    "ask_model (by model slug or abstract role from roles.json; supports optional 'cache_prefix' and stateful 'thread_id' for high cache-hit multi-turn long-context sessions) for a single call, "
    "compare_models (by models or roles; supports 'cache_prefix' and 'thread_id') for parallel second opinions, "
    "SSE streaming is enabled by default for long-running calls, and compare_models is preferred "
    "over separate ask_model calls when an MCP host serializes parallel calls, "
    "run_codex_task to delegate coding tasks to local Codex CLI, and "
    "bifrost_status to inspect gateway health, roles, budgets, and recent usage."
)

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_CA_OPENERS_LOCK = threading.Lock()
_CA_OPENERS: dict[str, urllib.request.OpenerDirector] = {}


def _resolve_gateway_ca_cert() -> str | None:
    """Resolve optional PEM CA bundle path from `GATEWAY_CA_CERT_FILE` or `gateway.json` `ca_cert_file`."""
    env_ca = os.environ.get("GATEWAY_CA_CERT_FILE", "").strip()
    if env_ca:
        return os.path.expanduser(env_ca)
    ws = _load_workstation_config()
    cfg_path = os.path.expanduser(
        os.environ.get("AGENT_GATEWAY_CONFIG", "").strip()
        or str(ws.get("gateway_config") or "").strip()
        or os.path.join(_agent_config_dir(), "gateway.json")
    )
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
            if isinstance(cfg, dict):
                ca_val = str(cfg.get("ca_cert_file") or "").strip()
                if ca_val:
                    exp = os.path.expanduser(ca_val)
                    if not os.path.isabs(exp):
                        exp = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(cfg_path)), exp))
                    return exp
        except Exception:
            pass
    return None


def _get_http_opener() -> urllib.request.OpenerDirector:
    ca_path = _resolve_gateway_ca_cert()
    if not ca_path:
        return _DIRECT_OPENER
    with _CA_OPENERS_LOCK:
        cached = _CA_OPENERS.get(ca_path)
        if cached is not None:
            return cached
        if not os.path.isfile(ca_path):
            raise BifrostUpstreamError(
                f"Configured gateway ca_cert_file not found: {ca_path}",
                status_code=None,
                error_code="tls_ca_missing",
                transient=False,
            )
        ctx = ssl.create_default_context(cafile=ca_path)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=ctx),
        )
        _CA_OPENERS[ca_path] = opener
        return opener
_THREADS_LOCK = threading.Lock()
_THREADS: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
_THREAD_LOCK_STRIPES = tuple(threading.Lock() for _ in range(MAX_THREADS))
_PROVIDER_SEMS_LOCK = threading.Lock()
_PROVIDER_SEMS: dict[str, threading.BoundedSemaphore] = {}
_BREAKER_LOCK = threading.Lock()
_BREAKER_STATE: dict[str, dict[str, Any]] = {}


def _load_health_module() -> Any | None:
    here = os.path.dirname(os.path.abspath(__file__))
    cand = os.path.join(here, "bifrost_health.py")
    if not os.path.isfile(cand):
        return None
    try:
        spec = importlib.util.spec_from_file_location("_bifrost_health_runtime", cand)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    except Exception:
        return None
    return None


_HEALTH_MOD = _load_health_module()


def _get_provider_semaphore(model: str) -> threading.BoundedSemaphore:
    prov = model.split("/", 1)[0].strip().lower() if "/" in model else "_default"
    with _PROVIDER_SEMS_LOCK:
        sem = _PROVIDER_SEMS.get(prov)
        if sem is None:
            limit = PROVIDER_CONCURRENCY_LIMITS.get(prov, DEFAULT_PROVIDER_CONCURRENCY)
            sem = threading.BoundedSemaphore(limit)
            _PROVIDER_SEMS[prov] = sem
        return sem


def _extract_http_status(exc: Exception) -> int:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return 504
    if isinstance(exc, BifrostUpstreamError):
        if exc.status_code:
            return int(exc.status_code)
        return 503 if exc.transient else 0
    return 0


def _is_model_degraded(slug: str, now_ts: float | None = None) -> bool:
    now = time.time() if now_ts is None else now_ts
    mem_last_ok = 0.0
    with _BREAKER_LOCK:
        st = _BREAKER_STATE.get(slug)
        if st is not None:
            if float(st.get("degraded_until") or 0.0) > now:
                return True
            if st.get("degraded_until"):
                st["degraded_until"] = 0.0
            mem_last_ok = float(st.get("last_ok_at") or 0.0)
    if _HEALTH_MOD is not None and os.path.isfile(BIFROST_HEALTH_PATH):
        try:
            store = _HEALTH_MOD.load_health(BIFROST_HEALTH_PATH)
            rec = (store.get("entries") or {}).get(slug)
            if isinstance(rec, dict) and mem_last_ok > 0.0 and float(rec.get("last_checked_at") or 0.0) <= mem_last_ok:
                return False
            eff, _ = _HEALTH_MOD.effective_status(rec, now_ts=now)
            return eff == "degraded"
        except Exception:
            return False
    return False


def _record_model_outcome(slug: str, *, ok: bool, exc: Exception | None = None, now_ts: float | None = None) -> None:
    now = time.time() if now_ts is None else now_ts
    if ok:
        with _BREAKER_LOCK:
            _BREAKER_STATE[slug] = {"fails": 0, "degraded_until": 0.0, "last_ok_at": now}
        if _HEALTH_MOD is not None and BIFROST_HEALTH_PATH:
            try:
                _HEALTH_MOD.update_health_entry(
                    slug,
                    ok=True,
                    http_status=200,
                    source="runtime",
                    path=BIFROST_HEALTH_PATH,
                    now_ts=now,
                )
            except Exception:
                pass
        return

    if exc is None or not _is_transient_fallback_error(exc):
        return
    http_code = _extract_http_status(exc)
    with _BREAKER_LOCK:
        prev = _BREAKER_STATE.get(slug) or {}
        fails = int(prev.get("fails") or 0) + 1
        until = 0.0
        if fails >= BREAKER_FAIL_THRESHOLD:
            idx = min(fails - BREAKER_FAIL_THRESHOLD, len(BREAKER_COOLDOWNS) - 1)
            until = now + BREAKER_COOLDOWNS[idx]
        _BREAKER_STATE[slug] = {"fails": fails, "degraded_until": until}
    if _HEALTH_MOD is not None and BIFROST_HEALTH_PATH:
        try:
            _HEALTH_MOD.update_health_entry(
                slug,
                ok=False,
                http_status=http_code,
                message=str(exc)[:120],
                source="runtime",
                path=BIFROST_HEALTH_PATH,
                now_ts=now,
                min_failures_to_degrade=BREAKER_FAIL_THRESHOLD,
                cooldown_ladder=BREAKER_COOLDOWNS,
            )
        except Exception:
            pass


def _order_candidates_for_call(candidates: list[str], *, pinned_primary: bool) -> list[str]:
    """Skip degraded primaries when healthy fallbacks exist, without breaking pinned threads or failing closed."""
    if len(candidates) <= 1 or pinned_primary:
        return list(candidates)
    healthy: list[str] = []
    degraded: list[str] = []
    for c in candidates:
        if _is_model_degraded(c):
            degraded.append(c)
        else:
            healthy.append(c)
    if not healthy:
        return list(candidates)
    return healthy + degraded


def _get_thread_key_lock(thread_id: str, model: str) -> threading.Lock:
    return _THREAD_LOCK_STRIPES[hash((thread_id, model)) % len(_THREAD_LOCK_STRIPES)]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_models",
        "description": "List models available through local Bifrost (reads local catalog cache if present, or queries GET /openai/v1/models live).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "description": "Optional provider prefix filter."},
                "query": {"type": "string", "description": "Optional case-insensitive substring filter."},
                "live": {"type": "boolean", "description": "Query GET /openai/v1/models live.", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "ask_model",
        "description": "Send a single-turn or multi-turn prompt to any model routed through local Bifrost (specify either an explicit 'model' slug or an abstract 'role' from ~/.config/bifrost/roles.json). SSE streaming is enabled by default for long-running calls. Prefer compare_models over separate ask_model calls when an MCP host serializes parallel calls.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model": {"type": "string", "description": "Ad-hoc probe only: explicit '<provider>/<model>' slug. Prefer 'role' for automatic fallback_models, circuit breaking, and role SLO telemetry."},
                "role": {"type": "string", "description": "Preferred: abstract role name from ~/.config/bifrost/roles.json (e.g. 'scout', 'worker', 'critic', 'auditor', 'architect', 'editor')."},
                "prompt": {"type": "string", "description": "Single user prompt (used if messages is omitted)."},
                "messages": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "role": {"type": "string", "enum": ["system", "user", "assistant"]},
                            "content": {"type": "string"},
                        },
                        "required": ["role", "content"],
                        "additionalProperties": False,
                    },
                },
                "system": {"type": "string"},
                "cache_prefix": {
                    "type": "string",
                    "description": "Optional large static context (spec, codebase pack, World Grounding Pack) placed static-first with Anthropic cache_control breakpoints so repeated/long-context calls hit prompt cache instead of cold prefill.",
                },
                "cache_prefix_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_CACHE_PREFIX_FILES,
                    "description": "Optional list of local text file paths loaded verbatim as a deterministic, byte-identical static-first cache_prefix (prevents whitespace drift across parallel subagents/waves).",
                },
                "cache_ttl": {
                    "type": "string",
                    "enum": ["5m", "1h"],
                    "default": "5m",
                    "description": "Anthropic ephemeral cache TTL ('5m' default; use '1h' when multi-round review turns span >5 minutes of edits).",
                },
                "thread_id": {
                    "type": "string",
                    "description": "Optional session thread ID (1-64 chars of [A-Za-z0-9_.:-]) to persist multi-turn history and pinned cache_prefix in memory across follow-up calls.",
                },
                "reset_thread": {
                    "type": "boolean",
                    "default": False,
                    "description": "Clear any existing state for thread_id before executing this call.",
                },
                "images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_IMAGES_PER_CALL,
                    "description": "Optional list of local image file paths (PNG/JPEG/WEBP/GIF) to attach to the last user turn.",
                },
                "reasoning_effort": {"type": "string", "enum": ["none", "minimal", "low", "medium", "high", "xhigh", "max"]},
                "max_tokens": {"type": "integer"},
                "temperature": {"type": "number"},
                "timeout_s": {
                    "type": "integer",
                    "description": "Optional upstream timeout override (seconds). Omit to use role timeout_s or 600s background budget when detach_after_s > 0.",
                },
                "detach_after_s": {
                    "type": "number",
                    "description": "Optional sync wait cap (seconds, default 230 via BIFROST_MCP_DETACH_AFTER_S; 0 disables). If exceeded, upstream continues uninterrupted in background and returns a job_id for poll_job.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "compare_models",
        "description": "Query 2 to 6 Bifrost models or abstract roles in parallel on the same prompt (and optional images) and return responses side by side. SSE streaming is enabled by default.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "models": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 6, "description": "Ad-hoc probe only: explicit model slugs. Prefer 'roles' for automatic fallback and role telemetry."},
                "roles": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 6, "description": "Preferred: abstract role names from ~/.config/bifrost/roles.json."},
                "prompt": {"type": "string"},
                "system": {"type": "string"},
                "cache_prefix": {
                    "type": "string",
                    "description": "Optional static-first context pinned with prompt caching across all compared models.",
                },
                "cache_prefix_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_CACHE_PREFIX_FILES,
                    "description": "Optional list of local text file paths loaded once and pinned as a byte-identical static-first cache_prefix across all compared models and parallel waves.",
                },
                "cache_ttl": {
                    "type": "string",
                    "enum": ["5m", "1h"],
                    "default": "5m",
                    "description": "Anthropic ephemeral cache TTL ('5m' default; '1h' for multi-round reviews >5 minutes apart).",
                },
                "thread_id": {
                    "type": "string",
                    "description": "Optional thread ID (each compared model keeps isolated history keyed by (thread_id, model)).",
                },
                "reset_thread": {"type": "boolean", "default": False},
                "images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_IMAGES_PER_CALL,
                    "description": "Optional list of local image file paths (PNG/JPEG/WEBP/GIF) attached to each model call.",
                },
                "reasoning_effort": {"type": "string", "enum": ["none", "minimal", "low", "medium", "high", "xhigh", "max"]},
                "max_tokens": {"type": "integer"},
                "timeout_s": {
                    "type": "integer",
                    "description": "Optional upstream timeout override (seconds). Omit to use role timeout_s or 600s background budget when detach_after_s > 0.",
                },
                "detach_after_s": {
                    "type": "number",
                    "description": "Optional sync wait cap (seconds, default 230; 0 disables). If exceeded, quorum fan-out continues in background and returns a job_id for poll_job.",
                },
                "min_quorum": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Minimum successful responses required for quorum_met=true (defaults to all requested targets, fail-closed).",
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_codex_task",
        "description": "Delegate a coding or review task to local Codex CLI (`codex exec`) routed through Bifrost with loopback NO_PROXY.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "model": {"type": "string", "description": "Model slug (<provider>/<model>), optional if 'role' is set."},
                "role": {"type": "string", "description": "Abstract role name from ~/.config/bifrost/roles.json."},
                "workdir": {"type": "string"},
                "sandbox": {"type": "string", "enum": ["read-only", "workspace-write"], "default": "read-only"},
                "reasoning_effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", "max"]},
                "timeout_s": {"type": "integer", "default": DEFAULT_TIMEOUT_S},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "poll_job",
        "description": "Wait for or inspect a detached long-running ask_model / compare_models async job without interrupting its upstream stream. Omit job_id (or pass 'list') to list active/recent jobs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "Job ID returned by a detached ask_model/compare_models call, or 'list'."},
                "wait_s": {"type": "number", "default": 220, "description": "Max seconds to wait for completion before returning running status (0..240)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "bifrost_status",
        "description": "Inspect local Bifrost gateway health, budget utilization, and multi-day token/cache stats from SQLite in read-only mode.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "default": 7},
            },
            "additionalProperties": False,
        },
    },
]


def _get_server_instructions() -> str:
    if os.path.isfile(BIFROST_POLICY_PATH):
        try:
            txt = open(BIFROST_POLICY_PATH, encoding="utf-8").read().strip()
            if txt:
                return f"{DEFAULT_SERVER_INSTRUCTIONS}\n\n{txt}"
        except OSError:
            pass
    return DEFAULT_SERVER_INSTRUCTIONS


_SEND_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()


def _agent_config_dir() -> str:
    env_cfg = os.environ.get("AGENT_CONFIG_HOME", "").strip()
    if env_cfg:
        return os.path.expanduser(env_cfg)
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = os.path.expanduser(xdg_cfg) if xdg_cfg else os.path.expanduser("~/.config")
    return os.path.join(base, "agent")


def _load_workstation_config() -> dict[str, Any]:
    ws_path = os.path.expanduser(
        os.environ.get("AGENT_WORKSTATION_CONFIG", "").strip()
        or os.path.join(_agent_config_dir(), "workstation.json")
    )
    if not os.path.isfile(ws_path):
        return {}
    try:
        with open(ws_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _resolve_roles_path(explicit: str | None = None) -> str:
    if explicit:
        return os.path.expanduser(explicit)
    # Honor runtime monkeypatches of module-level BIFROST_ROLES_PATH (e.g., tests)
    if BIFROST_ROLES_PATH != _DEFAULT_BIFROST_ROLES_PATH:
        return os.path.expanduser(BIFROST_ROLES_PATH)
    for env_key in ("AGENT_ROLES_PATH", "BIFROST_ROLES_PATH"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return os.path.expanduser(val)
    ws = _load_workstation_config()
    if ws.get("roles_path"):
        return os.path.expanduser(str(ws["roles_path"]))
    neutral = os.path.join(_agent_config_dir(), "roles.json")
    if os.path.isfile(neutral):
        return neutral
    return os.path.expanduser(BIFROST_ROLES_PATH)


def _resolve_gateway() -> tuple[str, str, str]:
    """Resolve `(adapter, base_url, api_key)` dynamically from env vars, workstation.json, or gateway.json.

    Supports replaceable adapters: `bifrost` (default), `openai-compatible` (LiteLLM/OpenRouter/vLLM),
    and `anthropic-compatible`. Env vars take precedence over file config.
    """
    adapter = ""
    base_url = ""
    api_key = ""
    ws = _load_workstation_config()
    cfg_path = os.path.expanduser(
        os.environ.get("AGENT_GATEWAY_CONFIG", "").strip()
        or str(ws.get("gateway_config") or "").strip()
        or os.path.join(_agent_config_dir(), "gateway.json")
    )
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
            if isinstance(cfg, dict):
                adapter = str(cfg.get("adapter") or "").strip().lower()
                base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
                key_env = str(cfg.get("api_key_env") or "").strip()
                if key_env:
                    api_key = os.environ.get(key_env, "").strip()
        except Exception:
            pass
    env_adapter = os.environ.get("GATEWAY_ADAPTER", "").strip().lower()
    if env_adapter:
        adapter = env_adapter
    env_url = (os.environ.get("GATEWAY_BASE_URL") or "").strip().rstrip("/")
    if env_url:
        base_url = env_url
    env_key = os.environ.get("GATEWAY_API_KEY", "").strip()
    if env_key:
        api_key = env_key
    if not adapter:
        adapter = "bifrost"
    if not base_url:
        base_url = BIFROST_BASE_URL
    return adapter, base_url, api_key


def _gateway_endpoint(kind: str) -> tuple[str, dict[str, str], str]:
    """Return `(url, auth_headers, adapter)` for `models|chat|responses|anthropic` across replaceable gateways."""
    adapter, base, api_key = _resolve_gateway()
    auth: dict[str, str] = {}
    if adapter == "anthropic-compatible":
        if api_key:
            auth["x-api-key"] = api_key
        auth["anthropic-version"] = "2023-06-01"
    elif adapter == "openai-compatible":
        if api_key:
            auth["Authorization"] = f"Bearer {api_key}"
    else:
        if api_key:
            if kind == "anthropic":
                auth["x-api-key"] = api_key
            else:
                auth["Authorization"] = f"Bearer {api_key}"
    if adapter == "bifrost":
        paths = {
            "models": "/openai/v1/models",
            "chat": "/openai/v1/chat/completions",
            "responses": "/openai/v1/responses",
            "anthropic": "/anthropic/v1/messages",
        }
        return f"{base}{paths[kind]}", auth, adapter
    # OpenAI-compatible (LiteLLM / OpenRouter / vLLM) & Anthropic-compatible
    v1_prefix = "" if base.endswith("/v1") else "/v1"
    paths = {
        "models": f"{v1_prefix}/models",
        "chat": f"{v1_prefix}/chat/completions",
        "responses": f"{v1_prefix}/responses",
        "anthropic": f"{v1_prefix}/messages",
    }
    return f"{base}{paths[kind]}", auth, adapter


def _build_user_agent(role_val: str) -> str:
    return f"bifrost-mcp/{SERVER_VERSION} role={role_val} transport={_TRANSPORT_MODE}"


def _compute_quorum_independence(
    models: list[dict[str, Any]],
    *,
    shared_prefix: bool = True,
) -> dict[str, Any]:
    """Compute epistemic independence metrics (`providers`, `families`, `effective_n`) for a quorum."""
    ok_models = [m for m in models if isinstance(m, dict) and m.get("ok", True)]
    if not ok_models:
        return {"providers": 0, "families": 0, "shared_prefix": bool(shared_prefix), "effective_n": 0.0}
    fam_counts: dict[str, int] = {}
    provs: set[str] = set()
    for m in ok_models:
        prov = str(m.get("provider") or "").strip().lower()
        if not prov and "/" in str(m.get("model") or ""):
            prov = str(m["model"]).split("/", 1)[0].strip().lower()
        if prov:
            provs.add(prov)
        fam = str(m.get("family") or "").strip().lower()
        if not fam:
            raw_m = str(m.get("model") or m.get("target") or "unknown").strip().lower()
            fam = raw_m.split("/", 1)[1].strip() if "/" in raw_m else raw_m
        fam_counts[fam] = fam_counts.get(fam, 0) + 1
    raw_eff = sum(1.0 + 0.25 * math.log2(cnt) for cnt in fam_counts.values())
    if shared_prefix and raw_eff > 1.0:
        raw_eff = 1.0 + (raw_eff - 1.0) * 0.85
    return {
        "providers": len(provs),
        "families": len(fam_counts),
        "shared_prefix": bool(shared_prefix),
        "effective_n": round(raw_eff, 2),
    }


def _record_quorum_receipt(
    *,
    targets: list[str],
    succeeded: int,
    total: int,
    min_quorum: int,
    quorum_met: bool,
    status: str,
    prompt_text: str,
    models_meta: list[dict[str, Any]] | None = None,
    shared_prefix: bool = True,
    traceparent: str | None = None,
    receipts_path: str | None = None,
    evidence_receipts_dir: str | None = None,
) -> str:
    """Mint a self-describing receipt/v1 record and append metadata-only (no prompt/secrets) JSONL."""
    ts_utc = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    prompt_sha = hashlib.sha256(prompt_text.encode("utf-8", errors="replace")).hexdigest()[:16]
    seed = json.dumps(
        {
            "ts_ns": time.time_ns(),
            "targets": targets,
            "succeeded": succeeded,
            "total": total,
            "min_quorum": min_quorum,
            "quorum_met": quorum_met,
            "transport": _TRANSPORT_MODE,
            "prompt_sha": prompt_sha,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    receipt_id = "q_" + hashlib.sha256(seed).hexdigest()[:12]
    m_list = list(models_meta) if models_meta else [{"target": t, "ok": True} for t in targets]
    independence = _compute_quorum_independence(m_list, shared_prefix=shared_prefix)
    rec: dict[str, Any] = {
        "schema_version": 1,
        "receipt_id": receipt_id,
        "kind": "quorum",
        "recorded_utc": ts_utc,
        "producer": {
            "id": "bifrost-agent-kit",
            "version": SERVER_VERSION,
            "transport": _TRANSPORT_MODE,
        },
        "quorum": {
            "status": status,
            "quorum_met": quorum_met,
            "succeeded": succeeded,
            "total": total,
            "min_quorum": min_quorum,
            "targets": targets,
        },
        "models": m_list,
        "independence": independence,
        "prompt_sha256": prompt_sha,
        # Backwards-compatible legacy top-level mirrors (v1.10/v1.11 readers)
        "server_version": SERVER_VERSION,
        "transport": _TRANSPORT_MODE,
        "status": status,
        "quorum_met": quorum_met,
        "succeeded": succeeded,
        "total": total,
        "min_quorum": min_quorum,
        "targets": targets,
        "prompt_sha256_prefix": prompt_sha,
    }
    if traceparent and str(traceparent).strip():
        rec["trace"] = {"traceparent": str(traceparent).strip()}

    write_paths: list[str] = []
    adapter, _gw_base, _gw_key = _resolve_gateway()
    ws = _load_workstation_config()
    explicit_legacy_env = os.environ.get("BIFROST_QUORUM_RECEIPTS_PATH", "").strip()
    if receipts_path:
        write_paths.append(os.path.expanduser(receipts_path))
    elif explicit_legacy_env:
        write_paths.append(os.path.expanduser(explicit_legacy_env))
    elif adapter == "bifrost":
        write_paths.append(os.path.expanduser(BIFROST_QUORUM_RECEIPTS_PATH))

    ev_dir = evidence_receipts_dir or os.environ.get("BIFROST_EVIDENCE_RECEIPTS_DIR", "").strip()
    if ev_dir:
        write_paths.append(os.path.join(os.path.expanduser(ev_dir), "bifrost-quorum.jsonl"))
    elif os.path.isdir(os.path.join(os.getcwd(), ".agent", "receipts")):
        write_paths.append(os.path.join(os.getcwd(), ".agent", "receipts", "bifrost-quorum.jsonl"))

    # Neutral XDG state receipts directory (`AGENT_RECEIPTS_DIR` -> workstation `receipts_dir`
    # -> `AGENT_STATE_HOME/receipts` -> `${XDG_STATE_HOME:-~/.local/state}/agent/receipts`).
    # Always persisted & directory-created unless an explicit isolated `receipts_path` arg was passed.
    st_rdir = os.environ.get("AGENT_RECEIPTS_DIR", "").strip() or str(ws.get("receipts_dir") or "").strip()
    if st_rdir:
        write_paths.append(os.path.join(os.path.expanduser(st_rdir), "model-council.jsonl"))
    elif not receipts_path:
        st_home = os.environ.get("AGENT_STATE_HOME", "").strip()
        if st_home:
            cand_st = os.path.join(os.path.expanduser(st_home), "receipts")
        else:
            xdg_st = os.environ.get("XDG_STATE_HOME", "").strip()
            st_base = os.path.expanduser(xdg_st) if xdg_st else os.path.expanduser("~/.local/state")
            cand_st = os.path.join(st_base, "agent", "receipts")
        write_paths.append(os.path.join(cand_st, "model-council.jsonl"))

    line = json.dumps(rec, separators=(",", ":"), ensure_ascii=False) + "\n"
    seen_p: set[str] = set()
    for target_path in write_paths:
        rp = os.path.abspath(target_path)
        if rp in seen_p:
            continue
        seen_p.add(rp)
        try:
            parent = os.path.dirname(rp)
            if parent:
                os.makedirs(parent, mode=0o700, exist_ok=True)
            with _RECEIPTS_LOCK:
                fd = os.open(rp, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                try:
                    os.write(fd, line.encode("utf-8"))
                finally:
                    os.close(fd)
        except OSError as exc:
            _log(f"Warning: could not persist quorum receipt {receipt_id} to {rp}: {exc}")
    return receipt_id


def _log(msg: str) -> None:
    with _LOG_LOCK:
        print(f"[{SERVER_NAME}] {msg}", file=sys.stderr, flush=True)


def _send(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    with _SEND_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _http_json(
    method: str,
    url: str,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: int = 180,
    timing: dict[str, int] | None = None,
    idle_timeout_s: float = DEFAULT_STREAM_IDLE_TIMEOUT_S,
) -> dict[str, Any]:
    streaming = bool(body and body.get("stream") is True)
    req_headers = {"Accept": "text/event-stream, application/json" if streaming else "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    t_start = time.monotonic()
    deadline = t_start + timeout_s
    try:
        with _get_http_opener().open(req, timeout=timeout_s) as resp:
            if not streaming:
                t_hdr = time.monotonic()
                raw = resp.read()
                if timing is not None:
                    now_end = time.monotonic()
                    timing["ttfb_ms"] = max(0, int((t_hdr - t_start) * 1000))
                    timing["stream_ms"] = max(0, int((now_end - t_hdr) * 1000))
                return json.loads(raw.decode("utf-8", errors="replace"))
            return _read_streaming_response(
                resp, url, deadline, t_start=t_start, timing=timing, idle_timeout_s=idle_timeout_s
            )
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:2000]
        except Exception:
            pass
        parsed_err: dict[str, Any] | None = None
        err_code: str | None = None
        if err_body.lstrip().startswith("{"):
            try:
                raw_parsed = json.loads(err_body)
                if isinstance(raw_parsed, dict):
                    parsed_err = raw_parsed
                    _, err_code = _extract_error_fields(raw_parsed)
            except Exception:
                pass
        raise BifrostUpstreamError(
            f"HTTP {exc.code} from {url}: {err_body or exc.reason}",
            status_code=int(exc.code),
            error_code=err_code,
            payload=parsed_err,
        ) from None
    except (urllib.error.URLError, http.client.HTTPException, ConnectionError, ssl.SSLError) as exc:
        reason = getattr(exc, "reason", exc)
        raise BifrostUpstreamError(
            f"Connection error calling {url}: {reason}",
            status_code=None,
            error_code="connection_error",
            transient=True,
        ) from None


def _set_response_socket_timeout(resp: Any, timeout_s: float) -> None:
    fp = getattr(resp, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None) or getattr(fp, "_sock", None)
    if sock is not None and hasattr(sock, "settimeout"):
        sock.settimeout(max(0.01, timeout_s))


def _stream_protocol(url: str) -> str:
    if "/anthropic/" in url:
        return "anthropic"
    if "/chat/completions" in url:
        return "chat"
    return "responses"


def _stream_timeout_result(
    protocol: str,
    state: dict[str, Any],
    *,
    accepted_stream: bool = False,
) -> dict[str, Any]:
    def _raise_timeout() -> None:
        if accepted_stream:
            raise StreamDeadlineError(
                "Timed out at deadline after upstream accepted stream (prefill/thinking in progress); "
                "skipping blind fallback to avoid duplicate prefill/cache-write billing."
            )
        raise TimeoutError("Timed out while waiting for streamed response")

    if protocol == "anthropic":
        visible = _extract_text_blocks(state.get("content"))
        if not visible:
            _raise_timeout()
        out = dict(state)
        out["stop_reason"] = "max_tokens"
        return out
    if protocol == "chat":
        choices = state.get("choices")
        first = _as_dict(choices[0]) if isinstance(choices, list) and choices else {}
        visible = _extract_text_blocks(_as_dict(first.get("message")).get("content"))
        if not visible:
            _raise_timeout()
        out = {"choices": [{"message": {"content": visible}, "finish_reason": "length"}]}
        if state.get("usage"):
            out["usage"] = state["usage"]
        return out
    visible = str(state.get("output_text") or "")
    if not visible:
        _raise_timeout()
    out = dict(state)
    out["status"] = "incomplete"
    out["incomplete_details"] = {"reason": "timeout"}
    out["output_text"] = visible
    return out


def _effective_sse_event(event: str, data: dict[str, Any]) -> str:
    if event and event != "message":
        return event
    dtype = data.get("type")
    if isinstance(dtype, str) and dtype:
        return dtype
    if isinstance(data.get("error"), dict):
        return "error"
    return event or "message"


def _assemble_sse(protocol: str, events: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    if protocol == "anthropic":
        content: list[dict[str, Any]] = []
        usage: dict[str, Any] = {}
        stop_reason = None
        for raw_event, data in events:
            event = _effective_sse_event(raw_event, data)
            if event == "error":
                _raise_sse_error(data)
            if event == "message_start":
                usage.update(_as_dict(_as_dict(data.get("message")).get("usage")))
            elif event == "content_block_start":
                block = _as_dict(data.get("content_block"))
                kind = block.get("type")
                if kind in ("text", "thinking"):
                    key = "text" if kind == "text" else "thinking"
                    content.append({"type": kind, key: block.get(key, "")})
            elif event == "content_block_delta":
                delta = _as_dict(data.get("delta"))
                kind = delta.get("type")
                key = "text" if kind == "text_delta" else "thinking" if kind == "thinking_delta" else None
                if key:
                    block_type = "text" if key == "text" else "thinking"
                    if not content or content[-1].get("type") != block_type:
                        content.append({"type": block_type, key: ""})
                    content[-1][key] = content[-1].get(key, "") + str(delta.get(key, ""))
            elif event == "message_delta":
                stop_reason = _as_dict(data.get("delta")).get("stop_reason") or stop_reason
                usage.update(_as_dict(data.get("usage")))
        return {"content": content, "stop_reason": stop_reason, "usage": usage}

    if protocol == "chat":
        parts: list[str] = []
        finish_reason = None
        usage: dict[str, Any] = {}
        for raw_event, data in events:
            event = _effective_sse_event(raw_event, data)
            if event == "error":
                _raise_sse_error(data)
            choices = data.get("choices")
            choice = _as_dict(choices[0]) if isinstance(choices, list) and choices else {}
            delta = _as_dict(choice.get("delta"))
            if isinstance(delta.get("content"), str):
                parts.append(delta["content"])
            finish_reason = choice.get("finish_reason") or finish_reason
            if isinstance(data.get("usage"), dict):
                usage.update(data["usage"])
        result: dict[str, Any] = {"choices": [{"message": {"content": "".join(parts)}, "finish_reason": finish_reason}]}
        if usage:
            result["usage"] = usage
        return result

    parts = []
    final_response: dict[str, Any] | None = None
    for raw_event, data in events:
        event = _effective_sse_event(raw_event, data)
        if event in ("error", "response.failed"):
            _raise_sse_error(data)
        if event == "response.output_text.delta" and isinstance(data.get("delta"), str):
            parts.append(data["delta"])
        if event in ("response.completed", "response.incomplete") and isinstance(data.get("response"), dict):
            final_response = dict(data["response"])
    result = final_response or {}
    if parts and not result.get("output_text"):
        result["output_text"] = "".join(parts)
    return result


def _flush_sse_event(event_name: str, data_lines: list[str], events: list[tuple[str, dict[str, Any]]]) -> None:
    if not data_lines:
        return
    try:
        parsed = json.loads("\n".join(data_lines))
    except json.JSONDecodeError:
        return
    if isinstance(parsed, dict):
        events.append((event_name or "message", parsed))


def _read_streaming_response(
    resp: Any,
    url: str,
    deadline: float,
    *,
    t_start: float | None = None,
    timing: dict[str, int] | None = None,
    idle_timeout_s: float = DEFAULT_STREAM_IDLE_TIMEOUT_S,
) -> dict[str, Any]:
    protocol = _stream_protocol(url)
    hdrs = getattr(resp, "headers", None)
    content_type = str(hdrs.get("Content-Type", "") if hdrs is not None and hasattr(hdrs, "get") else "").lower()
    events: list[tuple[str, dict[str, Any]]] = []
    data_lines: list[str] = []
    event_name = ""
    detected = False
    first_byte_at: float | None = None
    is_sse = content_type.startswith("text/event-stream")
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _flush_sse_event(event_name, data_lines, events)
            return _stream_timeout_result(
                protocol,
                _assemble_sse(protocol, events),
                accepted_stream=bool(detected and events),
            )
        sock_timeout = min(idle_timeout_s, remaining) if idle_timeout_s > 0 else remaining
        _set_response_socket_timeout(resp, sock_timeout)
        try:
            line = resp.readline()
        except (socket.timeout, TimeoutError):
            _flush_sse_event(event_name, data_lines, events)
            at_deadline = (deadline - time.monotonic()) <= 0.05
            return _stream_timeout_result(
                protocol,
                _assemble_sse(protocol, events),
                accepted_stream=bool(detected and events and at_deadline),
            )
        if not line:
            _flush_sse_event(event_name, data_lines, events)
            break
        if isinstance(line, bytes):
            line = line.decode("utf-8", errors="replace")
        line = line.rstrip("\r\n")
        if not detected:
            stripped = line.lstrip()
            if not stripped or stripped.startswith(":"):
                continue
            detected = True
            first_byte_at = time.monotonic()
            is_sse = is_sse or stripped.startswith("event:") or stripped.startswith("data:")
            if not is_sse:
                rest = resp.read()
                if isinstance(rest, bytes):
                    rest = rest.decode("utf-8", errors="replace")
                if timing is not None and t_start is not None:
                    now_end = time.monotonic()
                    timing["ttfb_ms"] = int((first_byte_at - t_start) * 1000)
                    timing["stream_ms"] = max(0, int((now_end - first_byte_at) * 1000))
                return json.loads(line + rest)
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            value = line[5:].lstrip()
            if value == "[DONE]":
                _flush_sse_event(event_name, data_lines, events)
                event_name, data_lines = "", []
            else:
                data_lines.append(value)
        elif not line and data_lines:
            _flush_sse_event(event_name, data_lines, events)
            event_name, data_lines = "", []
    if timing is not None and t_start is not None:
        now_end = time.monotonic()
        fb = first_byte_at if first_byte_at is not None else now_end
        timing["ttfb_ms"] = max(0, int((fb - t_start) * 1000))
        timing["stream_ms"] = max(0, int((now_end - fb) * 1000))
    return _assemble_sse(protocol, events) if (is_sse or events) else {}


def _streaming_enabled() -> bool:
    return os.environ.get("BIFROST_MCP_STREAM", "").strip().lower() not in {"0", "false", "no", "off"}


def _ro_sqlite_connect(path: str) -> sqlite3.Connection:
    if not os.path.isfile(path):
        raise FileNotFoundError(f"SQLite DB not found: {path}")
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)


def _format_ctx(ctx: Any) -> str:
    try:
        n = int(ctx)
    except (TypeError, ValueError):
        return "-"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2g}M"
    if n >= 1_000:
        return f"{n // 1_000}K"
    return str(n)


def _extract_efforts(entry: dict[str, Any]) -> str:
    levels = entry.get("supported_reasoning_levels")
    if not isinstance(levels, list) or not levels:
        return "-"
    names = [str(x["effort"]) for x in levels if isinstance(x, dict) and x.get("effort")]
    return ",".join(names) if names else "-"


def tool_list_models(args: dict[str, Any]) -> str:
    provider_filter = (args.get("provider") or "").strip().lower()
    query_filter = (args.get("query") or "").strip().lower()
    url, auth_hdrs, adapter = _gateway_endpoint("models")
    live = bool(args.get("live", False)) or adapter != "bifrost" or not os.path.isfile(BIFROST_CATALOG_PATH)

    entries: list[dict[str, str]] = []
    if live:
        data = _http_json("GET", url, headers=auth_hdrs or None, timeout_s=20)
        source = f"live:{adapter} ({url})"
        for m in data.get("data") or data.get("models") or []:
            slug = str(m.get("id") or m.get("slug") or "").strip()
            if slug:
                entries.append({
                    "slug": slug,
                    "display_name": str(m.get("name") or m.get("display_name") or ""),
                    "ctx": _format_ctx(m.get("context_length") or m.get("context_window")),
                    "efforts": "-",
                })
    else:
        data = json.load(open(BIFROST_CATALOG_PATH, encoding="utf-8"))
        source = f"catalog ({BIFROST_CATALOG_PATH})"
        for m in data.get("models") or []:
            slug = str(m.get("slug") or m.get("id") or "").strip()
            if slug:
                entries.append({
                    "slug": slug,
                    "display_name": str(m.get("display_name") or ""),
                    "ctx": _format_ctx(m.get("context_window") or m.get("max_context_window")),
                    "efforts": _extract_efforts(m),
                })

    filtered = []
    for e in entries:
        sl = e["slug"].lower()
        nl = e["display_name"].lower()
        if provider_filter and not (sl.startswith(provider_filter.rstrip("/") + "/") or sl == provider_filter):
            continue
        if query_filter and query_filter not in sl and query_filter not in nl:
            continue
        filtered.append(e)

    filtered.sort(key=lambda x: x["slug"])
    if not filtered:
        return f"No models matched (source={source}, provider={provider_filter!r}, query={query_filter!r})."

    lines = [f"Models from {source} ({len(filtered)} matched):"]
    for e in filtered:
        meta = [f"ctx={e['ctx']}"]
        if e["efforts"] != "-":
            meta.append(f"reasoning={e['efforts']}")
        label = f" — {e['display_name']}" if e["display_name"] else ""
        lines.append(f"- `{e['slug']}`{label} ({', '.join(meta)})")
    return "\n".join(lines)


def _normalize_messages(prompt: str | None, messages: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if messages:
        for m in messages:
            if isinstance(m, dict) and m.get("role"):
                out.append({"role": str(m["role"]).strip(), "content": str(m.get("content") or "")})
    elif prompt:
        out.append({"role": "user", "content": str(prompt)})
    return out


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _extract_text_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for blk in content:
            if isinstance(blk, str):
                parts.append(blk)
            elif isinstance(blk, dict) and blk.get("type") in (None, "text", "output_text") and isinstance(blk.get("text"), str):
                parts.append(blk["text"])
        return "".join(parts)
    return ""


def _provider_protocol(model: str) -> str:
    adapter, _base, _key = _resolve_gateway()
    if adapter == "openai-compatible":
        return "chat"
    if adapter == "anthropic-compatible":
        return "anthropic"
    prov = model.split("/", 1)[0].lower() if "/" in model else ""
    if prov in ANTHROPIC_PROVIDERS or prov == "anthropic" or prov.endswith("-anthropic") or prov.startswith("anthropic-"):
        return "anthropic"
    if prov in CHAT_PROVIDERS or prov.endswith("-chat"):
        return "chat"
    return "responses"


def _load_roles(path: str | None = None, *, strict: bool = False) -> dict[str, dict[str, Any]]:
    rp = _resolve_roles_path(path)
    if not os.path.isfile(rp):
        return {}
    try:
        with open(rp, encoding="utf-8") as fh:
            raw = json.load(fh)
    except Exception as exc:
        if strict:
            raise ValueError(f"Failed to parse roles file {rp}: {exc}") from None
        return {}
    roles = raw.get("roles") if isinstance(raw, dict) else None
    if not isinstance(roles, dict):
        if strict:
            raise ValueError(f"Invalid roles file {rp}: missing 'roles' object.")
        return {}
    return roles


def _resolve_target(
    model: str | None,
    role: str | None,
    reasoning_effort: str | None = None,
    roles_path: str | None = None,
) -> tuple[str, str | None, str | None]:
    m = str(model or "").strip()
    r = str(role or "").strip()
    if m and r:
        raise ValueError("Specify either 'model' or 'role', not both.")
    if m:
        return m, reasoning_effort, None
    if not r:
        raise ValueError("Provide either 'model' or 'role'.")
    roles = _load_roles(roles_path, strict=True)
    spec = roles.get(r)
    if not isinstance(spec, dict) or not spec.get("model"):
        known = ", ".join(sorted(roles.keys())) or "(none configured)"
        raise ValueError(f"Unknown role {r!r} in {roles_path or BIFROST_ROLES_PATH}. Available: {known}")
    resolved_model = str(spec["model"]).strip()
    resolved_eff = reasoning_effort or (str(spec.get("reasoning_effort") or "").strip() or None)
    return resolved_model, resolved_eff, r


def _detect_image_mime(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def _load_images(image_paths: list[str] | None) -> list[tuple[str, str]]:
    """Validate and base64-encode local PNG/JPEG/WEBP/GIF files -> [(media_type, b64)]."""
    if not image_paths:
        return []
    if not isinstance(image_paths, list):
        raise ValueError("'images' must be a list of local image file paths.")
    if len(image_paths) > MAX_IMAGES_PER_CALL:
        raise ValueError(f"Too many images ({len(image_paths)}); maximum is {MAX_IMAGES_PER_CALL}.")
    loaded: list[tuple[str, str]] = []
    total_bytes = 0
    for raw_path in image_paths:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("Each entry in 'images' must be a non-empty file path string.")
        path = os.path.abspath(os.path.expanduser(raw_path.strip()))
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Image file not found: {path}")
        size = os.path.getsize(path)
        if size <= 0:
            raise ValueError(f"Image file is empty: {path}")
        if size > MAX_IMAGE_BYTES:
            raise ValueError(f"Image exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MiB limit: {path} ({size} bytes)")
        total_bytes += size
        if total_bytes > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError(f"Total image payload exceeds {MAX_TOTAL_IMAGE_BYTES // (1024 * 1024)} MiB limit.")
        with open(path, "rb") as fh:
            data = fh.read()
        mime = _detect_image_mime(data)
        if not mime:
            raise ValueError(f"Unsupported or corrupt image format (expected PNG/JPEG/WEBP/GIF): {path}")
        loaded.append((mime, base64.b64encode(data).decode("ascii")))
    return loaded


_ANTHROPIC_EFFORT_MAP = {
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "high",
    "max": "max",
}


def _anthropic_effort(model: str, reasoning_effort: str | None) -> str | None:
    low = model.lower()
    if "claude-3-" in low or "claude-3." in low or "haiku" in low:
        return None
    return _ANTHROPIC_EFFORT_MAP.get((reasoning_effort or "").strip().lower())


def _default_anthropic_max_tokens(model: str, reasoning_effort: str | None = None) -> int:
    low = model.lower()
    if "claude-3-" in low or "claude-3." in low or "haiku" in low:
        return 8192
    if (reasoning_effort or "").strip().lower() in ("high", "xhigh", "max"):
        return DEFAULT_ANTHROPIC_HIGH_MAX_TOKENS
    return DEFAULT_ANTHROPIC_MAX_TOKENS


def _validate_thread_id(raw: Any) -> str | None:
    if raw is None:
        return None
    tid = str(raw).strip()
    if not tid:
        return None
    if not _THREAD_ID_RE.match(tid):
        raise ValueError(f"Invalid thread_id {raw!r}: use 1-64 chars of [A-Za-z0-9_.:-].")
    return tid


def _thread_prepare(
    thread_id: str,
    model: str,
    system: str | None,
    cache_prefix: str | None,
    reset: bool = False,
) -> tuple[str | None, str | None, list[dict[str, str]]]:
    """Return `(effective_system, effective_cache_prefix, prior_history_copy)` for `(thread_id, model)`."""
    key = (thread_id, model)
    with _THREADS_LOCK:
        if reset:
            _THREADS.pop(key, None)
        state = _THREADS.get(key)
        if state is None:
            return system, cache_prefix, []
        _THREADS.move_to_end(key)
        pinned_prefix = state.get("cache_prefix")
        if cache_prefix is not None and pinned_prefix is not None and cache_prefix != pinned_prefix:
            raise ValueError(
                f"cache_prefix changed on active thread_id={thread_id!r}; pass reset_thread=true to avoid busting prompt cache."
            )
        eff_sys = system if system is not None else state.get("system")
        eff_prefix = cache_prefix if cache_prefix is not None else pinned_prefix
        return eff_sys, eff_prefix, [dict(m) for m in state.get("history", [])]


def _thread_commit(
    thread_id: str,
    model: str,
    system: str | None,
    cache_prefix: str | None,
    new_turns: list[dict[str, str]],
    assistant_text: str,
) -> int:
    """Persist new user turns + assistant reply under `(thread_id, model)` with bounded LRU eviction."""
    key = (thread_id, model)
    with _THREADS_LOCK:
        state = _THREADS.get(key)
        if state is None:
            state = {"system": system, "cache_prefix": cache_prefix, "history": []}
            _THREADS[key] = state
        else:
            _THREADS.move_to_end(key)
            if state.get("system") is None and system is not None:
                state["system"] = system
            if state.get("cache_prefix") is None and cache_prefix is not None:
                state["cache_prefix"] = cache_prefix
        hist: list[dict[str, str]] = state["history"]
        for m in new_turns:
            if m.get("role") != "system":
                hist.append({"role": m["role"], "content": m["content"]})
        hist.append({"role": "assistant", "content": assistant_text})
        max_msgs = MAX_THREAD_TURNS * 2
        if len(hist) > max_msgs:
            del hist[: len(hist) - max_msgs]
        while len(_THREADS) > MAX_THREADS:
            _THREADS.popitem(last=False)
        return len(hist) // 2


def _has_thread_history(thread_id: str | None, model: str) -> bool:
    if not thread_id:
        return False
    with _THREADS_LOCK:
        state = _THREADS.get((thread_id, model))
        return bool(state and state.get("history"))


def _sanitize_truncated_for_thread(visible_text: str) -> str:
    """Format clean raw visible text from a truncated turn for thread continuity (no regex)."""
    cleaned = (visible_text or "").strip()
    if not cleaned:
        return "[TRUNCATED: output budget exhausted before visible output]"
    if len(cleaned) > 16000:
        cleaned = cleaned[:16000].rstrip() + "..."
    return f"{cleaned}\n\n[TRUNCATED: output budget exhausted]"


def _anthropic_cache_control(cache_ttl: str | None) -> dict[str, str]:
    if (cache_ttl or "").strip().lower() == "1h":
        return {"type": "ephemeral", "ttl": "1h"}
    return {"type": "ephemeral"}


_PREFIX_LOCK = threading.Lock()
_PREFIX_LRU: dict[str, list[str]] = {}
_FILE_BOUNDARY_CACHE: OrderedDict[str, int] = OrderedDict()
_FILE_BOUNDARY_CACHE_MAX = 32


def _lcp_len(a: str, b: str) -> int:
    if not a or not b:
        return 0
    return len(os.path.commonprefix((a, b)))


def _split_anthropic_cache_prefix(
    model: str,
    cache_prefix: str,
    cc: dict[str, str],
) -> tuple[list[dict[str, Any]], str | None]:
    """Lossless LCP-aware Anthropic cache_prefix splitter (inspired by kvdiff/permafrost).

    Guarantees `"".join(b["text"] for b in blocks) == cache_prefix` byte-for-byte.
    When a mutated tail follows a long stable prefix (>= LCP_MIN_STABLE_CHARS), places a
    `cache_control` breakpoint at the line-aligned LCP boundary so the stable prefix stays
    warm in cache across waves instead of paying +25% cache-write on every call.
    """
    if not cache_prefix:
        return [], None
    key = (model or "").strip().lower()
    best_lcp = -1
    had_prior = False
    with _PREFIX_LOCK:
        prev_list = _PREFIX_LRU.get(key) or []
        if prev_list:
            had_prior = True
            for prev in prev_list:
                n = _lcp_len(prev, cache_prefix)
                if n > best_lcp:
                    best_lcp = n
        if len(cache_prefix) <= LCP_MAX_PREFIX_CHARS:
            updated = [p for p in prev_list if p != cache_prefix]
            updated.append(cache_prefix)
            if len(updated) > LCP_LRU_PER_MODEL:
                updated = updated[-LCP_LRU_PER_MODEL:]
            _PREFIX_LRU[key] = updated

    if not had_prior:
        if len(cache_prefix) >= LCP_MIN_STABLE_CHARS:
            # Proactive Call-1 multi-file breakpoint using exact recorded boundary offset
            # from _load_cache_prefix_files (immune to literal "=== FILE: " inside file text).
            digest_k = hashlib.sha256(cache_prefix.encode("utf-8")).hexdigest()[:16]
            with _PREFIX_LOCK:
                last_file_pos = _FILE_BOUNDARY_CACHE.get(digest_k, -1)
            if last_file_pos >= LCP_MIN_STABLE_CHARS and last_file_pos < len(cache_prefix):
                stable = cache_prefix[:last_file_pos]
                tail = cache_prefix[last_file_pos:]
                blocks: list[dict[str, Any]] = [
                    {"type": "text", "text": stable, "cache_control": dict(cc)},
                ]
                tail_blk: dict[str, Any] = {"type": "text", "text": tail}
                if len(tail) >= LCP_MIN_STABLE_CHARS:
                    tail_blk["cache_control"] = dict(cc)
                blocks.append(tail_blk)
                tag = f"[cache-lcp: stable={len(stable) / 1024.0:.1f}KB delta={len(tail) / 1024.0:.1f}KB]"
                return blocks, tag
        return [{"type": "text", "text": cache_prefix, "cache_control": dict(cc)}], None

    if len(cache_prefix) < LCP_MIN_STABLE_CHARS:
        return [{"type": "text", "text": cache_prefix, "cache_control": dict(cc)}], None

    if best_lcp == len(cache_prefix):
        return [{"type": "text", "text": cache_prefix, "cache_control": dict(cc)}], None

    if best_lcp >= LCP_MIN_STABLE_CHARS:
        split_idx = best_lcp
        # Prefer a clean newline boundary (up to 2048 chars back), else whitespace (up to 128 chars)
        nl = cache_prefix.rfind("\n", max(LCP_MIN_STABLE_CHARS, split_idx - 2048), split_idx)
        if nl >= LCP_MIN_STABLE_CHARS:
            split_idx = nl + 1
        else:
            ws = cache_prefix.rfind(" ", max(LCP_MIN_STABLE_CHARS, split_idx - 128), split_idx)
            if ws >= LCP_MIN_STABLE_CHARS:
                split_idx = ws + 1
        stable = cache_prefix[:split_idx]
        tail = cache_prefix[split_idx:]
        if stable and tail:
            blocks: list[dict[str, Any]] = [
                {"type": "text", "text": stable, "cache_control": dict(cc)},
            ]
            tail_blk: dict[str, Any] = {"type": "text", "text": tail}
            if len(tail) >= LCP_MIN_STABLE_CHARS:
                tail_blk["cache_control"] = dict(cc)
            blocks.append(tail_blk)
            tag = f"[cache-lcp: stable={len(stable) / 1024.0:.1f}KB delta={len(tail) / 1024.0:.1f}KB]"
            return blocks, tag

    diag = f"[cache-drift: diverged@char={best_lcp}]" if best_lcp > 0 else None
    return [{"type": "text", "text": cache_prefix, "cache_control": dict(cc)}], diag


_SINGLEFLIGHT_LOCK = threading.Lock()
_SINGLEFLIGHT: dict[str, dict[str, Any]] = {}


def _singleflight_enabled() -> bool:
    raw = os.environ.get("BIFROST_MCP_SINGLEFLIGHT", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _singleflight_key(payload_parts: dict[str, Any]) -> str:
    raw = json.dumps(payload_parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _singleflight_call(key: str, fn: Any) -> tuple[Any, bool]:
    """Coalesce identical concurrent in-flight calls; returns `(result, was_coalesced)`."""
    if not _singleflight_enabled():
        return fn(), False
    with _SINGLEFLIGHT_LOCK:
        entry = _SINGLEFLIGHT.get(key)
        if entry is None:
            entry = {"event": threading.Event(), "result": None, "exc": None}
            _SINGLEFLIGHT[key] = entry
            is_leader = True
        else:
            is_leader = False
    if not is_leader:
        entry["event"].wait()
        if entry["exc"] is not None:
            raise entry["exc"]
        return entry["result"], True
    try:
        res = fn()
        entry["result"] = res
        return res, False
    except Exception as exc:
        entry["exc"] = exc
        raise
    finally:
        with _SINGLEFLIGHT_LOCK:
            if _SINGLEFLIGHT.get(key) is entry:
                _SINGLEFLIGHT.pop(key, None)
        entry["event"].set()


_JOBS_LOCK = threading.Lock()
_ASYNC_JOBS: dict[str, dict[str, Any]] = {}


def _resolve_detach_after_s(raw_arg: Any = None) -> float:
    if raw_arg is not None:
        if isinstance(raw_arg, bool) or not isinstance(raw_arg, (int, float)):
            raise ValueError(f"'detach_after_s' must be a number in [0, {int(MAX_DETACH_AFTER_S)}], got {raw_arg!r}.")
        val = float(raw_arg)
        if not math.isfinite(val) or val < 0.0 or val > MAX_DETACH_AFTER_S:
            raise ValueError(f"'detach_after_s' must be in [0, {int(MAX_DETACH_AFTER_S)}], got {raw_arg!r}.")
        return val
    env_raw = os.environ.get("BIFROST_MCP_DETACH_AFTER_S")
    if env_raw is None or not env_raw.strip():
        return DEFAULT_DETACH_AFTER_S
    return _parse_nonneg_float(env_raw, default=DEFAULT_DETACH_AFTER_S, hi=MAX_DETACH_AFTER_S)


def _resolve_bg_timeout_s() -> int:
    return _parse_bounded_int(
        os.environ.get("BIFROST_MCP_BG_TIMEOUT_S"),
        default=DEFAULT_BG_TIMEOUT_S,
        lo=60,
        hi=1800,
    )


def _evict_stale_jobs_locked(now_mono: float) -> None:
    expired = [
        jid for jid, rec in _ASYNC_JOBS.items()
        if rec["status"] != "running" and rec["finished_mono"] is not None and (now_mono - rec["finished_mono"]) > ASYNC_JOB_TTL_S
    ]
    for jid in expired:
        _ASYNC_JOBS.pop(jid, None)
    if len(_ASYNC_JOBS) > MAX_ASYNC_JOBS:
        done_ids = sorted(
            (jid for jid, rec in _ASYNC_JOBS.items() if rec["status"] != "running"),
            key=lambda jid: _ASYNC_JOBS[jid]["finished_mono"] or 0.0,
        )
        for jid in done_ids[: max(0, len(_ASYNC_JOBS) - MAX_ASYNC_JOBS)]:
            _ASYNC_JOBS.pop(jid, None)


def _format_running_job_notice(job: dict[str, Any]) -> str:
    elapsed = int(round(max(0.0, time.monotonic() - job["created_mono"])))
    prog = job.get("progress") or {}
    prog_part = ""
    if "total" in prog:
        prog_part = f" completed={prog.get('completed', 0)}/{prog['total']}"
    return (
        f"[async-job: status=running job_id={job['job_id']} kind={job['kind']} "
        f"label={job['label']} elapsed={elapsed}s{prog_part}]\n\n"
        f"Upstream stream continues uninterrupted in background. "
        f"Call `poll_job(job_id=\"{job['job_id']}\", wait_s=220)` to collect the complete response."
    )


def _run_with_detach(
    *,
    kind: str,
    label: str,
    fn: Any,
    detach_after_s: float,
    progress: dict[str, Any] | None = None,
) -> str:
    if detach_after_s <= 0.0:
        return str(fn())
    now_mono = time.monotonic()
    with _JOBS_LOCK:
        _evict_stale_jobs_locked(now_mono)
        running_cnt = sum(1 for rec in _ASYNC_JOBS.values() if rec["status"] == "running")
        if running_cnt >= MAX_RUNNING_JOBS:
            # Saturated — log warning and run synchronously instead of rejecting work
            _log(f"Async job registry saturated ({running_cnt}/{MAX_RUNNING_JOBS} running); executing {kind}:{label} synchronously.")
            return str(fn())
        job_id = f"j_{uuid.uuid4().hex[:12]}"
        job: dict[str, Any] = {
            "job_id": job_id,
            "kind": kind,
            "label": label,
            "status": "running",
            "created_mono": now_mono,
            "created_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            "finished_mono": None,
            "result": None,
            "error": None,
            "exc": None,
            "done_event": threading.Event(),
            "progress": progress or {},
        }
        _ASYNC_JOBS[job_id] = job

    def _bg_worker() -> None:
        try:
            res = str(fn())
            with _JOBS_LOCK:
                job["result"] = res
                job["status"] = "completed"
                job["finished_mono"] = time.monotonic()
        except Exception as exc:
            with _JOBS_LOCK:
                job["error"] = str(exc)
                job["exc"] = exc
                job["status"] = "failed"
                job["finished_mono"] = time.monotonic()
        finally:
            job["done_event"].set()

    th = threading.Thread(target=_bg_worker, name=f"mcp-job-{job_id}", daemon=True)
    th.start()

    if job["done_event"].wait(timeout=detach_after_s):
        with _JOBS_LOCK:
            _ASYNC_JOBS.pop(job_id, None)
            exc = job["exc"]
            res = job["result"]
        if exc is not None:
            raise exc
        return str(res or "")

    _emit_mcp_event("job_detached", kind=kind, label=label, job_id=job_id, detach_after_s=detach_after_s)
    return _format_running_job_notice(job)


def tool_poll_job(args: dict[str, Any]) -> str:
    raw_id = str(args.get("job_id") or "").strip()
    now_mono = time.monotonic()
    with _JOBS_LOCK:
        _evict_stale_jobs_locked(now_mono)
        if not raw_id or raw_id.lower() == "list":
            if not _ASYNC_JOBS:
                return "(no async jobs)"
            lines = []
            for jid, rec in sorted(_ASYNC_JOBS.items(), key=lambda kv: kv[1]["created_mono"], reverse=True):
                el = int(round((rec["finished_mono"] or now_mono) - rec["created_mono"]))
                lines.append(f"- {jid}  status={rec['status']}  kind={rec['kind']}  label={rec['label']}  elapsed={el}s")
            return "\n".join(lines)
        job = _ASYNC_JOBS.get(raw_id)
    if job is None:
        raise KeyError(f"Unknown or expired async job_id: {raw_id!r}")

    raw_wait = args.get("wait_s", 220)
    if isinstance(raw_wait, bool) or not isinstance(raw_wait, (int, float)):
        raise ValueError(f"'wait_s' must be a number in [0, 240], got {raw_wait!r}.")
    wait_s = float(raw_wait)
    if not math.isfinite(wait_s) or wait_s < 0.0 or wait_s > 240.0:
        raise ValueError(f"'wait_s' must be in [0, 240], got {raw_wait!r}.")

    if job["status"] == "running" and wait_s > 0.0:
        job["done_event"].wait(timeout=wait_s)

    with _JOBS_LOCK:
        st = job["status"]
        res = job["result"]
        err = job["error"]
    if st == "completed":
        return str(res or "")
    if st == "failed":
        raise RuntimeError(f"Async job {raw_id} failed: {err}")
    return _format_running_job_notice(job)


def _load_cache_prefix_files(raw_paths: Any) -> str | None:
    """Load local text files deterministically into a byte-identical static cache_prefix block."""
    if raw_paths is None:
        return None
    if not isinstance(raw_paths, list):
        raise ValueError("'cache_prefix_files' must be a list of local file paths.")
    if not raw_paths:
        return None
    if len(raw_paths) > MAX_CACHE_PREFIX_FILES:
        raise ValueError(f"Too many cache_prefix_files ({len(raw_paths)} > {MAX_CACHE_PREFIX_FILES}).")
    seen_real: set[str] = set()
    loaded: list[tuple[int, str, str]] = []
    total_bytes = 0
    for idx, raw in enumerate(raw_paths):
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"cache_prefix_files[{idx}] must be a non-empty file path string.")
        norm_disp = os.path.normpath(os.path.expanduser(raw.strip()))
        real_p = os.path.realpath(norm_disp)
        if real_p in seen_real:
            continue
        if not os.path.isfile(real_p):
            raise FileNotFoundError(f"cache_prefix_files[{idx}] not found or not a regular file: {raw}")
        st = os.stat(real_p)
        size = int(st.st_size)
        if size > MAX_CACHE_PREFIX_FILE_BYTES:
            raise ValueError(
                f"cache_prefix_files[{idx}] exceeds {MAX_CACHE_PREFIX_FILE_BYTES} bytes: {raw} ({size} bytes)."
            )
        if total_bytes + size > MAX_CACHE_PREFIX_TOTAL_BYTES:
            raise ValueError(
                f"Total cache_prefix_files size exceeds {MAX_CACHE_PREFIX_TOTAL_BYTES} bytes."
            )
        with open(real_p, "rb") as fh:
            data = fh.read()
        if b"\x00" in data:
            raise ValueError(f"cache_prefix_files[{idx}] appears to be binary (contains NUL byte): {raw}")
        text = data.decode("utf-8", errors="replace")
        total_bytes += len(data)
        seen_real.add(real_p)
        # Stability-first order: oldest-modified (nanosecond mtime) first, deterministic path tie-break
        loaded.append((int(st.st_mtime_ns), norm_disp, f"=== FILE: {norm_disp} ===\n{text}"))
    loaded.sort(key=lambda item: (item[0], item[1]))
    chunks = [item[2] for item in loaded]
    if not chunks:
        return None
    merged = "\n\n".join(chunks)
    if len(chunks) >= 2:
        # Exact offset right before the newest/last file section
        boundary = len("\n\n".join(chunks[:-1]))
        digest_k = hashlib.sha256(merged.encode("utf-8")).hexdigest()[:16]
        with _PREFIX_LOCK:
            _FILE_BOUNDARY_CACHE[digest_k] = boundary
            _FILE_BOUNDARY_CACHE.move_to_end(digest_k)
            while len(_FILE_BOUNDARY_CACHE) > _FILE_BOUNDARY_CACHE_MAX:
                _FILE_BOUNDARY_CACHE.popitem(last=False)
    return merged


def _merge_cache_prefix(raw_prefix: Any, raw_files: Any) -> str | None:
    files_block = _load_cache_prefix_files(raw_files)
    text_prefix = str(raw_prefix) if raw_prefix is not None and str(raw_prefix).strip() else None
    parts = [p for p in (files_block, text_prefix) if p]
    merged = "\n\n".join(parts) if parts else None
    if merged and files_block and text_prefix:
        # Preserve exact boundary right after the loaded files block (before inline text_prefix)
        boundary = len(files_block)
        digest_k = hashlib.sha256(merged.encode("utf-8")).hexdigest()[:16]
        with _PREFIX_LOCK:
            _FILE_BOUNDARY_CACHE[digest_k] = boundary
            _FILE_BOUNDARY_CACHE.move_to_end(digest_k)
            while len(_FILE_BOUNDARY_CACHE) > _FILE_BOUNDARY_CACHE_MAX:
                _FILE_BOUNDARY_CACHE.popitem(last=False)
    return merged


def _check_on_disk_version_drift() -> str | None:
    """Return a stale-server warning tag if the on-disk MCP script version differs from running SERVER_VERSION."""
    override = os.environ.get("BIFROST_MCP_ON_DISK_PATH", "").strip()
    target = os.path.expanduser(override) if override else _SCRIPT_PATH
    now = time.monotonic()
    if not override and _ON_DISK_VER_CACHE[1] is not None and (now - _ON_DISK_VER_CACHE[0]) < _ON_DISK_VER_TTL_S:
        disk_ver = _ON_DISK_VER_CACHE[1]
    else:
        disk_ver = ""
        try:
            if os.path.isfile(target):
                with open(target, "r", encoding="utf-8", errors="replace") as fh:
                    head = fh.read(16384)
                m = _SERVER_VER_RE.search(head)
                if m:
                    disk_ver = m.group(1).strip()
        except OSError:
            disk_ver = ""
        if not override:
            _ON_DISK_VER_CACHE[0] = now
            _ON_DISK_VER_CACHE[1] = disk_ver
    if disk_ver and disk_ver != SERVER_VERSION:
        return f"[stale-mcp-server: running={SERVER_VERSION} on_disk={disk_ver} — reload MCP]"
    return None


def _format_timing(total_ms: int, *, queue_ms: int = 0, timing: dict[str, int] | None = None) -> str:
    """Format total call duration with optional queue/TTFB/stream breakdown."""
    parts: list[str] = []
    if queue_ms >= 50:
        parts.append(f"q={queue_ms}ms")
    if timing and "ttfb_ms" in timing:
        parts.append(f"ttfb={timing['ttfb_ms']}ms")
        if timing.get("stream_ms", 0) > 0:
            parts.append(f"stream={timing['stream_ms']}ms")
    if parts:
        return f"{total_ms}ms ({' '.join(parts)})"
    return f"{total_ms}ms"


def _call_anthropic(
    model: str,
    msgs: list[dict[str, str]],
    system: str | None,
    max_tokens: int | None,
    temperature: float | None,
    timeout_s: int,
    role_tag: str | None = None,
    reasoning_effort: str | None = None,
    images: list[tuple[str, str]] | None = None,
    cache_prefix: str | None = None,
    enable_turn_cache: bool = False,
    cache_ttl: str | None = None,
    queue_ms: int = 0,
    idle_timeout_s: float = DEFAULT_STREAM_IDLE_TIMEOUT_S,
) -> tuple[str, str]:
    sys_parts = [system] if system else []
    anth_msgs: list[dict[str, Any]] = []
    for m in msgs:
        if m["role"] == "system":
            sys_parts.append(m["content"])
        else:
            anth_msgs.append({"role": m["role"], "content": m["content"]})
    if not anth_msgs:
        raise ValueError("Anthropic Messages requires at least one non-system message.")
    if images:
        target_idx = next((i for i in range(len(anth_msgs) - 1, -1, -1) if anth_msgs[i]["role"] == "user"), None)
        if target_idx is None:
            raise ValueError("Attaching images requires at least one user message.")
        blocks: list[dict[str, Any]] = [
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}
            for mime, b64 in images
        ]
        blocks.append({"type": "text", "text": str(anth_msgs[target_idx]["content"])})
        anth_msgs[target_idx] = {"role": "user", "content": blocks}

    cc = _anthropic_cache_control(cache_ttl)
    if enable_turn_cache and len(anth_msgs) >= 3:
        prev = anth_msgs[-2]
        if isinstance(prev.get("content"), str):
            anth_msgs[-2] = {
                "role": prev["role"],
                "content": [{"type": "text", "text": prev["content"], "cache_control": dict(cc)}],
            }

    if max_tokens is not None:
        eff_max_tokens = int(max_tokens)
        if eff_max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer.")
    else:
        eff_max_tokens = _default_anthropic_max_tokens(model, reasoning_effort)
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": eff_max_tokens,
        "messages": anth_msgs,
    }
    sys_joined = "\n\n".join(sys_parts) if sys_parts else ""
    stateless_auto = os.environ.get("BIFROST_STATELESS_AUTO_CACHE", "").strip().lower() in ("1", "true", "yes")
    auto_cache_sys = bool(
        (enable_turn_cache or stateless_auto)
        and not cache_prefix
        and len(sys_joined) >= ANTHROPIC_AUTO_CACHE_SYSTEM_CHARS
    )
    lcp_diag: str | None = None
    if cache_prefix or ((enable_turn_cache or auto_cache_sys) and sys_parts):
        sys_blocks: list[dict[str, Any]] = []
        if cache_prefix:
            # Static-first + LCP split: pin stable prefix before any mutated tail or dynamic system prompt.
            prefix_blocks, lcp_diag = _split_anthropic_cache_prefix(model, cache_prefix, cc)
            sys_blocks.extend(prefix_blocks)
            if sys_parts:
                sys_blocks.append({"type": "text", "text": sys_joined})
        elif sys_parts:
            sys_blocks.append({
                "type": "text",
                "text": sys_joined,
                "cache_control": dict(cc),
            })
        payload["system"] = sys_blocks
    elif sys_parts:
        payload["system"] = sys_joined
    if temperature is not None:
        payload["temperature"] = float(temperature)
    anth_eff = _anthropic_effort(model, reasoning_effort)
    if anth_eff:
        payload["output_config"] = {"effort": anth_eff}
    if _streaming_enabled():
        payload["stream"] = True

    url, auth_hdrs, _adapter = _gateway_endpoint("anthropic")
    role_val = role_tag or "direct"
    ua = _build_user_agent(role_val)
    t0 = time.monotonic()
    timing: dict[str, int] = {}
    resp = _http_json(
        "POST",
        url,
        body=payload,
        headers={
            "anthropic-version": "2023-06-01",
            "User-Agent": ua,
            "x-bf-prom-role": role_val,
            "x-bf-transport": _TRANSPORT_MODE,
            **auth_hdrs,
        },
        timeout_s=timeout_s,
        timing=timing,
        idle_timeout_s=idle_timeout_s,
    )
    ms = int((time.monotonic() - t0) * 1000)

    stop = resp.get("stop_reason") or ""
    raw_visible = _extract_text_blocks(resp.get("content"))
    text = raw_visible
    truncated = False
    if not text and isinstance(resp.get("content"), list):
        thinking_parts = [
            b.get("thinking", "")
            for b in resp["content"]
            if isinstance(b, dict) and b.get("type") == "thinking" and isinstance(b.get("thinking"), str)
        ]
        if thinking_parts:
            truncated = True
            text = f"(only thinking tokens before stop_reason={stop or 'unknown'!r}; raise max_tokens above {eff_max_tokens})\n\n" + "".join(thinking_parts)[:1500]
    if stop == "max_tokens" and not (not raw_visible and truncated):
        truncated = True
        prefix = f"{text.rstrip()}\n\n" if text.strip() else ""
        text = f"{prefix}[WARNING: output truncated at stop_reason='max_tokens' (max_tokens={eff_max_tokens}); thinking + text exhausted the budget — raise max_tokens.]"

    u = resp.get("usage") or {}
    in_tok = _safe_int(u.get("input_tokens"))
    cache_r = _safe_int(u.get("cache_read_input_tokens"))
    cache_w = _safe_int(u.get("cache_creation_input_tokens"))
    tok = f"in={in_tok}"
    if cache_r or cache_w:
        tot_in = in_tok + cache_r + cache_w
        pct = f" ({int(round(100.0 * cache_r / tot_in))}%)" if tot_in > 0 and cache_r > 0 else ""
        tok += f" cache_r={cache_r}{pct} cache_w={cache_w}"
    elif cache_prefix:
        tok += " cache=unwritten"
    tok += f" out={_safe_int(u.get('output_tokens'))}"
    trunc_tag = " | truncated" if truncated else ""
    dur = _format_timing(ms, queue_ms=queue_ms, timing=timing)
    footer = f"[{model} | {dur} | {tok}{trunc_tag}]"
    if lcp_diag:
        footer = f"{footer} {lcp_diag}"
    return _CallResult(text, footer, visible_text=raw_visible, truncated=truncated)


def _call_chat(
    model: str,
    msgs: list[dict[str, str]],
    system: str | None,
    reasoning_effort: str | None,
    max_tokens: int | None,
    temperature: float | None,
    timeout_s: int,
    role_tag: str | None = None,
    images: list[tuple[str, str]] | None = None,
    cache_prefix: str | None = None,
    queue_ms: int = 0,
    idle_timeout_s: float = DEFAULT_STREAM_IDLE_TIMEOUT_S,
) -> tuple[str, str]:
    # Static-first: place cache_prefix BEFORE dynamic system instructions so prefix caches survive role/system tweaks.
    sys_chunks = [c for c in (cache_prefix, system) if c]
    chat_msgs: list[dict[str, Any]] = ([{"role": "system", "content": "\n\n".join(sys_chunks)}] if sys_chunks else []) + [dict(m) for m in msgs]
    if images:
        target_idx = next((i for i in range(len(chat_msgs) - 1, -1, -1) if chat_msgs[i]["role"] == "user"), None)
        if target_idx is None:
            raise ValueError("Attaching images requires at least one user message.")
        parts: list[dict[str, Any]] = [{"type": "text", "text": str(chat_msgs[target_idx]["content"])}]
        parts.extend(
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
            for mime, b64 in images
        )
        chat_msgs[target_idx] = {"role": "user", "content": parts}
    payload: dict[str, Any] = {"model": model, "messages": chat_msgs}
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)
    if temperature is not None:
        payload["temperature"] = float(temperature)
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    if _streaming_enabled():
        payload["stream"] = True

    url, auth_hdrs, _adapter = _gateway_endpoint("chat")
    role_val = role_tag or "direct"
    ua = _build_user_agent(role_val)
    t0 = time.monotonic()
    timing: dict[str, int] = {}
    resp = _http_json(
        "POST",
        url,
        body=payload,
        headers={"User-Agent": ua, "x-bf-prom-role": role_val, "x-bf-transport": _TRANSPORT_MODE, **auth_hdrs},
        timeout_s=timeout_s,
        timing=timing,
        idle_timeout_s=idle_timeout_s,
    )
    ms = int((time.monotonic() - t0) * 1000)
    raw_choices = resp.get("choices")
    choices = raw_choices if isinstance(raw_choices, list) else []
    first_choice = _as_dict(choices[0]) if choices else {}
    finish_reason = str(first_choice.get("finish_reason") or "")
    raw_visible = _extract_text_blocks(_as_dict(first_choice.get("message")).get("content")) if first_choice else ""
    text = raw_visible
    u = _as_dict(resp.get("usage"))
    cached = _safe_int(_as_dict(u.get("prompt_tokens_details")).get("cached_tokens"))
    out_tok = _safe_int(u.get("completion_tokens"))
    reasoning_tok = _safe_int(_as_dict(u.get("completion_tokens_details")).get("reasoning_tokens"))

    truncated = False
    if finish_reason == "length":
        truncated = True
        meta = ["finish_reason='length'"]
        if "max_tokens" in payload:
            meta.append(f"max_tokens={payload['max_tokens']}")
        if reasoning_tok > 0:
            meta.append(f"reasoning_tokens={reasoning_tok}")
        prefix = f"{text.rstrip()}\n\n" if text.strip() else ""
        text = f"{prefix}[WARNING: output truncated ({', '.join(meta)}); reasoning + text exhausted the budget — omit max_tokens or raise it.]"
    elif not text.strip() and (reasoning_tok > 0 or out_tok > 0):
        truncated = True
        meta = [f"out={out_tok}"]
        if reasoning_tok > 0:
            meta.append(f"reasoning_tokens={reasoning_tok}")
        if "max_tokens" in payload:
            meta.append(f"max_tokens={payload['max_tokens']}")
        text = f"[WARNING: empty visible output ({', '.join(meta)}); reasoning likely exhausted the output budget — omit max_tokens or raise it.]"

    tok = f"in={_safe_int(u.get('prompt_tokens'))}/cached={cached}/out={out_tok}"
    if reasoning_tok > 0:
        tok += f"/reasoning={reasoning_tok}"
    trunc_tag = " | truncated" if truncated else ""
    dur = _format_timing(ms, queue_ms=queue_ms, timing=timing)
    return _CallResult(text, f"[{model} | {dur} | {tok}{trunc_tag}]", visible_text=raw_visible, truncated=truncated)


def _call_responses(
    model: str,
    prompt: str | None,
    msgs: list[dict[str, str]],
    system: str | None,
    reasoning_effort: str | None,
    max_tokens: int | None,
    temperature: float | None,
    timeout_s: int,
    role_tag: str | None = None,
    images: list[tuple[str, str]] | None = None,
    cache_prefix: str | None = None,
    queue_ms: int = 0,
    idle_timeout_s: float = DEFAULT_STREAM_IDLE_TIMEOUT_S,
) -> tuple[str, str]:
    # Static-first: place cache_prefix BEFORE dynamic system instructions so prefix caches survive role/system tweaks.
    sys_parts = [c for c in (cache_prefix, system) if c]
    non_sys: list[dict[str, Any]] = []
    for m in msgs:
        if m["role"] == "system":
            sys_parts.append(m["content"])
        else:
            non_sys.append({"role": m["role"], "content": m["content"]})

    if images:
        target_idx = next((i for i in range(len(non_sys) - 1, -1, -1) if non_sys[i]["role"] == "user"), None)
        if target_idx is None:
            raise ValueError("Attaching images requires at least one user message.")
        parts: list[dict[str, Any]] = [{"type": "input_text", "text": str(non_sys[target_idx]["content"])}]
        parts.extend(
            {"type": "input_image", "image_url": f"data:{mime};base64,{b64}"}
            for mime, b64 in images
        )
        non_sys[target_idx] = {"role": "user", "content": parts}
        input_val: Any = non_sys
    elif len(non_sys) == 1 and non_sys[0]["role"] == "user" and not (prompt is None and len(msgs) > 1):
        input_val = non_sys[0]["content"]
    else:
        input_val = non_sys if non_sys else (prompt or "")

    payload: dict[str, Any] = {"model": model, "input": input_val}
    if sys_parts:
        payload["instructions"] = "\n\n".join(sys_parts)
    if max_tokens is not None:
        payload["max_output_tokens"] = max(16, int(max_tokens))
    if temperature is not None:
        payload["temperature"] = float(temperature)
    if reasoning_effort:
        payload["reasoning"] = {"effort": reasoning_effort}
    if _streaming_enabled():
        payload["stream"] = True

    url, auth_hdrs, _adapter = _gateway_endpoint("responses")
    role_val = role_tag or "direct"
    ua = _build_user_agent(role_val)
    t0 = time.monotonic()
    timing: dict[str, int] = {}
    resp = _http_json(
        "POST",
        url,
        body=payload,
        headers={"User-Agent": ua, "x-bf-prom-role": role_val, "x-bf-transport": _TRANSPORT_MODE, **auth_hdrs},
        timeout_s=timeout_s,
        timing=timing,
        idle_timeout_s=idle_timeout_s,
    )
    ms = int((time.monotonic() - t0) * 1000)

    if isinstance(resp.get("output_text"), str) and resp["output_text"]:
        raw_visible = resp["output_text"]
    else:
        parts = []
        for item in resp.get("output") or []:
            if isinstance(item, dict) and item.get("type") == "message":
                chunk = _extract_text_blocks(item.get("content"))
                if chunk:
                    parts.append(chunk)
        raw_visible = "\n".join(parts)
    text = raw_visible

    u = _as_dict(resp.get("usage"))
    cached = _safe_int(_as_dict(u.get("input_tokens_details")).get("cached_tokens"))
    out_tok = _safe_int(u.get("output_tokens"))
    reasoning_tok = _safe_int(_as_dict(u.get("output_tokens_details")).get("reasoning_tokens"))

    status = str(resp.get("status") or "")
    inc_reason = str(_as_dict(resp.get("incomplete_details")).get("reason") or "")
    truncated = False
    if status == "incomplete":
        truncated = True
        meta = ["status='incomplete'"]
        if inc_reason:
            meta.append(f"reason={inc_reason!r}")
        if "max_output_tokens" in payload:
            meta.append(f"max_output_tokens={payload['max_output_tokens']}")
        if reasoning_tok > 0:
            meta.append(f"reasoning_tokens={reasoning_tok}")
        prefix = f"{text.rstrip()}\n\n" if text.strip() else ""
        hint = "reasoning + text exhausted the budget — omit max_tokens or raise it." if inc_reason == "max_output_tokens" else "response stopped before completion."
        text = f"{prefix}[WARNING: response incomplete ({', '.join(meta)}); {hint}]"
    elif not text.strip() and (reasoning_tok > 0 or out_tok > 0):
        truncated = True
        meta = [f"out={out_tok}"]
        if reasoning_tok > 0:
            meta.append(f"reasoning_tokens={reasoning_tok}")
        if "max_output_tokens" in payload:
            meta.append(f"max_output_tokens={payload['max_output_tokens']}")
        text = f"[WARNING: empty visible output ({', '.join(meta)}); reasoning likely exhausted the output budget — omit max_tokens or raise it.]"

    tok = f"in={_safe_int(u.get('input_tokens'))}/cached={cached}/out={out_tok}"
    if reasoning_tok > 0:
        tok += f"/reasoning={reasoning_tok}"
    trunc_tag = " | truncated" if truncated else ""
    dur = _format_timing(ms, queue_ms=queue_ms, timing=timing)
    return _CallResult(text, f"[{model} | {dur} | {tok}{trunc_tag}]", visible_text=raw_visible, truncated=truncated)


def _resolve_role_runtime_limits(
    role: str | None,
    roles_path: str | None = None,
) -> tuple[int | None, float | None, int | None]:
    """Return optional bounded `(timeout_s, stream_idle_timeout_s, max_tokens)` configured for `role` in roles.json."""
    if not role:
        return None, None, None
    roles = _load_roles(roles_path, strict=False)
    spec = roles.get(role)
    if not isinstance(spec, dict):
        return None, None, None
    t_raw = spec.get("timeout_s")
    role_timeout = (
        int(t_raw)
        if isinstance(t_raw, int) and not isinstance(t_raw, bool) and MIN_TIMEOUT_S <= t_raw <= MAX_TIMEOUT_S
        else None
    )
    i_raw = spec.get("stream_idle_timeout_s")
    role_idle: float | None = None
    if isinstance(i_raw, (int, float)) and not isinstance(i_raw, bool):
        f_val = float(i_raw)
        if math.isfinite(f_val) and 0.0 <= f_val <= float(MAX_TIMEOUT_S):
            role_idle = f_val
    m_raw = spec.get("max_tokens")
    role_max_tokens = (
        int(m_raw)
        if isinstance(m_raw, int) and not isinstance(m_raw, bool) and MIN_MAX_TOKENS <= m_raw <= MAX_MAX_TOKENS
        else None
    )
    return role_timeout, role_idle, role_max_tokens


def _resolve_role_timeouts(role: str | None, roles_path: str | None = None) -> tuple[int | None, float | None]:
    rt, ri, _rm = _resolve_role_runtime_limits(role, roles_path)
    return rt, ri


def _validate_explicit_timeout(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or not (MIN_TIMEOUT_S <= raw <= MAX_TIMEOUT_S):
        raise ValueError(f"'timeout_s' must be an integer in [{MIN_TIMEOUT_S}, {MAX_TIMEOUT_S}], got {raw!r}.")
    return raw


def _validate_explicit_max_tokens(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or not (MIN_MAX_TOKENS <= raw <= MAX_MAX_TOKENS):
        raise ValueError(f"'max_tokens' must be an integer in [{MIN_MAX_TOKENS}, {MAX_MAX_TOKENS}], got {raw!r}.")
    return raw


def _resolve_role_fallbacks(role: str | None, primary_model: str, roles_path: str | None = None) -> list[str]:
    if not role:
        return []
    roles = _load_roles(roles_path, strict=False)
    spec = roles.get(role)
    if not isinstance(spec, dict):
        return []
    raw = spec.get("fallback_models")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen = {primary_model}
    for item in raw:
        if isinstance(item, str) and item.strip() and item.strip() not in seen:
            seen.add(item.strip())
            out.append(item.strip())
    return out


def _strict_roles_enabled() -> bool:
    return os.environ.get("BIFROST_MCP_STRICT_ROLES", "").strip().lower() in {"1", "true", "yes", "on"}


def _find_matching_role(model: str, roles_path: str | None = None) -> str | None:
    """Return the configured role name whose primary or fallback model matches `model` (exact lookup)."""
    target = (model or "").strip()
    if not target:
        return None
    roles = _load_roles(roles_path, strict=False)
    for rname in sorted(roles):
        spec = roles[rname]
        if isinstance(spec, dict) and str(spec.get("model") or "").strip() == target:
            return rname
    for rname in sorted(roles):
        spec = roles[rname]
        if isinstance(spec, dict) and isinstance(spec.get("fallback_models"), list):
            if any(isinstance(fb, str) and fb.strip() == target for fb in spec["fallback_models"]):
                return rname
    return None


def _is_transient_fallback_error(exc: Exception) -> bool:
    if isinstance(exc, (StreamDeadlineError, BudgetExceededError)):
        return False
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, BifrostUpstreamError):
        return exc.transient
    return False


def tool_ask_model(args: dict[str, Any]) -> str:
    primary_model, effort, used_role = _resolve_target(args.get("model"), args.get("role"), args.get("reasoning_effort"))
    matched_role: str | None = None
    if used_role is None:
        matched_role = _find_matching_role(primary_model)
        if _strict_roles_enabled():
            roles = _load_roles(strict=False)
            avail = ", ".join(sorted(roles)) or "(none configured)"
            if matched_role:
                raise ValueError(
                    f"BIFROST_MCP_STRICT_ROLES=1: model {primary_model!r} maps to role={matched_role!r}; "
                    f"pass role={matched_role!r} instead of explicit 'model' (available roles: {avail})."
                )
            raise ValueError(
                f"BIFROST_MCP_STRICT_ROLES=1: explicit model={primary_model!r} is disabled; "
                f"pass 'role' instead (available roles: {avail})."
            )
    new_msgs = _normalize_messages(args.get("prompt"), args.get("messages"))
    if not new_msgs:
        raise ValueError("Provide either 'prompt' or a non-empty 'messages' array.")
    images = _load_images(args.get("images"))
    role_timeout, role_idle, role_max_tokens = _resolve_role_runtime_limits(used_role)
    explicit_timeout = _validate_explicit_timeout(args.get("timeout_s"))
    explicit_max_tokens = _validate_explicit_max_tokens(args.get("max_tokens"))
    timeout_s = explicit_timeout if explicit_timeout is not None else (role_timeout or DEFAULT_TIMEOUT_S)
    allow_detach = bool(args.get("_allow_detach", True))
    eff_detach = _resolve_detach_after_s(args.get("detach_after_s")) if allow_detach else 0.0
    bg_override = args.get("_bg_timeout_s")
    detach_active = eff_detach > 0.0 or (isinstance(bg_override, int) and bg_override > 0)
    if explicit_timeout is None and role_timeout is None:
        if eff_detach > 0.0:
            upstream_timeout_s = max(timeout_s, _resolve_bg_timeout_s())
        elif isinstance(bg_override, int) and bg_override > timeout_s:
            upstream_timeout_s = bg_override
        else:
            upstream_timeout_s = timeout_s
    elif explicit_timeout == DEFAULT_TIMEOUT_S and detach_active:
        # Callers echoing the legacy 300s default should not downgrade a detached background budget
        bg_cap = role_timeout if (role_timeout is not None and role_timeout > DEFAULT_TIMEOUT_S) else (
            bg_override if isinstance(bg_override, int) else _resolve_bg_timeout_s()
        )
        upstream_timeout_s = max(timeout_s, bg_cap)
    else:
        upstream_timeout_s = timeout_s
    idle_timeout_s = role_idle if role_idle is not None else DEFAULT_STREAM_IDLE_TIMEOUT_S
    eff_max_tokens = explicit_max_tokens if explicit_max_tokens is not None else role_max_tokens
    thread_id = _validate_thread_id(args.get("thread_id"))
    cache_prefix = _merge_cache_prefix(args.get("cache_prefix"), args.get("cache_prefix_files"))
    cache_ttl = args.get("cache_ttl")
    if cache_ttl is not None and str(cache_ttl).strip().lower() not in ("5m", "1h"):
        raise ValueError(f"Invalid cache_ttl {cache_ttl!r}: expected '5m' or '1h'.")
    system = args.get("system")
    reset_thread = bool(args.get("reset_thread", False))

    raw_candidates = [primary_model] + _resolve_role_fallbacks(used_role, primary_model)
    pinned_primary = bool(thread_id and not reset_thread and _has_thread_history(thread_id, primary_model))
    candidates = _order_candidates_for_call(raw_candidates, pinned_primary=pinned_primary)
    _check_daily_budget_guard(used_role, primary_model)

    def _run_candidate(cand_model: str) -> str:
        proto = _provider_protocol(cand_model)
        if thread_id:
            eff_system, eff_prefix, prior_history = _thread_prepare(
                thread_id, cand_model, system, cache_prefix, reset=reset_thread
            )
            eff_prior = _mask_prior_observations(prior_history)
            msgs = eff_prior + new_msgs
            prompt_arg = None if eff_prior else args.get("prompt")
        else:
            eff_system, eff_prefix = system, cache_prefix
            msgs = new_msgs
            prompt_arg = args.get("prompt")

        def _invoke_upstream() -> _CallResult:
            sem = _get_provider_semaphore(cand_model)
            q0 = time.monotonic()
            with sem:
                queue_ms = int((time.monotonic() - q0) * 1000)
                if proto == "anthropic":
                    return _call_anthropic(
                        cand_model, msgs, eff_system, eff_max_tokens, args.get("temperature"), upstream_timeout_s,
                        role_tag=used_role, reasoning_effort=effort, images=images,
                        cache_prefix=eff_prefix, enable_turn_cache=bool(thread_id),
                        cache_ttl=cache_ttl, queue_ms=queue_ms, idle_timeout_s=idle_timeout_s,
                    )
                if proto == "chat":
                    return _call_chat(
                        cand_model, msgs, eff_system, effort, eff_max_tokens, args.get("temperature"), upstream_timeout_s,
                        role_tag=used_role, images=images, cache_prefix=eff_prefix, queue_ms=queue_ms,
                        idle_timeout_s=idle_timeout_s,
                    )
                return _call_responses(
                    cand_model, prompt_arg, msgs, eff_system, effort, eff_max_tokens, args.get("temperature"), upstream_timeout_s,
                    role_tag=used_role, images=images, cache_prefix=eff_prefix, queue_ms=queue_ms,
                    idle_timeout_s=idle_timeout_s,
                )

        temp_val = args.get("temperature")
        can_coalesce = (not thread_id) and (temp_val is None or float(temp_val) == 0.0)
        if can_coalesce:
            sf_key = _singleflight_key({
                "model": cand_model,
                "role": used_role,
                "system": eff_system,
                "cache_prefix": eff_prefix,
                "cache_ttl": cache_ttl,
                "msgs": msgs,
                "img_sha": hashlib.sha256("".join(b64 for _, b64 in images).encode("ascii")).hexdigest()[:16] if images else "",
                "effort": effort,
                "max_tokens": eff_max_tokens,
                "temperature": temp_val,
                "timeout_s": upstream_timeout_s,
                "idle_timeout_s": idle_timeout_s,
            })
            res, was_coalesced = _singleflight_call(sf_key, _invoke_upstream)
        else:
            res, was_coalesced = _invoke_upstream(), False

        text, footer = res[0], res[1]
        if was_coalesced:
            footer = f"{footer} [coalesced]"
        is_truncated = bool(getattr(res, "truncated", False))
        visible_text = getattr(res, "visible_text", text)
        if thread_id and (text or is_truncated):
            commit_text = _sanitize_truncated_for_thread(visible_text) if is_truncated else text
            turns = _thread_commit(thread_id, cand_model, eff_system, eff_prefix, new_msgs, commit_text)
            trunc_meta = " truncated=true" if is_truncated else ""
            footer = f"[thread={thread_id} turns={turns}{trunc_meta}] {footer}"
        if cand_model != primary_model:
            footer = f"[fallback: {primary_model} -> {cand_model}] {footer}"
        if used_role:
            footer = f"[role={used_role}] {footer}"
        elif matched_role:
            footer = f"{footer} [hint: matches role={matched_role}; pass role='{matched_role}' for auto-fallback & SLO]"
        if (
            proto == "anthropic"
            and not eff_prefix
            and not thread_id
            and len(str(args.get("prompt") or "")) >= CACHE_HINT_MIN_CHARS
        ):
            footer = (
                f"{footer} [cache-hint: prompt >=16KB without cache_prefix/thread_id; "
                "pass static context via cache_prefix_files or cache_prefix + thread_id for multi-round cache reuse]"
            )
        drift_tag = _check_on_disk_version_drift()
        if drift_tag:
            footer = f"{footer} {drift_tag}"
        return f"{text.strip() if text else '(empty response)'}\n\n{footer}"

    def _exec_all_candidates() -> str:
        last_exc: Exception | None = None
        for idx, cand_model in enumerate(candidates):
            try:
                if thread_id:
                    with _get_thread_key_lock(thread_id, cand_model):
                        out = _run_candidate(cand_model)
                else:
                    out = _run_candidate(cand_model)
                _record_model_outcome(cand_model, ok=True)
                _emit_mcp_event(
                    "fallback_ok" if cand_model != primary_model else "call_ok",
                    role=used_role,
                    model=cand_model,
                    primary=primary_model,
                )
                return out
            except Exception as exc:
                last_exc = exc
                _record_model_outcome(cand_model, ok=False, exc=exc)
                _emit_mcp_event(
                    "deadline_timeout" if isinstance(exc, StreamDeadlineError) else "call_error",
                    role=used_role,
                    model=cand_model,
                    error_type=type(exc).__name__,
                )
                if idx + 1 < len(candidates) and _is_transient_fallback_error(exc):
                    _log(f"Transient error on {cand_model} ({exc}); falling back to {candidates[idx + 1]}")
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    job_label = f"role:{used_role}" if used_role else primary_model
    return _run_with_detach(
        kind="ask_model",
        label=job_label,
        fn=_exec_all_candidates,
        detach_after_s=eff_detach,
    )


def tool_compare_models(args: dict[str, Any]) -> str:
    models = args.get("models")
    roles = args.get("roles")
    if models and roles:
        raise ValueError("Specify either 'models' or 'roles', not both.")
    targets: list[tuple[str, dict[str, Any]]] = []
    if isinstance(roles, list) and roles:
        if not (2 <= len(roles) <= 6):
            raise ValueError("'roles' must be a list of 2 to 6 role names.")
        for r in roles:
            rn = str(r).strip()
            targets.append((f"role:{rn}", {"role": rn}))
    elif isinstance(models, list) and models:
        if not (2 <= len(models) <= 6):
            raise ValueError("'models' must be a list of 2 to 6 model slugs.")
        for m in models:
            ms = str(m).strip()
            targets.append((ms, {"model": ms}))
    else:
        raise ValueError("Provide either 'models' or 'roles' (2 to 6 items).")
    prompt = str(args.get("prompt") or "")
    if not prompt:
        raise ValueError("Missing required parameter: prompt")
    raw_quorum = args.get("min_quorum")
    if raw_quorum is None:
        min_quorum = len(targets)
    else:
        if isinstance(raw_quorum, bool) or not isinstance(raw_quorum, int) or not (1 <= raw_quorum <= len(targets)):
            raise ValueError(f"'min_quorum' must be an integer in [1, {len(targets)}], got {raw_quorum!r}.")
        min_quorum = raw_quorum

    eff_detach = _resolve_detach_after_s(args.get("detach_after_s"))
    bg_timeout_s = _resolve_bg_timeout_s() if eff_detach > 0.0 else None

    # Resolve cache_prefix_files ONCE before fan-out so all compared models get byte-identical static prefix.
    merged_prefix = _merge_cache_prefix(args.get("cache_prefix"), args.get("cache_prefix_files"))
    shared = {
        "prompt": prompt,
        "system": args.get("system"),
        "cache_prefix": merged_prefix,
        "cache_ttl": args.get("cache_ttl"),
        "thread_id": args.get("thread_id"),
        "reset_thread": bool(args.get("reset_thread", False)),
        "images": args.get("images"),
        "reasoning_effort": args.get("reasoning_effort"),
        "max_tokens": args.get("max_tokens"),
        "timeout_s": args.get("timeout_s"),
        "_allow_detach": False,
        "_bg_timeout_s": bg_timeout_s,
    }

    progress: dict[str, Any] = {"completed": 0, "total": len(targets)}
    prog_lock = threading.Lock()

    def _run_compare() -> str:
        def _run_one(extra: dict[str, Any]) -> tuple[bool, str]:
            try:
                return True, tool_ask_model({**shared, **extra})
            except Exception as exc:
                return False, f"ERROR: {exc}"
            finally:
                with prog_lock:
                    progress["completed"] = int(progress.get("completed", 0)) + 1

        results: dict[int, tuple[bool, str]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
            fmap = {pool.submit(_run_one, extra): i for i, (_, extra) in enumerate(targets)}
            for fut in concurrent.futures.as_completed(fmap):
                results[fmap[fut]] = fut.result()

        total = len(targets)
        succeeded = sum(1 for ok, _ in results.values() if ok)
        failed_labels = [targets[i][0] for i in range(total) if not results[i][0]]
        degraded = bool(failed_labels)
        quorum_met = succeeded >= min_quorum
        status = "COMPLETE" if not degraded else ("DEGRADED" if quorum_met else "INCONCLUSIVE")
        roles_cfg = _load_roles(strict=False)
        models_meta: list[dict[str, Any]] = []
        for i, (lbl, extra) in enumerate(targets):
            ok_i, txt_i = results[i]
            m_slug = ""
            fam = ""
            if "role" in extra:
                spec = roles_cfg.get(extra["role"])
                if isinstance(spec, dict):
                    m_slug = str(spec.get("model") or "")
                    fam = str(spec.get("family") or "")
            elif "model" in extra:
                m_slug = str(extra["model"] or "")
            prov = m_slug.split("/", 1)[0] if "/" in m_slug else ""
            models_meta.append({
                "target": lbl,
                "model": m_slug,
                "provider": prov,
                "family": fam,
                "ok": ok_i,
                "output_sha256": hashlib.sha256(txt_i.encode("utf-8", errors="replace")).hexdigest()[:16] if ok_i else "",
            })
        receipt_id = _record_quorum_receipt(
            targets=[lbl for lbl, _ in targets],
            succeeded=succeeded,
            total=total,
            min_quorum=min_quorum,
            quorum_met=quorum_met,
            status=status,
            prompt_text=prompt,
            models_meta=models_meta,
            shared_prefix=True,
        )
        quorum_parts = [
            f"status={status}",
            f"quorum_met={'true' if quorum_met else 'false'}",
            f"succeeded={succeeded}/{total}",
            f"min_quorum={min_quorum}",
            f"degraded={'true' if degraded else 'false'}",
        ]
        if failed_labels:
            safe_failed = [re.sub(r"[\s,\[\]]+", "_", lbl) for lbl in failed_labels]
            quorum_parts.append(f"failed={','.join(safe_failed)}")
        quorum_parts.extend([f"receipt_id={receipt_id}", f"transport={_TRANSPORT_MODE}"])
        header = f"[quorum: {' '.join(quorum_parts)}]"
        drift_tag = _check_on_disk_version_drift()
        if drift_tag:
            header += f"\n{drift_tag}"
        if len(prompt) >= CACHE_HINT_MIN_CHARS and not shared["cache_prefix"] and not shared["thread_id"]:
            header += (
                "\n[cache-hint: prompt >=16KB without cache_prefix/thread_id; "
                "pass shared grounding files via cache_prefix_files or cache_prefix (+ cache_ttl='1h' for waves >5m apart)]"
            )
        body = "\n\n---\n\n".join(f"## {label}\n\n{results[i][1]}" for i, (label, _) in enumerate(targets))
        return f"{header}\n\n{body}"

    return _run_with_detach(
        kind="compare_models",
        label=",".join(lbl for lbl, _ in targets),
        fn=_run_compare,
        detach_after_s=eff_detach,
        progress=progress,
    )


def tool_run_codex_task(args: dict[str, Any]) -> str:
    _log("[deprecated] run_codex_task is deprecated in v1.12.0; invoke native harness subagents or `codex exec` directly.")
    prompt = str(args.get("prompt") or "")
    if not prompt:
        raise ValueError("Missing required parameter: prompt")
    model, effort, used_role = _resolve_target(args.get("model"), args.get("role"), args.get("reasoning_effort"))
    workdir = os.path.expanduser(str(args.get("workdir") or os.getcwd()))
    sandbox = str(args.get("sandbox") or "read-only")
    if sandbox not in ("read-only", "workspace-write"):
        raise ValueError("sandbox must be 'read-only' or 'workspace-write'")
    timeout_s = int(args.get("timeout_s") or DEFAULT_TIMEOUT_S)
    if not os.path.isfile(CODEX_BIN) or not os.access(CODEX_BIN, os.X_OK):
        raise FileNotFoundError(f"Codex executable not found: {CODEX_BIN}")

    profile_path = os.path.join(CODEX_DIR, f"{used_role}.config.toml") if used_role else ""
    if used_role and os.path.isfile(profile_path):
        cmd = [CODEX_BIN, "exec", "-p", used_role, "-s", sandbox, "-C", workdir, "--skip-git-repo-check"]
        if args.get("reasoning_effort"):
            cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
    else:
        cmd = [CODEX_BIN, "exec", "-m", model, "-s", sandbox, "-C", workdir, "--skip-git-repo-check"]
        if effort:
            cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
    cmd.append(prompt)

    env = os.environ.copy()
    for k in ("NO_PROXY", "no_proxy"):
        items = [x.strip() for x in env.get(k, "").split(",") if x.strip()]
        for h in ("127.0.0.1", "localhost", "::1"):
            if h not in items:
                items.append(h)
        env[k] = ",".join(items)

    t0 = time.monotonic()
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_s, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        return f"Codex timed out after {timeout_s}s.\nstderr: {(exc.stderr or '')[:2000]}"
    ms = int((time.monotonic() - t0) * 1000)
    parts = [f"exit_code={proc.returncode} | model={model} | sandbox={sandbox} | {ms}ms"]
    if proc.stdout.strip():
        parts.append(proc.stdout.strip())
    if proc.stderr.strip() and (proc.returncode != 0 or not proc.stdout.strip()):
        parts.append(f"[stderr]\n{proc.stderr.strip()[:4000]}")
    return "\n\n".join(parts)


def _parse_tool_call_names(raw: Any) -> list[str]:
    if not raw or not isinstance(raw, str):
        return []
    s = raw.strip()
    if not s or s == "[]":
        return []
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list):
                return [str(x).strip() for x in arr if isinstance(x, str) and x.strip()]
        except Exception:
            pass
    return [x.strip() for x in s.split(",") if x.strip()]


def tool_bifrost_status(args: dict[str, Any]) -> str:
    days = max(1, min(365, int(args.get("days") or 7)))
    lines: list[str] = []
    drift_tag = _check_on_disk_version_drift()
    if drift_tag:
        lines.append(f"Warning: {drift_tag}")
    models_url, auth_hdrs, adapter = _gateway_endpoint("models")
    try:
        data = _http_json("GET", models_url, headers=auth_hdrs or None, timeout_s=15)
        model_list = data.get("data") or data.get("models") or []
        lines.append(f"Gateway ({adapter}): OK ({models_url} -> HTTP 200, {len(model_list)} models)")
    except Exception as exc:
        lines.append(f"Gateway ({adapter}): ERROR ({exc})")

    roles = _load_roles()
    lines.extend(["", f"Roles ({_resolve_roles_path()}):"])
    if roles:
        for rname, spec in roles.items():
            if isinstance(spec, dict):
                fam = f" [{spec.get('family')}]" if spec.get("family") else ""
                lines.append(f"  - {rname}: {spec.get('model')}{fam}")
    else:
        lines.append("  (none configured)")

    if adapter != "bifrost":
        lines.extend(["", f"Telemetry: adapter={adapter!r} (Bifrost SQLite budget/logs skipped)."])
        return "\n".join(lines)

    lines.extend(["", "Budgets:"])
    try:
        with _ro_sqlite_connect(BIFROST_CONFIG_DB) as conn:
            rows = conn.execute("SELECT id, current_usage, max_limit, reset_duration, last_reset FROM governance_budgets ORDER BY id").fetchall()
        for bid, u, lim, dur, lr in rows or []:
            u, lim = float(u or 0), float(lim or 0)
            pct = (u / lim * 100.0) if lim > 0 else 0.0
            lines.append(f"  - {bid}: ${u:.4f} / ${lim:.2f} ({pct:.1f}%) | reset={dur} | last={lr or '-'}")
        if not rows:
            lines.append("  (none configured)")
    except Exception as exc:
        lines.append(f"  ERROR: {exc}")

    lines.extend(["", f"Usage (last {days} day(s)):"])
    try:
        with _ro_sqlite_connect(BIFROST_LOGS_DB) as conn:
            rows = conn.execute(
                "SELECT provider, model, COUNT(*), COALESCE(SUM(prompt_tokens), 0), "
                "COALESCE(SUM(cached_read_tokens), 0), COALESCE(SUM(completion_tokens), 0), COALESCE(SUM(cost), 0.0) "
                "FROM logs WHERE model != '' AND timestamp >= datetime('now', ?) "
                "GROUP BY provider, model ORDER BY COUNT(*) DESC LIMIT 20",
                (f"-{days} days",),
            ).fetchall()
        for prov, mod, cnt, ptok, ctok, otok, cost in rows or []:
            cp = (ctok / ptok * 100.0) if ptok > 0 else 0.0
            lines.append(f"  - {prov}/{mod}: calls={cnt}, in={ptok:,}, cached={ctok:,} ({cp:.1f}%), out={otok:,}, cost=${float(cost):.4f}")
        if not rows:
            lines.append("  (no requests in window)")

        model_roles_map: dict[str, list[str]] = {}
        for rname, spec in roles.items():
            if isinstance(spec, dict) and spec.get("model"):
                slug = str(spec["model"]).strip()
                if slug:
                    model_roles_map.setdefault(slug, []).append(str(rname))
        unique_model_to_role = {slug: rns[0] for slug, rns in model_roles_map.items() if len(rns) == 1}

        with _ro_sqlite_connect(BIFROST_LOGS_DB) as conn:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(logs)").fetchall()}
            has_tools_col = "tool_call_names" in cols
            t_expr = "tool_call_names" if has_tools_col else "''"
            rrows = conn.execute(
                f"SELECT provider, model, user_agent, status, stop_reason, latency, prompt_tokens, cached_read_tokens, cost, {t_expr} "
                "FROM logs WHERE model != '' AND timestamp >= datetime('now', ?)",
                (f"-{days} days",),
            ).fetchall()

        by_role: dict[str, list[tuple]] = {}
        role_split: dict[str, list[int]] = {}
        tool_counts: dict[str, int] = {}
        inproc_calls = 0
        for rr in rrows or []:
            prov, mod, ua = rr[0], rr[1], rr[2]
            if "transport=inproc" in str(ua or ""):
                inproc_calls += 1
            slug = f"{prov}/{mod}"
            m = _ROLE_UA_RE.search(str(ua or ""))
            if m:
                rname = m.group(1)
                by_role.setdefault(rname, []).append(rr)
                rc = role_split.setdefault(rname, [0, 0])
                rc[0] += 1
            elif slug in unique_model_to_role:
                rname = unique_model_to_role[slug]
                by_role.setdefault(rname, []).append(rr)
                rc = role_split.setdefault(rname, [0, 0])
                rc[1] += 1
            if has_tools_col:
                for nm in _parse_tool_call_names(rr[9]):
                    tool_counts[nm] = tool_counts.get(nm, 0) + 1

        if by_role:
            lines.extend(["", f"Role Observability (tagged + inferred via roles.json, last {days} day(s)):"])
            for rname, items in sorted(by_role.items(), key=lambda kv: -len(kv[1])):
                errs = sum(1 for x in items if str(x[3]).lower() != "success")
                truncs = sum(1 for x in items if str(x[4]).lower() in ("length", "max_tokens", "incomplete"))
                lats = [float(x[5] or 0) / 1000.0 for x in items if x[5] is not None]
                p50 = f"{statistics.median(lats):.1f}s" if lats else "-"
                pt = sum(int(x[6] or 0) for x in items)
                ct = sum(int(x[7] or 0) for x in items)
                cp = (ct / pt * 100.0) if pt > 0 else 0.0
                rcost = sum(float(x[8] or 0.0) for x in items)
                tg, inf = role_split.get(rname, [0, 0])
                lines.append(f"  - role={rname}: calls={len(items)} ({tg} tag/{inf} inf), err={errs}, trunc={truncs}, cache={cp:.0f}%, p50={p50}, cost=${rcost:.4f}")
            direct_cnt = len(by_role.get("direct") or [])
            tot_role_calls = sum(len(v) for v in by_role.values())
            if direct_cnt >= 5 and tot_role_calls > 0 and (direct_cnt / tot_role_calls) >= 0.20:
                lines.append(
                    f"  Hint: role=direct accounts for {direct_cnt}/{tot_role_calls} ({direct_cnt * 100 // tot_role_calls}%) "
                    "of role traffic — pass role= instead of explicit model= for automatic fallback_models and role SLO telemetry."
                )
        if inproc_calls > 0:
            lines.append(
                f"  Warning: {inproc_calls} call(s) used transport=inproc (direct Python import bypassing MCP stdio)."
            )

        if _HEALTH_MOD is not None and os.path.isfile(BIFROST_HEALTH_PATH):
            try:
                hstore = _HEALTH_MOD.load_health(BIFROST_HEALTH_PATH)
                active_deg = []
                for hslug, hrec in sorted((hstore.get("entries") or {}).items()):
                    eff, detail = _HEALTH_MOD.effective_status(hrec)
                    if eff == "degraded":
                        active_deg.append(f"  - {hslug}: {detail}")
                if active_deg:
                    lines.extend(["", "Active Circuit-Breaker Cooldowns:"])
                    lines.extend(active_deg)
            except Exception:
                pass

        if has_tools_col and tool_counts:
            lines.extend(["", f"Top Tools (via tool_call_names, last {days} day(s)):"])
            for nm, cnt in sorted(tool_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:15]:
                lines.append(f"  - {nm}: calls={cnt}")
    except Exception as exc:
        lines.append(f"  ERROR: {exc}")
    return "\n".join(lines)


TOOL_HANDLERS = {
    "list_models": tool_list_models,
    "ask_model": tool_ask_model,
    "compare_models": tool_compare_models,
    "poll_job": tool_poll_job,
    "run_codex_task": tool_run_codex_task,
    "bifrost_status": tool_bifrost_status,
}


def _handle(msg: dict[str, Any]) -> None:
    msg_id = msg.get("id")
    if msg_id is None:
        return
    method = msg.get("method")
    params = msg.get("params") or {}
    try:
        if method == "initialize":
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": _get_server_instructions(),
                },
            })
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            handler = TOOL_HANDLERS.get(params.get("name"))
            if not handler:
                _send({"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": f"Unknown tool: {params.get('name')}"}], "isError": True}})
                return
            try:
                text = handler(params.get("arguments") or {})
                _send({"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": text}]}})
            except Exception as exc:
                _send({"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}})
        else:
            _send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})
    except Exception as exc:
        _log(f"Unhandled error for {method!r}: {exc}")
        _send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32603, "message": str(exc)}})


def _log_future_error(fut: concurrent.futures.Future[None]) -> None:
    if fut.cancelled():
        return
    exc = fut.exception()
    if exc is not None:
        _log(f"Unhandled worker exception: {exc!r}")


def main() -> int:
    global _TRANSPORT_MODE
    _TRANSPORT_MODE = "mcp-stdio"
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_REQUESTS) as pool:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError as exc:
                _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}})
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("method") == "tools/call" and msg.get("id") is not None:
                fut = pool.submit(_handle, msg)
                fut.add_done_callback(_log_future_error)
            else:
                _handle(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
