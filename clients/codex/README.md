# Codex CLI & Codex Desktop App Preset

This preset connects both **Codex CLI** (`codex`) and **Codex Desktop App** (`chatgpt`) to your local Bifrost gateway (`http://127.0.0.1:8088/openai/v1`) with:

- Dynamic multi-provider model discovery (`bifrost-sync-codex-catalog`)
- Configurable reasoning effort pickers (`low` / `medium` / `high` / `xhigh` / `max`)
- Adaptive TTL health filtering (`~/.cache/bifrost/health.json`) — zero permanent model bans or hardcoded billing flags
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
4. **Desktop App reload note:** Codex Desktop reads `bifrost-catalog.json` at startup. After syncing new models, restart the Desktop app once to refresh the model dropdown.

## Adaptive Health Layer (No Permanent Bans)

Provider outages (`503`), rate limits (`429`), temporary billing/quota issues (`402`/`403`), and tool incompatibilities (`400`) change over time. Rather than maintaining static blocklists in Git:

- **Static Git config** defines only providers, protocols, and env var names.
- **Ephemeral local state** (`~/.cache/bifrost/health.json`) stores per-model probe/log health with bounded exponential backoff (`5m -> 15m -> 60m -> 2h` for transient errors; `30m -> 2h -> 6h -> 12h` for 4xx/billing errors).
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
