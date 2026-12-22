#!/usr/bin/env python3
"""Provider-agnostic live capability probe for models routed through local Bifrost."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bifrost_health import DEFAULT_HEALTH_PATH, load_health, record_result, save_health  # noqa: E402

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

TOOL_DEF = [
    {
        "type": "function",
        "name": "ping_tool",
        "description": "No-op probe tool.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }
]


def _req(
    base: str,
    path: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 35,
    stream: bool = False,
) -> tuple[bool, int, int, str]:
    hdrs = {"Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=data,
        headers=hdrs,
        method="POST" if payload is not None else "GET",
    )
    t0 = time.monotonic()
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            raw = (resp.read(16384) if stream else resp.read()).decode("utf-8", errors="replace")
            ms = int((time.monotonic() - t0) * 1000)
            if stream:
                if "response.failed" in raw or ('"error":{' in raw and '"error":null' not in raw):
                    return False, resp.status, ms, f"stream_error: {raw[:100]}"
                ok = ("data:" in raw) or ("event:" in raw)
                return ok, resp.status, ms, "OK" if ok else "empty_stream"
            return True, resp.status, ms, raw
    except urllib.error.HTTPError as e:
        ms = int((time.monotonic() - t0) * 1000)
        body = e.read().decode("utf-8", errors="replace")
        msg = body
        try:
            j = json.loads(body)
            err = j.get("error")
            if isinstance(err, dict):
                msg = str(err.get("message") or err.get("error") or body)
            elif isinstance(err, str):
                msg = err
        except Exception:
            pass
        return False, e.code, ms, (msg or str(e))[:100].replace("\n", " ")
    except Exception as e:
        ms = int((time.monotonic() - t0) * 1000)
        return False, 0, ms, str(e)[:100]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Probe live Bifrost models for Responses/Chat/Anthropic, stream+tools, and reasoning efforts."
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8088", help="Bifrost base URL.")
    parser.add_argument("--provider", default="", help="Filter by provider prefix (e.g. 'openai-primary').")
    parser.add_argument("--query", default="", help="Optional substring filter on model ID.")
    parser.add_argument("--efforts", default="", help="Comma-separated reasoning.effort values to probe (e.g. 'low,medium,high,max').")
    parser.add_argument("--delay", type=float, default=0.5, help="Pause in seconds between requests to avoid RPM limits.")
    parser.add_argument("--limit", type=int, default=40, help="Max models to probe (default 40).")
    parser.add_argument("--save-health", action="store_true", help="Record probe results into ephemeral ~/.cache/bifrost/health.json.")
    parser.add_argument("--health", default=DEFAULT_HEALTH_PATH, help="Path to ephemeral health.json.")
    args = parser.parse_args()

    ok, st, _, raw = _req(args.base_url, "/openai/v1/models", timeout=20)
    if not ok:
        print(f"Failed to list models from {args.base_url}/openai/v1/models: HTTP {st} {raw}", file=sys.stderr)
        return 1

    data = json.loads(raw)
    models = sorted(
        str(m.get("id") or "")
        for m in (data.get("data") or [])
        if m.get("id")
    )
    if args.provider:
        pfx = args.provider.rstrip("/") + "/"
        models = [m for m in models if m.startswith(pfx)]
    if args.query:
        q = args.query.lower()
        models = [m for m in models if q in m.lower()]
    models = models[: args.limit]

    if not models:
        print("No models matched the filter.")
        return 0

    efforts = [e.strip() for e in args.efforts.split(",") if e.strip()]
    print(f"Probing {len(models)} model(s) on {args.base_url} (delay={args.delay}s)...\n")

    health_store = load_health(args.health) if args.save_health else None
    passed = 0
    for slug in models:
        prov = slug.split("/", 1)[0] if "/" in slug else ""
        is_anth = prov == "anthropic" or prov.endswith("-anthropic")

        ok_r, st_r, ms_r, msg_r = _req(
            args.base_url,
            "/openai/v1/responses",
            payload={
                "model": slug,
                "input": "Reply with OK without calling tools.",
                "tools": TOOL_DEF,
                "stream": True,
                "max_output_tokens": 128,
            },
            stream=True,
        )
        time.sleep(args.delay)

        extra = []
        if ok_r:
            passed += 1
        if health_store is not None:
            record_result(health_store, slug, ok=ok_r, http_status=st_r, message=msg_r, source="active")
        extra.append(f"resp+tools+stream={'OK(' + str(ms_r) + 'ms)' if ok_r else f'FAIL({st_r}:{msg_r[:45]})'}")

        if is_anth:
            ok_a, st_a, ms_a, msg_a = _req(
                args.base_url,
                "/anthropic/v1/messages",
                payload={
                    "model": slug,
                    "max_tokens": 32,
                    "messages": [{"role": "user", "content": "Reply with OK"}],
                },
                headers={"anthropic-version": "2023-06-01"},
            )
            extra.append(f"anthropic={'OK(' + str(ms_a) + 'ms)' if ok_a else f'FAIL({st_a}:{msg_a[:40]})'}")
            time.sleep(args.delay)

        if efforts and ok_r:
            etags = []
            for eff in efforts:
                ok_e, st_e, _, msg_e = _req(
                    args.base_url,
                    "/openai/v1/responses",
                    payload={
                        "model": slug,
                        "input": "Reply with OK",
                        "reasoning": {"effort": eff},
                        "max_output_tokens": 128,
                    },
                )
                etags.append(f"{eff}:OK" if ok_e else f"{eff}:FAIL({st_e})")
                time.sleep(args.delay)
            extra.append("efforts=[" + ", ".join(etags) + "]")

        print(f"  {slug:44s} | " + " | ".join(extra))

    if health_store is not None:
        save_health(health_store, args.health)
        print(f"\nSaved ephemeral health state to {args.health}.")
    print(f"\nSummary: {passed}/{len(models)} passed Responses + stream + tools.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
