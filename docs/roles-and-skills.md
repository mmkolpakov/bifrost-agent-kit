# Roles, Shared Skills, and Evaluation

Everything in this document is optional. You can use the local Bifrost gateway and client presets without configuring roles or shared skills.

## Abstract roles (`roles.json`)

Instead of hardcoding model IDs inside prompts and scripts, `~/.config/bifrost/roles.json` (`schema_version: 1`) maps abstract roles (`scout`, `worker`, `critic`, `auditor`, `architect`, `editor`, `prover`) to current routed models and optional `fallback_models`. Start from [examples/roles/roles.example.json](../examples/roles/roles.example.json).

- **Codex profiles:** run `bifrost-sync-roles` to generate standalone `~/.codex/<role>.config.toml` profiles (`codex exec -p worker`; pass `--legacy-inline` for older Codex builds). Roles may specify `disabled_mcp_servers: [...]` to disable noisy global MCP servers inside headless worker profiles.
- **Headless scripts and CI:** run `bifrost-resolve-role <role>` (or pipe JSON on stdin) to print `{schema_version, role, model, family, reasoning_effort, protocol, base_url}` with exit code `0` on success or `2` on invalid role.
- **MCP calls:** pass `role="critic"` (or any configured role) to `ask_model` in `bifrost-mcp-server`, with automatic per-provider concurrency limiting, bounded runtime circuit-breaker failover through `fallback_models` on transient `429`/`5xx`/timeout errors, and optional `cache_ttl="1h"` for multi-round Anthropic reviews.
- **Observability:** run `bifrost-doctor` (`--slo-hours 24`, `--strict-slo`) for 24h error/499/p95/cache SLO diagnostics and 7-day prompt-cache summaries from `logs.db`.

## Evaluations and external verifiers

- **Promptfoo:** ready-to-run templates against local Bifrost live in [examples/evals/](../examples/evals/) (`promptfoo.example.yaml` 5-task smoke, `full.example.yaml` 25-task suite, `blind-audience.example.yaml`, and `blind-grounding-ab.example.yaml`).
- **Skills & cross-agent setup:** use [agentskills.io](https://agentskills.io) `SKILL.md` skills directly or [caliber (`caliber-labs/ai-setup`)](https://github.com/caliber-labs/ai-setup) for Claude Code / Codex / Cursor / OpenCode config sync (`ai-skills-sync` and `roles-bench` were removed in `v2.0.0`).
- **External deterministic verifier hook:** keep proof or build verifiers outside this repo. Any executable accepting JSON `{schema_version, candidate, workspace}` and returning `{ok, diagnostics[], artifacts[]}` with exit codes `0` (pass), `1` (fail), or `2` (tool error) integrates cleanly.

## Avoiding MCP context bloat

Keep global MCP configs lean instead of deleting tools permanently:
- Codex: set `required = false` and `enabled_tools` allowlists in `~/.codex/config.toml`, and keep project-specific servers in repo `.codex/config.toml`.
- Claude Code: enable native Tool Search (`ENABLE_TOOL_SEARCH=auto` in `clients/claude-code/settings.example.json`).
- Large catalogs: Bifrost also exposes a native Streamable-HTTP MCP gateway at `/mcp` with per-client `tools_to_execute` filtering.
