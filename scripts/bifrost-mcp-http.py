#!/usr/bin/env python3
"""Optional Streamable HTTP MCP transport for bifrost-models using the official Python MCP SDK.

Install the optional extra (`pip install "mcp>=1.6"`) and run:
  python3 scripts/bifrost-mcp-http.py --host 127.0.0.1 --port 8089

Delegates directly to the core handlers in `bifrost-mcp-server.py` with `transport=mcp-http`
so any modern MCP harness (Claude Code, Codex CLI, OpenCode, Cursor, Antigravity) can connect
over Streamable HTTP with zero bespoke HTTP/SSE framing.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def _validate_loopback_host(host: str) -> None:
    if str(host).strip().lower() not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"bifrost-mcp-http refuses non-loopback bind host {host!r} "
            f"(allowed: {', '.join(sorted(_LOOPBACK_HOSTS))})."
        )


def _load_core_server():
    here = Path(__file__).resolve().parent
    core_path = here / "bifrost-mcp-server.py"
    if not core_path.is_file():
        core_path = here / "bifrost-mcp-server"
    spec = importlib.util.spec_from_file_location("bifrost_mcp_core", str(core_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {core_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._TRANSPORT_MODE = "mcp-http"
    return mod


def build_fastmcp_server(*, host: str = "127.0.0.1", port: int = 8089):
    _validate_loopback_host(host)
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "The official Python MCP SDK is required for Streamable HTTP transport. "
            "Install it with: pip install 'mcp>=1.6'"
        ) from exc

    core = _load_core_server()
    app = FastMCP("bifrost-models", host=host, port=port, stateless_http=True)

    @app.tool()
    def list_models(provider: str | None = None, query: str | None = None, live: bool = False) -> str:
        """List models available through local Bifrost."""
        return core.tool_list_models({"provider": provider, "query": query, "live": live})

    @app.tool()
    def ask_model(
        prompt: str | None = None,
        role: str | None = None,
        model: str | None = None,
        system: str | None = None,
        cache_prefix: str | None = None,
        cache_prefix_files: list[str] | None = None,
        cache_ttl: str | None = None,
        thread_id: str | None = None,
        reset_thread: bool = False,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
        timeout_s: int | None = None,
        detach_after_s: float | None = None,
    ) -> str:
        """Send a prompt to a model or abstract role routed through local Bifrost."""
        args: dict[str, Any] = {
            "prompt": prompt,
            "role": role,
            "model": model,
            "system": system,
            "cache_prefix": cache_prefix,
            "cache_prefix_files": cache_prefix_files,
            "cache_ttl": cache_ttl,
            "thread_id": thread_id,
            "reset_thread": reset_thread,
            "reasoning_effort": reasoning_effort,
            "max_tokens": max_tokens,
            "timeout_s": timeout_s,
            "detach_after_s": detach_after_s,
        }
        return core.tool_ask_model({k: v for k, v in args.items() if v is not None})

    @app.tool()
    def compare_models(
        prompt: str,
        roles: list[str] | None = None,
        models: list[str] | None = None,
        system: str | None = None,
        cache_prefix: str | None = None,
        cache_prefix_files: list[str] | None = None,
        cache_ttl: str | None = None,
        thread_id: str | None = None,
        reset_thread: bool = False,
        reasoning_effort: str | None = None,
        min_quorum: int | None = None,
        timeout_s: int | None = None,
        detach_after_s: float | None = None,
    ) -> str:
        """Query 2 to 6 Bifrost roles/models in parallel and mint a receipt/v1 quorum record."""
        args: dict[str, Any] = {
            "prompt": prompt,
            "roles": roles,
            "models": models,
            "system": system,
            "cache_prefix": cache_prefix,
            "cache_prefix_files": cache_prefix_files,
            "cache_ttl": cache_ttl,
            "thread_id": thread_id,
            "reset_thread": reset_thread,
            "reasoning_effort": reasoning_effort,
            "min_quorum": min_quorum,
            "timeout_s": timeout_s,
            "detach_after_s": detach_after_s,
        }
        return core.tool_compare_models({k: v for k, v in args.items() if v is not None})

    @app.tool()
    def poll_job(job_id: str | None = None, wait_s: float = 220.0) -> str:
        """Poll a detached long-running ask_model/compare_models job (or list active jobs)."""
        return core.tool_poll_job({"job_id": job_id, "wait_s": wait_s})

    @app.tool()
    def bifrost_status(days: int = 7) -> str:
        """Check local Bifrost gateway health, budgets, usage, and role SLO."""
        return core.tool_bifrost_status({"days": days})

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Streamable HTTP MCP server for bifrost-models (official MCP SDK).")
    parser.add_argument("--host", default=os.environ.get("BIFROST_MCP_HTTP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("BIFROST_MCP_HTTP_PORT", "8089")))
    args = parser.parse_args(argv)
    try:
        _validate_loopback_host(args.host)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    try:
        app = build_fastmcp_server(host=args.host, port=args.port)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    app.run(transport="streamable-http")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
