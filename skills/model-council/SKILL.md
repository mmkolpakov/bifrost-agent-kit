---
name: model-council
description: Query heterogeneous models and abstract roles in parallel through a replaceable gateway (Bifrost, LiteLLM, OpenRouter, vLLM), reuse prompt caches via cache_prefix_files, and emit self-describing receipt/v1 quorum records.
---

# Multi-Family Model Council Workflow

Use this skill when running cross-family code/architecture disprover reviews, comparing models on a shared grounding pack, or debugging gateway SLOs.

## Core Tools (MCP `stdio` or Streamable HTTP)

1. **Parallel Disprover / Council (`compare_models`):**
   - Pass abstract `roles` (e.g. `["architect", "critic"]` or `["architect", "editor"]`) instead of hardcoded model slugs so automatic fallbacks and family independence metrics apply.
   - **Oracle first, Disprover second:** when a deterministic oracle exists (tests, compiler, mutation score, live probe), run the oracle first and use 1–2 strong Disprovers instead of 5 overlapping prose critics.
   - **Cache discipline:** pass shared static files via `cache_prefix_files` + stable `thread_id` (and `cache_ttl: "1h"` on multi-round waves >5m apart). **Avoid** attaching `cache_prefix` to genuinely one-shot unrepeated calls (pays +25% write premium for 0 reads).
   - **Precision tiering:** use `$0`/cheap families for routine exploration, coding, and first-pass verification; reserve expensive frontier roles (`editor`) for bounded high-stakes final censors and architectural arbitration inside configured daily budgets (`BIFROST_MCP_DAILY_BUDGET_USD`; `$0` providers via `BIFROST_MCP_FREE_PROVIDERS` remain exempt).
   - Check the returned header `[quorum: status=... quorum_met=true ... receipt_id=q_... transport=mcp-stdio|mcp-http]`. Never treat `quorum_met=false` (`INCONCLUSIVE`) as `PASS`.
2. **Single-Role Call (`ask_model`) & Detached Jobs (`poll_job`):**
   - Omit `max_tokens` by default on reasoning roles; keep timeout `>= 300s`.
   - When a long `ask_model` or `compare_models` call detaches before the MCP tool deadline and returns a `job_id`, call `poll_job(job_id=...)` to retrieve the result without dropping the upstream stream.
3. **Gateway Swap (`~/.config/agent/gateway.json`):**
   - Switch between Bifrost (`adapter: "bifrost"`), LiteLLM (`adapter: "openai-compatible"`), OpenRouter, or vLLM by editing one config file — no changes to `roles.json` or `receipt/v1` verification.
