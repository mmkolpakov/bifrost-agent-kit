# Multi-Protocol Provider Configuration Examples

These vendor-neutral templates show how to map an OpenAI- and Anthropic-compatible API gateway onto separate Bifrost provider prefixes with distinct protocol settings, prompt caching, and CEL routing rules.

Replace `https://api.example.com` and `env.GATEWAY_API_KEY` with your own authorized endpoint and environment variable, then test live routes with `bifrost-probe-models`.
