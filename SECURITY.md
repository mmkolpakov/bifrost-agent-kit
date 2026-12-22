# Security

## Scope and Threat Model

This repository configures a **loopback-only** gateway (`127.0.0.1:8088`) and local CLI utilities for a single workstation user. It is not designed for multi-tenant exposure on LAN or public interfaces.

## Credential Hygiene

- Store API keys only in `0600` files under `~/.config/bifrost/providers.d/*.env` and `~/.config/bifrost/admin.env`.
- Reference secrets in `config.json` via `"env.<VAR_NAME>"` rather than literal strings.
- Never commit `*.env`, `*.local.*`, `config.db`, `logs.db`, or raw session transcripts to Git.
- Keep `client.disable_content_logging: true` in Bifrost `config.json` unless you explicitly need full prompt/response bodies logged to `logs.db`.

## Local Inference Servers

Local OpenAI-compatible servers (such as `llama-swap`, `llama.cpp`, Ollama, or vLLM on `127.0.0.1:8080`) typically run without authentication and are reachable by any local process under the same host network namespace. Bind them to `127.0.0.1`, not `0.0.0.0`.
