# Domain MCP Presets

Vendor-neutral, zero-secret MCP presets for keeping capability parity across **OpenCode / OpenChamber**, **Codex CLI**, **Claude Code**, **Qwen Code**, and **Antigravity** without bloating every session's context window.

| Preset | Domain | Servers | Notes |
|---|---|---|---|
| `code-intel` | Code navigation | `codegraph` *(alt: `serena`)* | Semantic call-graph/symbols; do not enable both `codegraph` and `serena` simultaneously |
| `browser-devtools` | Web UI debugging | `chrome-devtools` (`enabled_tools`: 12 core) | Trims 38 raw tools down to 12 core tools to stay below Codex's 100-tool deferred threshold |
| `research-lit` | Docs & web | `context7`, `exa` *(opt: `scholar-mcp`)* | Cross-client doc & fresh-web grounding |
| `lean-math` | Formal proofs | `lean-lsp`, `lean-explore` | Live Lean 4 goal/tactic state + Mathlib search (leave `enabled: false` by default on non-Lean workspaces) |
| `postgres-ro` | PostgreSQL | `postgres-ro` (`--access-mode=restricted`) | Read-only schema/EXPLAIN/index tuning via `DATABASE_URI` env var |

## Usage

Each `presets/mcp/<name>.json` file is a vendor-neutral declarative server list. Copy the relevant server entries into your client config (`~/.config/opencode/opencode.json`, `~/.codex/config.toml`, `~/.claude.json`, or `~/.gemini/antigravity/mcp_config.json`), or wire them via native `codex mcp add` / `claude mcp add`.

## Design rules

- **No secrets in presets:** credentials live only in OS keychain / `env_vars` / client OAuth (`codex mcp login`).
- **Parity without bloat:** use `enabled_tools` allowlists (e.g., `browser-devtools`) and keep total active tools well below 100 so Codex does not silently push core MCP tools into deferred `tool_search`.
