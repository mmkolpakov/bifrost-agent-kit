# OpenCode / OpenChamber Client Setup

Point OpenCode (`opencode` v2+) and OpenChamber at your local Bifrost gateway (`127.0.0.1:8088`).

1. Copy [opencode.example.json](opencode.example.json) to `~/.config/opencode/opencode.json`, replace `$HOME` with your absolute home path, and replace the placeholder model slugs with live slugs from `bifrost-probe-models`.
2. Fill each model's `limit` (`context`, `input`, `output`) and `modalities` from OpenCode's live `models.dev` catalog (`~/.cache/opencode/models.json`) rather than using outdated 128K/200K/32K defaults:
   - Keep `input + output <= context` and set `output` high enough for reasoning tokens (typically `128000`–`131072` on frontier reasoning models).
   - Declare `modalities.input` explicitly (`"image"`, `"pdf"` where supported), because custom providers default image support to `false`.
   - Manage long-session truncation through the OpenCode v2 `compaction` block instead of artificially shrinking `limit.context`.
3. Run `sync-ai-policy` so `~/.config/opencode/AGENTS.md` receives your shared provider policy and review guardrail automatically.
4. Ensure loopback traffic bypasses any host proxy (`NO_PROXY=127.0.0.1,localhost,::1`, e.g. in your `openchamber.service` unit) and verify with `opencode debug config` and `bifrost-doctor`.
