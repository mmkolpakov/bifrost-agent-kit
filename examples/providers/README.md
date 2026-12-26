# Provider Configuration Examples

Start with the generic templates below, or adapt one of the named multi-protocol gateway examples.

## Generic templates

- `openai-compatible.example.json` — standard OpenAI Responses + Chat Completions provider block.
- `anthropic-compatible.example.json` — standard Anthropic Messages provider block with `cache_control` breakpoint injection.
- `multi-protocol-gateway.example.json` — vendor-neutral reference template (`https://api.example.com`) showing protocol split + CEL redirect.
- `oauth-loopback-broker.example.json` — generic `oauth_key_config` provider backed by `bifrost-oauth-broker` on `http://127.0.0.1:8089/token`.
- `gigachat-public-api.example.json` — official public GigaChat API (`https://api.giga.chat`, Bifrost appends `/v1/*` automatically) via `bifrost-oauth-broker` (`RqUID` header + `expires_at` ms normalization) and Russian Trusted Root CA.

## Named third-party gateway examples

These files document concrete routing topologies for specific OpenAI/Anthropic-compatible gateways:

- `codex-sale.example.json` — 2-way split (OpenAI Responses + Anthropic Messages with prompt caching).
- `quanteex.example.json` — 3-way split (OpenAI Responses + OpenAI Chat Completions with `responses: false` + Anthropic Messages with prompt caching + CEL redirect for `claude-*`).
- `jetapi.example.json` — 2-way split (OpenAI Responses/Chat + Anthropic Messages with prompt caching + CEL redirect for `claude-*`).
- `byesu.example.json` — 3-way split on one `Default (auto)` key with explicit per-adapter `models` allowlists (no `*`) to pin single-group models, avoid broken placeholder ratios, and route `claude-*` to Anthropic Messages with prompt caching.

## Disclaimer

- Named gateway files are user-maintained examples, not official integrations, endorsements, or uptime guarantees.
- Third-party API gateways have their own terms of service and upstream restrictions. Use them only with accounts and keys you are authorized to use.
- Endpoints, models, and capabilities change over time; verify live routes with `bifrost-probe-models` before relying on any template.
