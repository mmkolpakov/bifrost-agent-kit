# Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `Direct IP access is not allowed` on `127.0.0.1:8088` | Ambient `HTTP_PROXY` intercepts loopback | Export `NO_PROXY=127.0.0.1,localhost,::1` and `no_proxy=$NO_PROXY` |
| `0%` Anthropic prompt cache in Bifrost logs | Client omits `cache_control` markers | Use `presets/anthropic-cached.json` (`system` and `-1` injection points) |
| `504 request timed out` or `300s` idle-socket drops on long reasoning calls | Gateway timeout too low (`<300s`), non-streaming socket idle timeout, or monolithic 20–50K single-shot input | Keep SSE streaming enabled in `bifrost-mcp-server` (default; disable only via `BIFROST_MCP_STREAM=0`), set `default_request_timeout_in_seconds: 300`, and split heavy reasoning inputs into 5–7K token chunks |
| `499 Request cancelled` at exact `120s` via Codex MCP | Codex default MCP tool timeout (`120s`) aborts slow reasoning calls | Set `tool_timeout_sec = 300` under `[mcp_servers.bifrost-models]` in `~/.codex/config.toml` |
| Parallel `ask_model` calls timing out at `240–300s` | MCP host serializes separate tool calls sequentially | Prefer a single `compare_models` call when querying multiple models with the same prompt |
| `400` on `reasoning.effort: "ultra"` | Upstream Responses API max effort is `max` | Probe live supported efforts with `bifrost-probe-models --efforts ...` |
| `400 model_protocol_unsupported` on Claude | Claude model sent to an OpenAI provider prefix | Route via an Anthropic provider prefix plus an optional CEL redirect rule |
| Empty or truncated answer from Anthropic thinking model via MCP | `max_tokens` too tight for extended thinking | Leave `max_tokens` unset (MCP defaults to `24576`, `40960` on `high`/`xhigh`/`max`, or `8192` on Haiku/Claude-3) and watch `stop_reason='max_tokens'` warnings |
| Empty or truncated answer from OpenAI Responses/Chat reasoning model | Hidden `reasoning_tokens` exhausted `max_output_tokens` | Leave `max_tokens` unset by default (or pass `>= 16384` / `>= 20480` on heavy `high` runs); check `status='incomplete'` and `reasoning_tokens` warnings |
| `cache=unwritten` or `cache_r=0` across multi-round Anthropic `editor` turns | `cache_prefix` below model minimum cacheable token threshold, or >5m elapsed between rounds | Keep `cache_prefix` above model cache threshold (`>= 2048–4096` tokens) and pass `cache_ttl="1h"` when review rounds are >5 minutes apart |
| Headless `codex exec -p worker -s workspace-write` loops on `listen(127.0.0.1)` `EPERM` or `WARN codex_mcp_startup` | Sandbox forbids local port binding and global MCP servers boot unnecessarily | Add noisy global servers to `disabled_mcp_servers` in `roles.json` (`bifrost-sync-roles`) and run Playwright / dev servers outside the `workspace-write` sandbox |
| Burst `429` or `502` storms from a provider in `compare_models` | Unbounded concurrent calls to one upstream provider or repeated calls to a failing primary | Tune `BIFROST_PROVIDER_CONCURRENCY` / `BIFROST_PROVIDER_LIMITS` (e.g. `jetapi=3`) and define `fallback_models` in `roles.json` so the runtime circuit breaker fails over after 2 consecutive transient errors |
