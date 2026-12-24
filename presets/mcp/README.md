# Domain MCP Presets

Vendor-neutral, zero-secret MCP presets for keeping capability parity across **Codex CLI**, **Claude Code**, **Qwen Code**, and **Antigravity** without bloating every session's context window.

| Preset | Domain | Servers | Notes |
|---|---|---|---|
| `code-intel` | Code navigation | `codegraph` *(alt: `serena`)* | Semantic call-graph/symbols; do not enable both `codegraph` and `serena` simultaneously |
| `browser-devtools` | Web UI debugging | `chrome-devtools` (`enabled_tools`: 12 core) | Trims 38 raw tools down to 12 core tools to stay below Codex's 100-tool deferred threshold |
| `research-lit` | Docs & web | `context7`, `exa` *(opt: `scholar-mcp`)* | Cross-client doc & fresh-web grounding |
| `lean-math` | Formal proofs | `lean-lsp`, `lean-explore` | Live Lean 4 goal/tactic state + Mathlib search |
| `postgres-ro` | PostgreSQL | `postgres-ro` (`--access-mode=restricted`) | Read-only schema/EXPLAIN/index tuning via `DATABASE_URI` env var |

## Usage

```bash
# List available presets
bifrost-install-clients --mcp-preset list

# Preview wiring a preset into Codex & Claude Code
bifrost-install-clients --client codex,claude-code --mcp-preset code-intel,browser-devtools --dry-run

# Apply idempotently (creates microsecond .bak-* backups, preserves existing OAuth/settings)
bifrost-install-clients --client codex,claude-code --mcp-preset code-intel,browser-devtools

# Live smoke probe of all configured MCP servers (handshake, tools/list, latency, 100-tool budget check)
bifrost-install-clients --client codex,claude-code --check-mcp
```

## Design rules

- **No secrets in presets:** credentials live only in OS keychain / `env_vars` / client OAuth (`codex mcp login`).
- **Parity without bloat:** use `enabled_tools` allowlists (e.g., `browser-devtools`) and keep total active tools well below 100 so Codex does not silently push core MCP tools into deferred `tool_search`.
