# Local Bifrost AI Providers Policy (SSOT)
*Edit `~/.config/bifrost/ai-providers-policy.md`, then run `sync-ai-policy`. Never store secrets here.*

## Evergreen Rules
- Local gateway: `http://127.0.0.1:8088` (OpenAI: `/openai/v1`, Anthropic: `/anthropic`).
- Always bypass system proxy for loopback: `NO_PROXY=127.0.0.1,localhost,::1` (`no_proxy` too).
- Keep one provider per thread on `wire_api = "responses"`; do not blindly fail over mid-thread across different upstream accounts (encrypted reasoning items and `previous_response_id` are provider-scoped).
- Do not assume static model lists or prices. Query live state via `bifrost-models` MCP (`list_models`, `bifrost_status`) or `bifrost-probe-models`.
- Route ad-hoc model/council calls through `bifrost-models` MCP (`ask_model` / `compare_models`) instead of one-off `urllib`/`curl` scripts: omit `max_tokens` by default on reasoning/thinking models, keep client/MCP timeouts `>= 300s` (e.g. `tool_timeout_sec = 300` in Codex), and chunk heavy `>20K` single-shot reasoning inputs to `5–7K` tokens.
- Keep iterative `>5K`-context work in persistent multi-turn sessions rather than repeated cold one-shots so prompt-cache write premiums pay off via cache reads; avoid high-multiplier dedicated/priority SKUs unless explicitly required.
- Session backups live in `~/.local/share/ai-sessions-backup` (`agent-session-kit` / `askit`: `askit backup`, `askit list|search|handoff`).

## Local Routing Notes *(machine-local; update after running `bifrost-probe-models`)*
- `openai-primary`: default route for OpenAI Responses models.
- `anthropic-primary`: Claude models via `/anthropic/v1/messages` with Bifrost prompt caching enabled.
- `local`: offline OpenAI-compatible server on `http://127.0.0.1:8080` (`timeout=600s`, `max_retries=0`).
