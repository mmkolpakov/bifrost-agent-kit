# Provider Configuration Examples

This directory contains ready-to-adapt Bifrost provider blocks:

- `multi-protocol-gateway.example.json` — vendor-neutral reference template (`https://api.example.com`).
- `codex-sale.example.json` — 2-way split (OpenAI Responses + Anthropic Messages with prompt caching).
- `quanteex.example.json` — 3-way split (OpenAI Responses + OpenAI Chat Completions with `responses: false` + Anthropic Messages with prompt caching + CEL redirect for `claude-*`).
- `jetapi.example.json` — 2-way split (OpenAI Responses/Chat + Anthropic Messages with prompt caching + CEL redirect for `claude-*`).

## Disclaimer

These examples are user-maintained configuration templates documenting how specific OpenAI- and Anthropic-compatible gateways map onto Bifrost provider blocks.

- They are **not** official integrations, endorsements, or guarantees of uptime, pricing, or model availability.
- Third-party API gateways and aggregators have their own terms of service and upstream restrictions. Use them only with accounts and keys you are authorized to use, at your own risk.
- Model lists, endpoints, and supported capabilities change over time; verify live routes with `bifrost-probe-models` before relying on any template.
- If you fork this repository for strictly vendor-neutral use, keep `presets/` and `multi-protocol-gateway.example.json` and remove the named provider files.
