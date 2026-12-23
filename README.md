# bifrost-agent-kit

Configuration templates, client wrappers, a local MCP bridge, and SSOT policy sync for running coding agents (Codex CLI/Desktop, Claude Code, and MCP clients) through a single local [Bifrost](https://github.com/maximhq/bifrost) gateway on Linux.

For session backup, cross-machine restore, and cross-agent handoff, see the companion repository [agent-session-kit](https://github.com/mmkolpakov/agent-session-kit).

## What this does (and does not do)

Does:
- Runs Bifrost as a `systemd --user` service bound to `127.0.0.1:8088` with SQLite config/logs, daily provider budgets, Web UI auth, and loopback `NO_PROXY` wrappers.
- Separates upstream protocols cleanly (OpenAI Responses, OpenAI Chat Completions with `responses: false` translation, Anthropic Messages with `cache_control` breakpoint injection, and local OpenAI-compatible servers).
- Exposes all Bifrost-routed models to any MCP client via a zero-dependency Python `stdio` server (`bifrost-mcp-server`).
- Probes live model availability, streaming+tools support, and reasoning effort levels on demand (`bifrost-probe-models`) instead of relying on static model lists.
- Keeps a single short provider policy file synced across Antigravity, Codex, Claude Code, and MCP (`sync-ai-policy`).

Does not:
- Track a permanent catalogue of models, prices, or provider uptime. Model names, capabilities, and endpoints change over time; discover them dynamically.
- Perform blind mid-thread cross-provider failover on OpenAI Responses (`encrypted_content` and `previous_response_id` are upstream-account scoped).
- Store or manage API keys in Git.

## Architecture

```mermaid
flowchart TD
    subgraph L1["Layer 1 · Transport & Governance"]
        direction LR
        Agent["Any Coding Agent<br/>Codex · Claude Code · OpenCode<br/>DeepSeek Harness · MCP clients"]
        Gateway["Local Bifrost Gateway<br/>127.0.0.1:8088<br/>Protocol Split · Prompt Cache<br/>Daily Budgets · Cooldown Health"]
        Upstream["Upstream Models<br/>Cloud or Local"]
        Agent -->|"one entry point"| Gateway
        Gateway -->|"single governed route"| Upstream
    end

    subgraph L2["Layer 2 · Shared Skills"]
        direction LR
        Lock["skills.lock<br/>pinned skill manifest"]
        Sync["ai-skills-sync"]
        OptIn["Per-User Opt-In<br/>SKILL.md · default: none"]
        Lock --> Sync --> OptIn
    end

    subgraph L3["Layer 3 · Quality Gate & Roles"]
        direction LR
        Roles["roles.json"]
        Resolve["bifrost-resolve-role<br/>*.config.toml"]
        Review["Independent Cross-Family Review<br/>worker != critic != prover"]
        Logs["logs.db<br/>Observability"]
        Roles --> Resolve --> Review
        Review -->|"audit trail"| Logs
    end
```

<details>
<summary>Protocol routes and SSOT policy sync paths</summary>

```text
Codex CLI/Desktop ──(Responses + NO_PROXY)──┐
Claude Code       ──(Anthropic /messages)───┤──► Bifrost (127.0.0.1:8088, systemd)
Antigravity       ──(stdio MCP bridge)──────┘         ├── openai-primary    (/openai/v1/responses)
                                                      ├── anthropic-primary (/anthropic/v1/messages + prompt_cache)
~/.config/bifrost/ai-providers-policy.md (SSOT)       ├── *-chat            (/openai/v1/chat/completions)
  └─ sync-ai-policy ──► Antigravity rule              └── local             (127.0.0.1:8080, 600s, 0 retries)
                    ──► ~/.codex/AGENTS.md
                    ──► ~/.claude/CLAUDE.md
                    ──► bifrost-mcp-server instructions
```

</details>

## Repository layout

```text
bifrost/
  config.template.json      # Generic Bifrost config (env.* placeholders, budgets, auth)
  run-bifrost.sh            # Sources ~/.config/bifrost/providers.d/*.env and enforces NO_PROXY
presets/                    # Vendor-neutral protocol templates + multi-user Agent Skills lockfile/guardrail
examples/
  providers/                # Generic multi-protocol template + 3 gateway examples (see disclaimer)
  policy/                   # Starter SSOT policy template
  roles/                    # Layer 3 abstract role-to-model mapping (scout/worker/critic/auditor/architect/editor/prover)
  evals/                    # Modular Promptfoo YAML templates (5-task smoke, 25-task full, blind-audience, and 3-arm blind-grounding A/B/C)
  recipes/                  # Optional client-side MCP recipes (web/local search, anti-tunnel research workflow)
clients/
  codex/                    # Codex CLI/Desktop preset: config snippet, NO_PROXY wrappers, README
  antigravity/              # mcp_config.json snippet
  claude-code/              # settings.json snippet
scripts/
  bifrost-mcp-server.py     # Stdio MCP server (registered as `bifrost-models`; SSE streaming, thread_id, cache_prefix, role fallback_models, images=[...], list_models, ask_model, compare_models, run_codex_task, bifrost_status)
  bifrost_health.py         # Local cooldown cache (~/.cache/bifrost/health.json) + logs.db passive ingest (CLI: `bifrost-health`, e.g. `bifrost-health clear <prefix>`)
  probe-models.py           # Live probe for Responses/Anthropic, stream+tools, reasoning.effort (+ --save-health; CLI: `bifrost-probe-models`)
  sync-codex-catalog.py     # Provider-agnostic Codex catalog sync (cooldown health, --notify, --restart-app, context scaling; CLI: `bifrost-sync-codex-catalog`)
  sync-roles.py             # Syncs ~/.config/bifrost/roles.json -> Codex ~/.codex/<role>.config.toml (0.178+; --legacy-inline for <0.178) + headless JSON resolver (`bifrost-sync-roles`, `bifrost-resolve-role`)
  roles-bench.py            # Zero-exec static 5-task smoke eval + read-only logs.db role (tagged+inferred) & Top Tools observability report (CLI: `bifrost-roles-bench`)
  ai-skills-sync.py         # Multi-user declarative Agent Skills sync (Codex & Claude Code, shared store + opt-in profiles)
  sync-ai-policy.py         # Atomic SSOT sync + --check drift/secret check
  doctor.py                 # Permissions, service, HTTP, governance, and 7-day cache check
tests/                      # Synthetic unittest suite for health TTL, catalog sync, skills sync, roles, and MCP
systemd/                    # User service + 30m catalog sync timer templates
install.sh                  # Zero-sudo installer to ~/.local/bin and ~/.config/bifrost
```

## Requirements

- Linux with `systemd --user`
- Python 3.10+ (standard library only; no `pip` dependencies)
- Node.js / npm with `@maximhq/bifrost` installed (tested with `@maximhq/bifrost@1.6.3` / `bifrost-http v2.9.2`: `npm i -g @maximhq/bifrost@1.6.3`)

## Quick start

```bash
git clone https://github.com/mmkolpakov/bifrost-agent-kit.git
cd bifrost-agent-kit
./install.sh
```

1. Put provider keys in `~/.config/bifrost/providers.d/<name>.env` (`chmod 600`), e.g.:
   ```bash
   export OPENAI_PRIMARY_API_KEY="replace-me"
   export ANTHROPIC_PRIMARY_API_KEY="replace-me"
   ```
2. Edit `~/.config/bifrost/config.json` using templates from `presets/` (or `examples/providers/`).
3. Start the gateway and verify:
   ```bash
   systemctl --user enable --now bifrost.service
   bifrost-doctor
   ```
4. Probe live capabilities on any configured provider prefix:
   ```bash
   bifrost-probe-models --provider openai-primary --efforts low,medium,high,xhigh,max
   ```
5. Sync the SSOT policy across installed agents:
   ```bash
   $EDITOR ~/.config/bifrost/ai-providers-policy.md
   sync-ai-policy
   sync-ai-policy --check
   ```

## Client wiring

- **Codex CLI / Desktop:** see [clients/codex/README.md](clients/codex/README.md) — merge `clients/codex/config.snippet.toml` into `~/.codex/config.toml`, run `bifrost-sync-codex-catalog` (uses the local cooldown cache `~/.cache/bifrost/health.json` so degraded models auto-recover without static blocklists), and install `clients/codex/wrappers/{codex,chatgpt}` into `~/.local/bin` if your environment sets `HTTP_PROXY`.
- **Antigravity:** merge `clients/antigravity/mcp_config.example.json` into `~/.gemini/config/mcp_config.json` (replace `$HOME` with your absolute home path).
- **Claude Code:** merge `clients/claude-code/settings.example.json` into `~/.claude/settings.json`.
- **Avoiding MCP context bloat without deleting tools:** keep global MCP servers lean (`required = false` + `enabled_tools` allowlists in `~/.codex/config.toml`, project-specific servers in repo `.codex/config.toml`, native Tool Search in Claude Code, and lazy/plugin-scoped servers in Antigravity). For large multi-server catalogs, Bifrost v2.9+ also exposes a native Streamable-HTTP MCP gateway at `/mcp` with Code Mode and per-client `tools_to_execute` filtering.

## Companion tool: session backup and portability

Session pack/restore, redacted Git archives, and cross-agent handoff live in a separate gateway-independent repository: [agent-session-kit](https://github.com/mmkolpakov/agent-session-kit).

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `Direct IP access is not allowed` on `127.0.0.1:8088` | Ambient `HTTP_PROXY` intercepts loopback | Export `NO_PROXY=127.0.0.1,localhost,::1` and `no_proxy=$NO_PROXY` |
| `0%` Anthropic prompt cache in Bifrost logs | Client omits `cache_control` markers | Use `presets/anthropic-cached.json` (`system` + `-1` injection points) |
| `504 request timed out` / `300s` idle-socket drops on long reasoning calls | Gateway timeout too low (`<300s`), non-streaming idle socket, or monolithic `20–50K` input on slow reasoning models | Upgrade to `bifrost-mcp-server >= 1.5.0` (uses SSE `stream: true` by default across Anthropic/Responses/Chat with per-read timeout and partial-output preservation; disable via `BIFROST_MCP_STREAM=0`), set `default_request_timeout_in_seconds: 300`, and chunk heavy reasoning prompts to `5–7K` tokens |
| `499 Request cancelled` at exact `120s` via Codex MCP | Codex CLI default MCP tool timeout (`120s`) cuts off slow reasoning calls | Set `tool_timeout_sec = 300` under `[mcp_servers.bifrost-models]` in `~/.codex/config.toml` |
| Parallel `ask_model` calls timing out at `240–300s` (`499`) | Older single-threaded stdio `bifrost-mcp-server` (`<1.4.4`), or an MCP host that serializes separate `ask_model` calls | Upgrade to `bifrost-mcp-server >= 1.5.0` (`ThreadPoolExecutor` + SSE streaming) and prefer a single `compare_models` call over multiple separate `ask_model` calls when an MCP host serializes tool invocations |
| `400` on `reasoning.effort: "ultra"` | Upstream Responses API max effort is `max` | Probe supported efforts with `bifrost-probe-models --efforts ...` |
| `400 model_protocol_unsupported` on Claude | Claude model sent to an OpenAI provider prefix | Route via an Anthropic provider prefix + optional CEL redirect rule |
| Empty or truncated answer from Anthropic thinking model via MCP | `max_tokens` too small (or direct caller passed a low `budget_tokens` alongside tight `max_tokens`) | Leave `max_tokens` unset (MCP defaults to `24576`, `40960` on `high`/`xhigh`/`max`, or `8192` on `claude-3`/Haiku, and forwards `output_config.effort`) and avoid pairing low `budget_tokens` with tight `max_tokens`; MCP warns on `stop_reason='max_tokens'` |
| Empty or truncated answer from OpenAI Responses / Chat reasoning model | Hidden `reasoning_tokens` exhausted `max_output_tokens` (can happen even on `effort="low"`) | Omit `max_tokens` by default (or pass `>= 16384` / `>= 20480` for heavy `high` proofs); MCP surfaces `status='incomplete'`, `finish_reason='length'`, and `reasoning_tokens` warnings |

## Layer Separation

To avoid mixing plumbing, methodologies, and model churn:
1. **Layer 1 — Gateway & Tools:** Bifrost config, MCP bridge (`bifrost-models` / `bifrost-mcp-server`), cooldown health cache (`~/.config/bifrost/config.json`, `bifrost-sync-codex-catalog`).
2. **Layer 2 — Agent Skills:** Vendor-neutral skills (`SKILL.md`, `skills.lock` via `ai-skills-sync`); skills never reference vendor model IDs.
3. **Layer 3 — Abstract Role Bindings (optional):** `~/.config/bifrost/roles.json` (`schema_version: 1`) maps abstract roles (`scout`, `worker`, `critic`, `auditor`, `architect`, `editor`, `prover`) to current models (keeping distinct families across `worker`, `critic`, and `prover`). Run `bifrost-sync-roles` to generate native Codex `~/.codex/<role>.config.toml` profiles (`codex exec -p worker`, or `--legacy-inline` for Codex `<0.178`), `bifrost-resolve-role <role>` (or stdin JSON) for headless harness/CI scripts (DeepSeek Harness, SuperAgent, OpenCode), and `role=` in `bifrost-mcp-server`. For broader multi-model/role comparisons beyond the built-in 5-task `bifrost-roles-bench` smoke check, run upstream [Promptfoo](https://github.com/promptfoo/promptfoo) directly against local Bifrost (`examples/evals/promptfoo.example.yaml` for a 5-task smoke check, or `examples/evals/full.example.yaml` for the 25-task modular suite — zero Docker required). For isolated `git worktree` multi-agent coding teams (`solo` / `review` / `best` / `plan` with `--check` oracles), `presets/skills/skills.lock.example` also pins the MIT-licensed [`multi-agents`](https://github.com/BichengWang/multi-agents) pack.

## v1.0 Stability, Extension Seams, and Kill-Switch

To survive rapid agent-harness churn without turning into an orchestrator, `v1.0` freezes only thin, harness-agnostic contracts:

- **Frozen v1.0 seams:**
  - `clients/<harness>/` — sole integration point for client-specific snippets and wrappers (keep harness logic out of core scripts).
  - `roles.json` (`schema_version: 1`) + headless `bifrost-resolve-role <role>` JSON output (`schema_version`, `role`, `model`, `family`, `reasoning_effort`, `protocol`, `base_url`; exit `0` / `2`).
  - `skills.lock` (`# schema_version=1` TSV + pinned commit SHA) and `health.json` (`schema_version: 1`).
  - `bifrost-mcp-server` core read/query tools (`list_models`, `ask_model`, `compare_models`, `bifrost_status`).
  - **External deterministic verifier hook (for proof-carrying / CI loops such as Lean or Rattle):** keep verifiers outside this repo; invoke any executable that accepts JSON `{schema_version, candidate, workspace}` and returns `{ok, diagnostics[], artifacts[]}` with exit codes `0` (pass), `1` (fail), `2` (tool error).
- **Upstream kill-switch (explicit retirement triggers):**
  - Retire `bifrost-mcp-server` role routing if upstream Bifrost native MCP absorbs abstract role resolution and per-role `logs.db` reporting.
  - Retire `ai-skills-sync` if `skills.sh` / `openskills` adds read-only multi-user offline store export (`/usr/local/share/ai-skills`).
  - Keep `docx`/`pptx`/GOST/LaTeX/Typst and anti-AI-slop rules strictly out of this repo (install as optional local CLI tools + an opt-in `docs` skill profile).

## Disclaimer and License

This project is not affiliated with OpenAI, Anthropic, Google, the Bifrost maintainers, or any third-party API gateway. Provider names, model names, prices, and availability change over time. Use this tooling only with accounts, keys, and endpoints you are authorized to use under their respective terms of service.

Licensed under the [Apache License 2.0](LICENSE). Retain the [NOTICE](NOTICE) attribution when redistributing or building derivative works.
