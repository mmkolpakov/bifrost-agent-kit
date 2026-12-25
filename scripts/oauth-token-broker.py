#!/usr/bin/env python3
"""Stdlib-only loopback OAuth2/JWT token broker for Bifrost `oauth_key_config`.

Bifrost natively allows `http://127.0.0.1:...` as `oauth_key_config.token_url`.
This tiny local broker bridges upstream auth schemes that do not match plain
OAuth2 `client_credentials` (for example, per-request `RqUID` UUID headers such
as the public GigaChat API, or locally refreshed short-lived JWT token files)
into a standard OAuth2 JSON response:
    {"access_token": "...", "token_type": "Bearer", "expires_in": 1740}

Security invariants:
- Strictly binds to loopback (`127.0.0.1`, `localhost`, `::1`) only.
- Never logs tokens, credentials, or Authorization headers.
- Zero third-party dependencies (Python 3.10+ stdlib only).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_REFRESH_MARGIN_S = 60
_DEFAULT_TIMEOUT_S = 20


def _decode_jwt_exp(token: str) -> float | None:
    """Decode unsigned `exp` numeric claim from a JWT payload without external libs."""
    parts = token.split(".")
    if len(parts) < 2:
        return None
    payload_b64 = parts[1]
    pad = "=" * ((4 - len(payload_b64) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload_b64 + pad)
        data = json.loads(raw.decode("utf-8"))
        exp = data.get("exp")
        if isinstance(exp, (int, float)) and not isinstance(exp, bool) and exp > 0:
            return float(exp)
    except Exception:
        return None
    return None


def _normalize_expires_at(raw_data: dict[str, Any], token: str, now_ts: float) -> float:
    """Resolve absolute Unix expiry timestamp from `expires_in`, `expires_at` (s or ms), or JWT `exp`."""
    exp_in = raw_data.get("expires_in")
    if isinstance(exp_in, (int, float)) and not isinstance(exp_in, bool) and exp_in > 0:
        return now_ts + float(exp_in)

    exp_at = raw_data.get("expires_at")
    if isinstance(exp_at, (int, float)) and not isinstance(exp_at, bool) and exp_at > 0:
        val = float(exp_at)
        # Official APIs like GigaChat return Unix epoch in milliseconds (e.g. 1766690000000)
        if val > 1e12:
            val = val / 1000.0
        return val

    jwt_exp = _decode_jwt_exp(token)
    if jwt_exp is not None:
        return jwt_exp

    return now_ts + 300.0


def _build_ssl_context(ca_cert_file: str | None) -> ssl.SSLContext | None:
    if not ca_cert_file:
        return None
    expanded = os.path.expanduser(ca_cert_file)
    if not os.path.isfile(expanded):
        raise FileNotFoundError(f"CA certificate file not found: {expanded}")
    return ssl.create_default_context(cafile=expanded)


class TokenBroker:
    """Thread-safe token fetcher and cache for `oauth-client`, `token-file`, and `exec` modes."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = dict(config)
        self.mode = str(self.config.get("mode") or "oauth-client").strip().lower()
        if self.mode not in ("oauth-client", "token-file", "exec"):
            raise ValueError(f"Unsupported broker mode: {self.mode!r}")
        self.refresh_margin_s = max(
            5, int(self.config.get("refresh_margin_s", _DEFAULT_REFRESH_MARGIN_S))
        )
        self.timeout_s = max(2, int(self.config.get("timeout_s", _DEFAULT_TIMEOUT_S)))
        self._lock = threading.Lock()
        self._cached_token: str = ""
        self._cached_expires_at: float = 0.0
        self._cached_file_mtime: float = 0.0

    def get_token(self, *, force_refresh: bool = False, now_ts: float | None = None) -> dict[str, Any]:
        now = time.time() if now_ts is None else now_ts
        with self._lock:
            if not force_refresh and self._cached_token:
                if self.mode == "token-file":
                    tf = os.path.expanduser(str(self.config.get("token_file") or ""))
                    try:
                        cur_mtime = os.path.getmtime(tf)
                    except OSError:
                        cur_mtime = -1.0
                    if cur_mtime == self._cached_file_mtime and self._cached_expires_at - now > self.refresh_margin_s:
                        return self._format_response(self._cached_token, self._cached_expires_at, now)
                elif self._cached_expires_at - now > self.refresh_margin_s:
                    return self._format_response(self._cached_token, self._cached_expires_at, now)

            if self.mode == "oauth-client":
                token, exp_at = self._fetch_oauth_client(now)
            elif self.mode == "token-file":
                token, exp_at, mtime = self._fetch_token_file(now)
                self._cached_file_mtime = mtime
            else:
                token, exp_at = self._fetch_exec(now)

            self._cached_token = token
            self._cached_expires_at = exp_at
            return self._format_response(token, exp_at, now)

    @staticmethod
    def _format_response(token: str, expires_at: float, now_ts: float) -> dict[str, Any]:
        remaining = max(1, int(expires_at - now_ts))
        return {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": remaining,
        }

    def _fetch_oauth_client(self, now_ts: float) -> tuple[str, float]:
        token_url = str(self.config.get("token_url") or "").strip()
        if not token_url:
            raise ValueError("oauth-client mode requires 'token_url'")

        headers: dict[str, str] = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        extra_headers = self.config.get("extra_headers")
        if isinstance(extra_headers, dict):
            for k, v in extra_headers.items():
                if str(k).strip():
                    headers[str(k).strip()] = str(v)

        rquid_hdr = str(self.config.get("rquid_header") or "").strip()
        if rquid_hdr:
            headers[rquid_hdr] = str(uuid.uuid4())

        form: dict[str, str] = {}
        grant_type = str(self.config.get("grant_type") or "").strip()
        if grant_type:
            form["grant_type"] = grant_type
        scope = str(self.config.get("scope") or "").strip()
        if scope:
            form["scope"] = scope
        extra_form = self.config.get("extra_form")
        if isinstance(extra_form, dict):
            for k, v in extra_form.items():
                if str(k).strip():
                    form[str(k).strip()] = str(v)

        # Credentials strictly read from environment variables (never hardcoded in JSON)
        basic_env = str(self.config.get("basic_auth_env") or "").strip()
        cid_env = str(self.config.get("client_id_env") or "").strip()
        csec_env = str(self.config.get("client_secret_env") or "").strip()
        if basic_env:
            raw_b64 = os.environ.get(basic_env, "").strip()
            if not raw_b64:
                raise RuntimeError(f"Missing required environment variable: {basic_env}")
            headers["Authorization"] = f"Basic {raw_b64}"
        elif cid_env and csec_env:
            cid = os.environ.get(cid_env, "").strip()
            csec = os.environ.get(csec_env, "").strip()
            if not cid or not csec:
                raise RuntimeError(f"Missing required environment variables: {cid_env} / {csec_env}")
            if str(self.config.get("auth_style") or "basic").strip().lower() == "body":
                form["client_id"] = cid
                form["client_secret"] = csec
            else:
                b64 = base64.b64encode(f"{cid}:{csec}".encode("utf-8")).decode("ascii")
                headers["Authorization"] = f"Basic {b64}"

        body = urllib.parse.urlencode(form).encode("utf-8")
        req = urllib.request.Request(token_url, data=body, headers=headers, method="POST")

        ca_cert = str(self.config.get("ca_cert_file") or "").strip() or None
        ssl_ctx = _build_ssl_context(ca_cert)
        handlers: list[Any] = []
        if self.config.get("bypass_proxy", False):
            handlers.append(urllib.request.ProxyHandler({}))
        if ssl_ctx is not None:
            handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
        opener = urllib.request.build_opener(*handlers)

        try:
            with opener.open(req, timeout=self.timeout_s) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Upstream token endpoint returned HTTP {exc.code}") from None
        except Exception as exc:
            raise RuntimeError(f"Upstream token request failed: {type(exc).__name__}") from None

        if not isinstance(payload, dict):
            raise RuntimeError("Upstream token response was not a JSON object")
        tok_field = str(self.config.get("token_field") or "access_token")
        token = str(payload.get(tok_field) or "").strip()
        if not token:
            raise RuntimeError(f"Upstream token response missing {tok_field!r}")
        exp_at = _normalize_expires_at(payload, token, now_ts)
        return token, exp_at

    def _fetch_token_file(self, now_ts: float) -> tuple[str, float, float]:
        tf_raw = str(self.config.get("token_file") or "").strip()
        if not tf_raw:
            raise ValueError("token-file mode requires 'token_file'")
        tf = os.path.expanduser(tf_raw)
        if not os.path.isfile(tf):
            raise FileNotFoundError(f"Token file not found: {tf}")
        mtime = os.path.getmtime(tf)
        with open(tf, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise RuntimeError("Token file must contain a JSON object")
        tok_field = str(self.config.get("token_field") or "access_token")
        token = str(data.get(tok_field) or "").strip()
        if not token:
            raise RuntimeError(f"Token file missing non-empty {tok_field!r}")
        exp_at = _normalize_expires_at(data, token, now_ts)
        if exp_at <= now_ts:
            raise RuntimeError("Token in token_file is already expired")
        return token, exp_at, mtime

    def _fetch_exec(self, now_ts: float) -> tuple[str, float]:
        cmd = self.config.get("command")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
            raise ValueError("exec mode requires 'command' as a non-empty list of strings")
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            shell=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Token command exited with code {res.returncode}")
        payload = json.loads(res.stdout)
        if not isinstance(payload, dict):
            raise RuntimeError("Token command stdout was not a JSON object")
        tok_field = str(self.config.get("token_field") or "access_token")
        token = str(payload.get(tok_field) or "").strip()
        if not token:
            raise RuntimeError(f"Token command output missing {tok_field!r}")
        exp_at = _normalize_expires_at(payload, token, now_ts)
        return token, exp_at


def make_handler(broker: TokenBroker) -> type[BaseHTTPRequestHandler]:
    class BrokerHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            # Never log request bodies or tokens; keep minimal stderr method/status log.
            sys.stderr.write(f"[oauth-broker] {self.command} {self.path} -> {args[1] if len(args) > 1 else ''}\n")

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.rstrip("/") == "/health":
                self._send_json(200, {"status": "ok", "mode": broker.mode})
                return
            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0].rstrip("/")
            if path != "/token":
                self._send_json(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > 0:
                _ = self.rfile.read(min(length, 65536))
            try:
                tok = broker.get_token()
                self._send_json(200, tok)
            except Exception as exc:
                sys.stderr.write(f"[oauth-broker] token fetch error ({type(exc).__name__})\n")
                self._send_json(502, {"error": "token_broker_error", "error_description": "Upstream token fetch failed"})

    return BrokerHandler


def load_broker_config(path: str) -> dict[str, Any]:
    p = os.path.expanduser(path)
    with open(p, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Broker config must be a JSON object: {p}")
    return data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Loopback-only OAuth2/JWT token broker for Bifrost oauth_key_config.token_url."
    )
    ap.add_argument(
        "--config",
        default=os.environ.get("OAUTH_BROKER_CONFIG", "~/.config/bifrost/oauth-broker.json"),
        help="Path to broker JSON config (default: ~/.config/bifrost/oauth-broker.json).",
    )
    ap.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1).")
    ap.add_argument("--port", type=int, default=8089, help="Loopback bind port (default: 8089).")
    ap.add_argument(
        "--once",
        action="store_true",
        help="Fetch one token and print redacted status JSON (does not print raw token unless --print-token).",
    )
    ap.add_argument(
        "--print-token",
        action="store_true",
        help="With --once, include raw access_token on stdout.",
    )
    args = ap.parse_args(argv)

    if args.host not in _LOOPBACK_HOSTS:
        print(
            f"Error: oauth-token-broker refuses non-loopback bind host {args.host!r} "
            f"(allowed: {', '.join(sorted(_LOOPBACK_HOSTS))}).",
            file=sys.stderr,
        )
        return 2

    try:
        cfg = load_broker_config(args.config)
        broker = TokenBroker(cfg)
    except Exception as exc:
        print(f"Error loading broker config: {exc}", file=sys.stderr)
        return 2

    if args.once:
        try:
            tok = broker.get_token(force_refresh=True)
        except Exception as exc:
            print(f"Error fetching token: {exc}", file=sys.stderr)
            return 1
        out = dict(tok) if args.print_token else {
            "ok": True,
            "mode": broker.mode,
            "token_type": tok["token_type"],
            "expires_in": tok["expires_in"],
        }
        print(json.dumps(out, ensure_ascii=False))
        return 0

    srv = ThreadingHTTPServer((args.host, args.port), make_handler(broker))
    sys.stderr.write(f"[oauth-broker] listening on http://{args.host}:{args.port}/token (mode={broker.mode})\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
