# Codex CLI & Codex Desktop App Preset

This preset connects both **Codex CLI** (`codex`) and **Codex Desktop App** (`chatgpt`) to your local Bifrost gateway (`http://127.0.0.1:8088/openai/v1`) with:

- Dynamic multi-provider model discovery (`bifrost-sync-codex-catalog`)
- Configurable `reasoning.effort` controls (`low` / `medium` / `high` / `xhigh` / `max`)
- Cooldown-based model health (`~/.cache/bifrost/health.json`): degraded models auto-recover, no static blocklists
- Loopback `NO_PROXY` wrappers (`wrappers/codex`, `wrappers/chatgpt`) so corporate/host HTTP proxies never intercept `127.0.0.1:8088`

## Setup

1. Merge [config.snippet.toml](config.snippet.toml) into `~/.codex/config.toml` and replace `$HOME` with your absolute home path in `model_catalog_json`.
2. Generate the dynamic model catalog from your live Bifrost gateway:
   ```bash
   bifrost-sync-codex-catalog
   ```
3. Optional: install the `NO_PROXY` wrappers into `~/.local/bin`:
   ```bash
   install -m 755 clients/codex/wrappers/codex ~/.local/bin/codex
   install -m 755 clients/codex/wrappers/chatgpt ~/.local/bin/chatgpt
   ```
4. **Desktop App live reload (`openai/codex#35129`, `#49930`):** Codex Desktop spawns a background `codex app-server` (`/usr/lib/chatgpt/resources/codex`) that snapshots `model_catalog_json` once at startup into `StaticModelsManager`. Disk edits do not update the open picker until restart.
   - Keep `max_retries: 1` (same provider, short backoff) in Bifrost so transient `503`s are absorbed transparently without restarting Codex (never fail over blindly across providers mid-thread on `wire_api = "responses"`).
   - Enable the 30-minute timer (`systemctl --user enable --now bifrost-sync-catalog.timer`) with `--notify` to get desktop `notify-send` alerts only when a model enters or exits degraded state.
   - When no chat is streaming, refresh the Desktop picker cleanly (stopping both the UI and its `codex app-server` child):
     ```bash
     bifrost-sync-codex-catalog --from-logs --show-all --restart-app
     ```

## Context Window Progress Ring & Canonical Scaling

Each catalog entry emits both `context_window`, `max_context_window` (`>= context_window`), and `effective_context_window_percent = 95`:

- **Full capacity by default:** `context_window == max_context_window` (e.g. `1,000,000` for 1M models). Note that on a 1M window, a 15–20K chat fills only ~2% of the UI progress ring.
- **Canonical 272K default with full 1M unlockable:** pass `--default-context-window 272000` to keep the default ring compact (and guard against >272K pricing tiers) while keeping `max_context_window` at full model capacity so `model_context_window` or UI context scaling can expand up to 1M.
- **Auto-compaction threshold:** set `model_auto_compact_token_limit` in `~/.codex/config.toml` if you want earlier compaction.

## Optional Companion Tools & Multi-User Agent Skills

- **Up-to-date library docs:** uncomment `[mcp_servers.context7]` in `config.snippet.toml` (remote HTTP MCP, zero local process).
- **Browser DevTools inspection:** uncomment `[mcp_servers.chrome-devtools]` (`chrome-devtools-mcp@1.17.0` pinned) for console/network/LCP/heap + screenshots without duplicating Playwright's tool surface alongside Codex's bundled browser plugins.
- **Scientific PDFs (tables/equations/figures):** install the standalone CLI `uv tool install docling --index-strategy unsafe-best-match --extra-index-url https://download.pytorch.org/whl/cpu` so Codex can invoke `docling` directly from the shell.
- **Multi-user shared skills (`ai-skills-sync`):** `./install.sh` seeds `~/.local/share/ai/skills.lock` from `presets/skills/skills.lock.example` (`dev`, `research`, `math`, `shared`). To share one read-only store across Linux users, first sync packs locally (`ai-skills-sync --list`), then export with an explicit binary path (since `sudo` strips `~/.local/bin` from `PATH`) and install the CLI system-wide:
  ```bash
  sudo "$HOME/.local/bin/ai-skills-sync" --offline --lock "$HOME/.local/share/ai/skills.lock" --store "$HOME/.local/share/ai/skills" --export-shared /usr/local/share/ai-skills
  sudo install -m 755 "$HOME/.local/bin/ai-skills-sync" /usr/local/bin/ai-skills-sync
  ```
  Each Linux user then runs `ai-skills-sync --profiles ...` or `--enable <skill>` without `sudo` (default profile `none` = zero forced skills). Optionally append `presets/skills/AGENTS-skills-guardrail.md` below the `sync-ai-policy` block in `~/.codex/AGENTS.md`. Note: third-party skill repositories, `npx -y`, and `uv` packages are external upstream dependencies not audited or endorsed by this repository.
- **Code navigation (optional, zero LSP RAM overhead):** install [`colbymchenry/codegraph`](https://github.com/colbymchenry/codegraph) (`codegraph serve --mcp`), add `.codegraph/` to global `~/.config/git/ignore`, and run `codegraph init` inside large repositories.
- **Abstract role profiles & observability (Layer 3, optional):** edit `~/.config/bifrost/roles.json` (seeded from `examples/roles/roles.example.json`) and run `bifrost-sync-roles` to populate `~/.codex/<role>.config.toml` for Codex `0.178+` (`codex exec -p worker`, `-p critic`, `-p auditor`; pass `--legacy-inline` for older Codex `<0.178`). Inspect per-role latency, errors, truncations, and spend from `logs.db` with `bifrost-roles-bench --report`, or run the static 5-task smoke eval before swapping models (`bifrost-roles-bench --dry-run` / `bifrost-roles-bench --models ...`). Keep distinct families across `worker`, `critic`, and `prover`.
- **Web & local Markdown research (optional client recipes):** see [../../examples/recipes/web-search.md](../../examples/recipes/web-search.md) for client-side MCP snippets (`qmd`, `Tavily`, `Exa`, `SearXNG`) and a filesystem-backed anti-tunnel research workflow.

## Cooldown-Based Model Health

Provider outages (`503`), rate limits (`429`), temporary billing/quota issues (`402`/`403`), and tool incompatibilities (`400`) change over time. Rather than maintaining static blocklists in Git:

- **Committed config** holds only providers, protocols, and env var names.
- **Local cooldown cache** (`~/.cache/bifrost/health.json`) stores per-model probe and log outcomes with bounded exponential backoff (`5m -> 15m -> 60m -> 2h` for transient errors; `30m -> 2h -> 6h -> 12h` for 4xx/billing errors).
- Once a cooldown expires—or a live probe succeeds—the model automatically becomes eligible again.

```bash
# Actively probe a provider and record results into ~/.cache/bifrost/health.json
bifrost-probe-models --provider openai-primary --save-health

# Or passively ingest recent outcomes from Bifrost logs.db while syncing catalog
bifrost-sync-codex-catalog --from-logs

# Show all models (including currently degraded ones with status badges)
bifrost-sync-codex-catalog --show-all

# Clear cooldowns immediately after topping up a provider balance or upstream fix
bifrost-health clear openai-primary/
```

## Local Models (`llama-swap` / `llama.cpp`) Notes

When routing local models through Bifrost (`presets/local-openai.json`):
- Set `default_request_timeout_in_seconds: 600` and `max_retries: 0` so cold GGUF loads (30–45s) are not aborted prematurely.
- Prefer context windows that fit inside VRAM (e.g. `64K–70K` instead of `1M` spill-to-RAM).
- Do not combine `tools` with strict `json_schema` / `response_format` on `llama.cpp` servers that reject both together.
