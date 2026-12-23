# Changelog

All notable changes to `bifrost-agent-kit` are documented in this file.

## [1.6.3] - 2026-12-23

- Added GitHub Actions CI matrix across Python 3.10–3.13 (`unittest`, JSON template validation, `bash -n`).
- Added `clients/qwen-code/` preset for Qwen Code CLI (`0.31+`), generic `openai-compatible.example.json` / `anthropic-compatible.example.json` templates alongside existing named gateway examples, and `pyproject.toml`.
- Rewrote `README.md` for clarity, moved optional roles/skills and full troubleshooting tables into `docs/`, added `CHANGELOG.md` and `CONTRIBUTING.md`.
- Updated authorship metadata in `NOTICE` and `pyproject.toml` (Maxim Kolpakov and Fedor Kolpakov) and removed untracked local scratch artifacts.

## [1.6.2] - 2026-12-23

- Preserved provider prefixes for slash-containing model IDs (`provider/org/model`) in `bifrost_health.py`.
- Switched `bifrost-mcp-server.py` truncation check to a structural `| truncated]` footer tag.
- Fixed `--notify` newly-degraded detection in `sync-codex-catalog.py` and added `PRAGMA table_info(logs)` schema guards in `roles-bench.py`.

## [1.6.0] - 2026-12-23

- Enforced strict `roles.json` validation (`Zero Dead JSON`), `extensions` passthrough, and runtime `fallback_models` failover in `bifrost-mcp-server`.
- `1.6.1` tightened regex anchoring (`\A...\Z`) in `sync-roles.py` and raised Promptfoo Anthropic `max_tokens` to `16384`.

## [1.5.0] - 2026-12-23

- Added stateful `thread_id` sessions, `cache_prefix` Anthropic prompt-cache breakpoint pinning, and cold-prefill diagnostics in `bifrost-mcp-server` and `roles-bench`.

## [1.4.0] - 2026-12-23

- Added epistemic role contracts (`execution`, `author_visibility`, `world_grounding`) and 3-arm blind grounding Promptfoo benchmark template.

## [1.3.0] - 2026-12-23

- Added stdlib SSE streaming by default across Anthropic, Responses, and Chat protocols in `bifrost-mcp-server` (`1.3.1`–`1.3.2` added blind consumer persona matrix template and oracle-first routing docs).

## [1.2.0] - 2026-12-22

- Added inferred role and Top Tools observability (`1.2.0`–`1.2.1`), Anthropic `output_config.effort` forwarding (`1.2.2`), concurrent MCP dispatch (`1.2.3`), grounding ratio reporting (`1.2.4`), and Promptfoo evaluation suites (`1.2.5`–`1.2.7`).

## [1.1.0] - 2026-12-22

- Added local image attachment (`images: list[str]`) to `ask_model` and `compare_models` (`1.1.0`) and reasoning truncation warnings (`1.1.1`).

## [1.0.0] - 2026-12-22

- Initial stable release: local Bifrost `systemd --user` setup, protocol presets, stdio MCP bridge, `probe-models`, `sync-codex-catalog`, `sync-roles` / `bifrost-resolve-role`, `ai-skills-sync`, `sync-ai-policy`, and `doctor` (`1.0.1`–`1.0.2` updated Codex `0.178+` standalone profiles and review contracts).
