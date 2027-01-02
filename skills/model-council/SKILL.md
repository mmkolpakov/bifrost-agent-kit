---
name: model-council
description: >-
  Runs independent cross-family Disprover reviews and multi-model quorum checks
  through the configured model-gateway MCP server after deterministic checks
  pass, reusing prompt caches via cache_prefix_files and verifying receipt/v1
  quorum records. Use for post-oracle high-risk PR/diff Disprover gates,
  grounding-pack comparisons, or gateway SLO audits. Not for pre-decision idea
  fan-out (use divergence-sweep) or checks decidable by tests/compilers alone.
---

# Multi-Family Model Council Workflow

Use this skill when running cross-family code/architecture Disprover reviews
after deterministic checks pass, comparing models on a shared grounding pack, or
debugging gateway SLOs.

## Prerequisites & Fail-Closed Degradation

- Requires a configured model-gateway MCP server exposing `compare_models` /
  `ask_model` / `poll_job` (such as `bifrost-models` or an equivalent configured
  gateway MCP).
- If the gateway MCP is unavailable, budget-exhausted, or times out without
  meeting quorum across independent families, report **`DEFER` / `UNVERIFIED`**
  with the exact reason — never bypass MCP via ad-hoc `curl`/`urllib` calls and
  never silently downgrade a failed gate to `PASS`.

## When NOT to use

- Questions decidable by a deterministic oracle alone (compiler, unit/property
  tests, linter, schema validator) before the oracle has run.
- Idea divergence before a design choice — use `divergence-sweep` with cheap
  orthogonal lenses instead of asking a council to "evaluate" one draft.

## Core Procedure

1. **Parallel Cross-Family Disprover (`compare_models`):**
   - Pass abstract `roles` (e.g. `["architect", "auditor", "reviewer"]`) rather
     than hardcoded model slugs so configured fallbacks and family-independence
     checks apply.
   - **Oracle first, Disprover second:** run deterministic tests/builds first,
     then pass raw diffs (`git diff -U15`) or full artifacts — never prose
     summaries — and task Disprovers with a concrete counterexample or
     reproduction (`path:line`).
   - **Secret & PII hygiene:** exclude `.env`, credentials, tokens, and private
     keys from `cache_prefix_files` and prompts before sending context to
     external model providers.
   - **Cache discipline:** share static files across models via
     `cache_prefix_files` + stable `thread_id` (use `cache_ttl: "1h"` only on
     multi-round waves separated by >5 minutes; omit `cache_prefix` on genuine
     one-shot calls).
   - **Fail-closed quorum check:** a gate closes as `PASS` only when
     `quorum_met=true` **and** at least **2 independent model families**
     succeeded, backed by the persisted `receipt/v1` JSONL record (`q_...`), not
     merely unverified prose text. Treat `quorum_met=false`, `INCONCLUSIVE`, or
     single-family fallback results as `DEFER` / `BLOCK`.
2. **Single-Role Call (`ask_model`) & Detached Jobs (`poll_job`):**
   - Omit `max_tokens` by default on reasoning roles; keep client timeout
     generous (`>= 300s` where supported).
   - When a long call detaches and returns `job_id`, call `poll_job(job_id=...)`
     until completion rather than dropping the upstream stream.
3. **Portable Gateway Configuration:**
   - Keep role names and `receipt/v1` consumers decoupled from the underlying
     transport (Bifrost, LiteLLM, OpenRouter, or local vLLM) via the active
     gateway adapter configuration rather than hardcoding provider URLs in
     prompts or repository code.

## Anti-Rationalizations

| Excuse | Why it fails | Required action |
|---|---|---|
| "I'll summarize the diff in prose for the council to save tokens." | Summaries strip the exact bug; reviewers only echo the author's framing. | Pass raw `git diff -U15` or full redacted artifact files via `cache_prefix_files`. |
| "`quorum_met=true` after fallback, even though both responses came from the same model family." | Same-family consensus shares correlated blind spots and fails cross-family independence. | Require >=2 distinct model families or mark `DEFER`. |
| "Gateway MCP timed out or hit budget, so I'll curl the provider directly." | Bypasses budget caps, provenance receipts, and `verifier != actor` audit logs. | Use `poll_job` or report `DEFER` / `UNVERIFIED` through the configured MCP boundary. |
