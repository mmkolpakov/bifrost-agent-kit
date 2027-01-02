# bifrost-agent-kit

Codex, Claude Code, Qwen Code, and MCP clients normally each keep their own model endpoints, proxy rules, and provider settings. `bifrost-agent-kit` puts them behind one local [Bifrost](https://github.com/maximhq/bifrost) gateway on Linux using `systemd --user`, protocol presets, thin client wrappers, a zero-dependency stdio MCP bridge, and one shared policy file. Unofficial companion kit; not affiliated with maximhq.

```mermaid
flowchart LR
    subgraph Clients["Coding agents"]
        C1["Codex CLI / Desktop"]
        C2["Claude Code"]
        C3["Qwen Code / MCP clients"]
    end
    Clients --> GW["Local Bifrost gateway<br/>127.0.0.1:8088"]
    GW --> Up["Cloud or local models"]
    Cfg["Presets & systemd"] -.-> GW
    Pol["Shared policy & roles"] -.-> Clients
```

Solid lines show request traffic. Dashed lines show templates and helpers managed by this repo.

## Scope

Does:
- Runs Bifrost on `127.0.0.1:8088` via `systemd --user` with SQLite logs, daily budgets, and loopback `NO_PROXY` wrappers.
- Separates upstream protocols cleanly (OpenAI Responses, OpenAI Chat Completions, Anthropic Messages with `cache_control` prompt caching, and local servers).
- Bridges all Bifrost-routed models into any MCP client over stdio (`bifrost-mcp-server`) with SSE streaming, stateful `thread_id`, lossless LCP-split `cache_prefix`, async detach-on-deadline (`poll_job`), in-flight singleflight deduplication, image attachments, and optional role-based routing.
- Supports fail-closed rolling-24h budget pauses (`BIFROST_MCP_DAILY_BUDGET_USD`, scoped to this MCP's own `bifrost-mcp/*` calls so other gateway clients cannot pause the council), opt-in observation masking (`BIFROST_MCP_OBSERVATION_MASKING=1`, preserving `cache_prefix` and `system`), and optional JSONL event logs (`BIFROST_MCP_EVENT_LOG`).
- Probes live model availability, streaming+tools, and reasoning effort on demand (`bifrost-probe-models`) and tracks degraded models in a local cooldown cache.
- Syncs one short provider policy file across installed agents (`sync-ai-policy`).

Does not:
- Maintain a static catalogue of models, prices, or uptime. Probe live endpoints instead.
- Perform blind mid-thread cross-provider failover on OpenAI Responses (`encrypted_content` and `previous_response_id` are bound to the upstream account).
- Store API keys in Git.

## Requirements

- Linux with `systemd --user`
- Python 3.10+ (standard library only)
- Node.js with `@maximhq/bifrost` installed (`npm i -g @maximhq/bifrost`)

## Quick start

```bash
git clone https://github.com/mmkolpakov/bifrost-agent-kit.git
cd bifrost-agent-kit
./install.sh
```

1. Put provider keys in `~/.config/bifrost/providers.d/<name>.env` (`chmod 600`):
   ```bash
   export OPENAI_PRIMARY_API_KEY="replace-me"
   export ANTHROPIC_PRIMARY_API_KEY="replace-me"
   ```
2. Build `~/.config/bifrost/config.json` from `presets/` or `examples/providers/` (generic OpenAI/Anthropic templates plus named multi-protocol gateway examples).
3. Start the gateway and run diagnostics:
   ```bash
   systemctl --user enable --now bifrost.service
   bifrost-doctor
   ```
4. Probe live capabilities on a configured provider prefix:
   ```bash
   bifrost-probe-models --provider openai-primary --efforts low,medium,high,xhigh,max
   ```
5. Edit and sync the shared policy file:
   ```bash
   $EDITOR ~/.config/bifrost/ai-providers-policy.md
   sync-ai-policy && sync-ai-policy --check
   ```

## Client wiring

Merge the per-client snippets directly, or use an OSS cross-agent setup tool such as [caliber (`caliber-labs/ai-setup`)](https://github.com/caliber-labs/ai-setup) for hooks/rules:

| Client | Setup |
|---|---|
| Codex CLI / Desktop | Merge [clients/codex/config.snippet.toml](clients/codex/config.snippet.toml), run `bifrost-sync-codex-catalog`, and install `NO_PROXY` wrappers if needed ([clients/codex/README.md](clients/codex/README.md)) |
| Claude Code | Merge [clients/claude-code/settings.example.json](clients/claude-code/settings.example.json) into `~/.claude/settings.json` |
| Qwen Code CLI | Merge [clients/qwen-code/settings.example.json](clients/qwen-code/settings.example.json) into `~/.qwen/settings.json` ([clients/qwen-code/README.md](clients/qwen-code/README.md)) |
| OpenCode / OpenChamber | Adapt [clients/opencode/opencode.example.json](clients/opencode/opencode.example.json) into `~/.config/opencode/opencode.json` and run `sync-ai-policy` for global `~/.config/opencode/AGENTS.md` ([clients/opencode/README.md](clients/opencode/README.md)). Lead sessions can start from [presets/openchamber/lead-brief.md](presets/openchamber/lead-brief.md) — a durable charter template with a mandatory `verify:` gate before `squad.accept` |
| Antigravity / MCP clients | Merge [clients/antigravity/mcp_config.example.json](clients/antigravity/mcp_config.example.json) and replace `$HOME` with your absolute home path |

## Repository layout

| Path | Purpose |
|---|---|
| `bifrost/` | Gateway config template and `NO_PROXY` launcher script |
| `presets/` | Vendor-neutral protocol templates, domain MCP presets (`presets/mcp/`), review guardrail preset, and the OpenChamber Lead charter template (`presets/openchamber/lead-brief.md`) |
| `examples/` | Generic and named provider templates, replaceable gateway configs (`examples/gateways/`), workstation policy profile, starter policy, `roles.json`, Promptfoo evals, and MCP/sleep-loop recipes (`examples/recipes/sleep-loop-worker.sh`) |
| `skills/` | Portable `agentskills.io` skills (`model-council`, `divergence-sweep`, `prior-art-and-fail-closed`) for cross-family Disprover reviews, cheap option fan-out, permissive prior-art reuse, and fail-closed degradation |
| `clients/` | Per-client configuration snippets and wrappers (`codex`, `claude-code`, `qwen-code`, `opencode`, `antigravity`) |
| `scripts/` | Stdlib Python tools (`bifrost-mcp-server`, `bifrost-mcp-http`, `oauth-token-broker`, `probe-models`, `bifrost_health`, `bifrost_profiles`, `sync-codex-catalog`, `sync-roles`, `sync-ai-policy`, `doctor`) |
| `systemd/` | User service and catalog sync timer templates |
| `tests/` | Synthetic unittest suite (`python3 -W error -m unittest`) |

## Replaceable gateway & workstation policy composition

`bifrost-mcp-server` defaults to local Bifrost (`http://127.0.0.1:8088`), but the proxy layer is data-driven and swappable without code changes via `~/.config/agent/gateway.json` (`AGENT_GATEWAY_CONFIG` or `GATEWAY_ADAPTER` / `GATEWAY_BASE_URL` / `GATEWAY_API_KEY`):

- `examples/gateways/bifrost.gateway.json` — default local Bifrost gateway
- `examples/gateways/litellm.gateway.json` — `openai-compatible` adapter for LiteLLM Proxy (or local vLLM)
- `examples/gateways/openrouter.gateway.json` — `openai-compatible` adapter for OpenRouter
- `examples/gateways/openai-bridge.gateway.json` — loopback `openai-compatible` adapter (with optional `ca_cert_file`) for restricted environments running a local bridge instead of the Bifrost binary
- `examples/gateways/workstation.example.json` — `~/.config/agent/workstation.json` profile consumed by `sync-ai-policy` to compose your `policy_ssot` plus any external `guardrail_fragments` (such as `agent-evidence-kit`'s `AGENTS.fragment.md`) across all detected clients in one command

Relocatable installs are supported via `./install.sh --prefix /path/to/prefix` (or `PREFIX` / `BIFROST_BIN_DIR` / `AGENT_BIN_DIR`). For upstream APIs requiring custom OAuth headers (such as per-request `RqUID` UUIDs on the public GigaChat API) or locally refreshed short-lived JWT files, run `bifrost-oauth-broker --config <broker.json>` on `127.0.0.1:8089` and point Bifrost `oauth_key_config.token_url` to `http://127.0.0.1:8089/token` (see `examples/providers/oauth-loopback-broker.example.json` and `examples/providers/gigachat-public-api.example.json`).

## Documentation and companion repos

- [docs/roles-and-skills.md](docs/roles-and-skills.md) — optional abstract roles (`roles.json`), multi-user skills sync, Promptfoo evals, and headless role resolution
- [docs/troubleshooting.md](docs/troubleshooting.md) — common proxy, prompt-cache, timeout, and thinking-budget fixes
- [examples/providers/README.md](examples/providers/README.md) — provider templates and third-party gateway disclaimer
- [SECURITY.md](SECURITY.md), [CHANGELOG.md](CHANGELOG.md), and [CONTRIBUTING.md](CONTRIBUTING.md)
- Companion projects & adopted OSS tools: [agent-evidence-kit](https://github.com/mmkolpakov/agent-evidence-kit) (offline evidence & `receipt/v1` verifier), [agent-session-kit](https://github.com/mmkolpakov/agent-session-kit) (session backup, restore, handoff, and L3 conversion), [caliber (`caliber-labs/ai-setup`)](https://github.com/caliber-labs/ai-setup) (cross-agent skills/hooks setup), [agentsview](https://github.com/wesm/agentsview) (session analytics UI), [headroom](https://github.com/chopratejas/headroom) (context compression proxy), and [cc-safety-net](https://github.com/kenryu42/cc-safety-net) (destructive command guard). All compose via plain files and JSON schemas.

## Tests

```bash
python3 -W error -m unittest discover -s tests -v
```

## Disclaimer and license

Not affiliated with OpenAI, Anthropic, Google, the Bifrost maintainers, or any third-party API gateway. Use these tools only with accounts, keys, and endpoints you are authorized to use under their terms of service.

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
