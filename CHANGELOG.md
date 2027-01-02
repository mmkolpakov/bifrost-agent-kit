# Changelog

All notable changes to `bifrost-agent-kit` are documented in this file.

## [2.5.6] - 2027-01-02

### Added
- **`prior-art-and-fail-closed` skill (`skills/prior-art-and-fail-closed/SKILL.md`):** enforces `WRAP_THIN` vs `KEEP_CUSTOM` prior-art reuse with outbound-compatible SPDX checks (including dual-license election, `CC0-1.0`/`Unlicense`, and fail-closed rejection of `UNKNOWN`/copyleft/NC licenses), fail-closed secret/config validation (rejecting empty, whitespace, `${VAR}`, and placeholder secrets), and honest degradation (`abstain`/`null` instead of hash/regex/in-memory theater), with an anti-rationalization table.

### Changed
- **Hardened `model-council` skill (`skills/model-council/SKILL.md`):** added router exclusion rules in YAML frontmatter, MCP prerequisites and fail-closed degradation (`DEFER`/`UNVERIFIED`), `>=2` independent model-family quorum enforcement backed by persisted `receipt/v1` records, secret/PII exclusion before `cache_prefix_files`, and an anti-rationalization table.
- **OpenChamber Lead brief template (`presets/openchamber/lead-brief.md`):** switched default `reviewer` guidance from costly `claude-fable-5-2` to `byesu-anthropic/claude-opus-5-6` in an isolated subagent/`thread_id` sharing warm `cache_prefix_files` (`$0.002/1M` cache read) without polluting author scope.
- Added contract tests for all bundled skills in `tests/test_templates.py` and updated `README.md`.

## [2.5.5] - 2027-01-02

### Fixed
- **Timezone-safe SQLite timestamp filtering (`bifrost-mcp-server.py`, `bifrost_health.py`, `bifrost_profiles.py`, `doctor.py`):** normalized `timestamp` comparisons through SQLite `datetime(...)` so ISO-8601 timestamps carrying UTC offsets (e.g. `+03:00`) are accurately windowed instead of compared lexicographically.
- **Loopback-only HTTP MCP bind guard (`scripts/bifrost-mcp-http.py`):** `build_fastmcp_server` and `main` now reject non-loopback `--host` values (allowing only `127.0.0.1`, `::1`, `localhost`) with exit code `2`.
- **Degraded model detection in catalog sync (`scripts/sync-codex-catalog.py`):** `_active_degraded` now reads per-slug records from `store["entries"]` with a consistent `now_ts`, fixing degraded/recovery notifications.
- **Principles-only Guardrail §7 & fail-closed Disprover fallback (`presets/skills/AGENTS-skills-guardrail.md`):** aligned §7 with §1 policy layering and required fail-closed cross-family fallback or `DEFER` when the primary Disprover is unavailable.
- **Metadata & git hygiene:** synced `pyproject.toml` and `SERVER_VERSION` to `2.5.5` and ignored local `.ai/` workspace state.

### Rollup since v2.5.0 (`2.5.1` – `2.5.4`)
- Capability routing tags in health/catalog tooling (`2.5.1`).
- OpenChamber Lead brief template with mandatory verifier gate and `bifrost-profiles` (`logs.db` latency/cache/error profiler) (`2.5.2`).
- `divergence-sweep` skill and Guardrail §6 cheap multi-model fan-out (`2.5.3`).
- Guardrail §7 Anti-Slop Execution Discipline (1 author, raw artifacts down, test-tamper checks, independent Disprover) (`2.5.4`).

## [2.5.4] - 2026-12-31

### Added
- **Guardrail §7 "Anti-Slop Execution Discipline (1 Author, Raw Artifacts Down, Honest Checks)"** in `presets/skills/AGENTS-skills-guardrail.md`: one author per cohesive feature/UI, summaries UP only / raw artifacts DOWN (no telephone-game briefs), offline `agent-roast` test-tampering check, UI skills (`layout-composition`, `react-state-and-effects`, `deslopping`) + `1440`/`390` screenshot gate, and targeted independent Disprover (`reviewer` role).
- **Lead brief template** updated with the streamlined 1-author / raw-artifacts-down / `agent-roast` / `claude-fable-5-2` Disprover rules and ≤`$6.60/day` paid budget guidance; covered by `tests/test_templates.py`.

## [2.5.3] - 2026-12-31

### Added
- **`divergence-sweep` skill (`skills/divergence-sweep/SKILL.md`):** cheap wide fan-out of several heterogeneous cheap models over orthogonal lenses before committing to a design/layout/architecture/API/copy/strategy decision (or after a rejected acceptance) — dedupe, verify references, independent ranking, and record in `lead.decisions`.
- **Guardrail §6 "Divergence Before Commitment (cheap sweep)"** in `presets/skills/AGENTS-skills-guardrail.md` (propagated to all clients by `sync-ai-policy`).
- **Lead brief template** gains a `## Divergence sweep (перед решением)` section.

## [2.5.2] - 2026-12-31

### Added
- **OpenChamber Lead brief template (`presets/openchamber/lead-brief.md`):** reusable Russian charter for durable Lead sessions with a mandatory `## Verifier gate (обязательно)` section — every worker task carries `verify: <shell-команда>`, `squad.accept` requires a fresh exit-0 or `aek verify` FRESH+PASS result, missing/UNVERIFIED/STALE/FAIL goes to `squad.rework`.
- **Observed model profiles (`scripts/bifrost_profiles.py`, `bifrost-profiles`):** read-only aggregation of Bifrost `logs.db` into per-(provider, model) `requests`, `success_rate`, `latency_p50_ms`, `latency_p95_ms`, `cache_hit_ratio`, and `errors`, written atomically to `~/.cache/bifrost/profiles.json` (`--hours`, `--logs-db`, `--out`, `--json`).

### Changed
- `install.sh` now installs `bifrost_profiles.py` / `bifrost-profiles`; README documents the Lead brief template and profiles tool.
- `SERVER_VERSION = "2.5.2"`.

## [2.5.0] - 2026-12-31

### Added
- **OpenChamber Antigravity quota extension (`extensions/openchamber-antigravity-quota/`):** read-only host service + panel contributing a `quota` provider from `opencode-antigravity-auth` `cachedQuota` (zero secrets, zero deps), plus a `bifrost-doctor` quota readout.
- **MCP presets** for `build123d` and `computer-use-linux`, and provider examples with cost metadata (`byesu`, `codex-sale`).

### Changed
- **Skills guardrail (`presets/skills/AGENTS-skills-guardrail.md`):** replaced numeric/tool-list heuristics with principles-only proportionate verification, risk-adaptive routing, release-train rule, standard verification tools, and the no-OS-lock rule.
- **OpenCode template (`clients/opencode/opencode.example.json`):** specialist agents marked `mode: "subagent"`, `jetapi/kimi-k3.1-pro` cost metadata, and the `mcp` section migrated to the OpenCode v2 `mcp.servers.<name>` shape (`disabled` flag; the flat `mcp.<name>` form is deprecated upstream).
- **`BIFROST_MCP_DAILY_BUDGET_USD` now counts only MCP-originated spend** (`logs.user_agent LIKE 'bifrost-mcp/%'`), so unrelated gateway traffic (OpenChamber/Lead sessions) cannot pause the council; gateway-wide caps stay in Bifrost `governance_budgets`. Legacy `logs` tables without `user_agent` still count all rows. `$0`-quota/local providers remain exempt (`BIFROST_MCP_FREE_PROVIDERS`), enforced per candidate (including paid fallbacks).
- **`bifrost_status`:** MCP-vs-session cache stats are reported separately.

### Fixed
- **Closed SQLite connections** in `doctor.py`, `bifrost-mcp-server.py` (`bifrost_status`), and tests (`with sqlite3.connect(...)` only commits, it does not close) — no `ResourceWarning` under Python 3.14.
- **Quota extension test (`tests/test_antigravity_quota.py`):** skipped when `node` is not on `PATH` (instead of `FileNotFoundError`), 15 s readiness deadline that fails fast with exit code + stderr, subprocess pipes closed, environment inherited (mise shims keep working).

## [2.4.1] - 2026-12-29

### Changed
- **OpenCode / OpenChamber template & MCP preset parity:**
  - Added the `bifrost-openai-responses` (`@ai-sdk/openai`) provider block to `clients/opencode/opencode.example.json` so GPT models use native OpenAI Responses API alongside `bifrost-anthropic` and `bifrost-openai`.
  - Updated `presets/mcp/README.md` to cover OpenCode (`~/.config/opencode/opencode.json`) and on-demand toggling for domain MCP servers (e.g. `lean-math`).

## [2.4.0] - 2026-12-29

### Changed
- **Eliminated model-era hardcoding & self-blocking limits:**
  - Raised `MAX_MAX_TOKENS` from `131072` to `1_048_576` in `scripts/bifrost-mcp-server.py` (`SERVER_VERSION = "2.4.0"`) and `scripts/sync-roles.py` so high-output frontier models (`262K`–`524K+`) are never rejected.
  - Restricted Anthropic 8K/no-effort legacy cap in `bifrost-mcp-server.py` strictly to `claude-3` (no longer caps future Haiku 4.5 / 5.x models).
  - Updated `scripts/sync-codex-catalog.py` to enrich context windows, input modalities, and reasoning support from an optional local `models.dev` JSON (`--models-dev-json`, auto-checking `~/.cache/opencode/models.json` and `~/.cache/models.dev/api.json` offline) with version-agnostic family fallbacks (`gpt-`, `qwen`, `deepseek-`, `minimax-`, `glm-` instead of pinned generation numbers).
- **Native Bifrost server-side failover template:** added a disabled-by-default stateless Anthropic `routing_rules` `fallbacks` example in `examples/providers/multi-protocol-gateway.example.json`.

## [2.3.2] - 2026-12-29

### Added
- **OpenCode / OpenChamber policy sync (`scripts/sync-ai-policy.py`):** `_optional_client_md_targets()` now syncs the SSOT policy and skills guardrail into `$XDG_CONFIG_HOME/opencode/AGENTS.md` (`~/.config/opencode/AGENTS.md`) whenever the OpenCode config directory exists.
- **OpenCode v2 client template (`clients/opencode/`):** added vendor-neutral `opencode.example.json` (OpenCode v2 `compaction`, full `limit.{context,input,output}`, explicit `modalities`, `bifrost-models` MCP) and concise setup notes in `clients/opencode/README.md`.

## [2.3.1] - 2026-12-29

### Added
- **Actionable workstation diagnostics in `bifrost-doctor` (`scripts/doctor.py`):**
  - `check_codex_config` (aliased as `check_codex_wire_compatibility`) now also warns when `model_catalog_json` points to a missing file (before the Anthropic model early-return and in the Python 3.10 fallback).
  - `check_client_gateway_configs` validates `~/.claude/settings.json` (strict JSON) and `~/.config/opencode/opencode.json` (JSONC-tolerant) loopback gateway URLs, probing explicit loopback ports (`0.5s` timeout, max 4 probes) and flagging missing `NO_PROXY` entries when proxy env vars are active.
  - `check_recent_auth_billing_errors` inspects Bifrost `logs.db` (`PRAGMA table_info(logs)` guarded) for HTTP `401`/`402`/`403` errors in the last 24h even below SLO `min_samples`, surfacing dead keys or exhausted balances immediately.

## [2.3.0] - 2026-12-29

### Removed
- **Deprecated `run_codex_task` MCP tool (`bifrost-mcp-server.py`, `SERVER_VERSION = "2.3.0"`):** removed the `run_codex_task` tool definition, handler, `CODEX_BIN`/`CODEX_DIR` helpers, and `subprocess`/`shutil` imports (deprecated since `v1.12.0`). `bifrost-mcp-server` no longer spawns external processes; invoke native harness subagents or `codex exec` directly.

### Changed
- **Install & docs hygiene:** removed the outdated `@maximhq/bifrost@1.6.3` version pin from `install.sh`, documented `poll_job` in `skills/model-council/SKILL.md`, added the Codex `wire_api = "responses"` troubleshooting entry, and aligned `CONTRIBUTING.md`.

## [2.2.4] - 2026-12-29

### Fixed
- **Python 3.10 fallback in `scripts/doctor.py`:** `check_codex_wire_compatibility` now parses `[model_providers.<name>].wire_api` in its stdlib-only Python 3.10 fallback (`_parse_codex_wire_fallback`), matching Python 3.11+ `tomllib` behavior across all CI matrix versions (3.10–3.13).

## [2.2.3] - 2026-12-29

- **PEP 621 packaging fix (`pyproject.toml`):** removed invalid `url` key from `project.authors` so `uv tool install` / `pip install` builds cleanly with modern `setuptools`.
- **Hardened Codex catalog filter & doctor diagnostics (`scripts/sync-codex-catalog.py`, `scripts/doctor.py`):**
  - `_is_responses_wire_incompatible` now catches nested Anthropic slugs (e.g. `gw/anthropic/claude-opus-5-6`) and `sync-codex-catalog` prints `skipped_incompatible_wire` in its summary.
  - `check_provider_reachability` guards malformed ports (`ValueError`) and non-dict `network_config` instead of crashing `bifrost-doctor`.
  - `check_codex_wire_compatibility` now parses TOML via stdlib `tomllib` (avoiding cross-table regex false positives and catching Codex's default omitted `wire_api="responses"`).

## [2.2.2] - 2026-12-28

- **Prevent Codex CLI `max_output_tokens` failures (`scripts/sync-codex-catalog.py`):** filter out Anthropic/Claude models by default (`_is_responses_wire_incompatible`) when generating `~/.codex/bifrost-catalog.json` because Codex CLI uses `wire_api="responses"` (pass `--include-anthropic` to opt in explicitly).
- **Diagnostics for dead loopback providers & Codex wire mismatches (`scripts/doctor.py`):** `bifrost-doctor` now probes configured loopback provider `base_url` entries (e.g. dead `127.0.0.1:8080`) and warns if `~/.codex/config.toml` routes an Anthropic/Claude model through `wire_api="responses"`.

## [2.2.1] - 2026-12-27

- **Eliminate `diverged@char=50` cache misses on `cache_prefix_files` (`scripts/bifrost-mcp-server.py`):**
  - `_load_cache_prefix_files` now sorts files stability-first (`(mtime_minute_bucket, -size, path)`) so immutable specs/grounding docs always precede recently edited files.
  - `_split_anthropic_cache_prefix` now places a proactive Call-1 `cache_control` breakpoint before the newest/last `=== FILE: ... ===` section when `cache_prefix_files` has multiple files, so even Call #2 hits `cache_read` immediately on all stable files.
- **Prevent legacy `timeout_s=300` echoes from capping detached jobs:** removed `"default": 300` from `ask_model`/`compare_models` schema and upgrade echoed `timeout_s=300` to the role/background budget when `detach_after_s > 0` (explicit shorter timeouts `< 300` remain strictly honored).
- **Guardrail preset update (`presets/skills/AGENTS-skills-guardrail.md`):** codified the 1-Day Rule boundary, Code-Diet & Business-Drift Gate (net LOC delta + public-leak grep), and Objective Domain Oracles for perceptual/scientific tasks (FAD/CLAP/Audiobox Aesthetics, numeric oracles, rendered visual audits).

## [2.2.0] - 2026-12-26

- **Lossless async detach-on-deadline (`poll_job` tool + `detach_after_s`, `scripts/bifrost-mcp-server.py`, `scripts/bifrost-mcp-http.py`):**
  - Long-running `ask_model` and `compare_models` calls that exceed `detach_after_s` (default `230s` via `BIFROST_MCP_DETACH_AFTER_S`, safely under 300s MCP host deadlines; `0` disables) now detach seamlessly into a background thread (with upstream timeout extended to `BIFROST_MCP_BG_TIMEOUT_S`, default `600s`) instead of dropping the socket (`499`) and discarding minutes of reasoning/thinking.
  - Added `poll_job(job_id, wait_s=220)` (and `poll_job(job_id="list")`) to collect the full lossless response and quorum receipt once ready.
- **Lossless LCP prompt-cache splitting for Anthropic (`_split_anthropic_cache_prefix`):**
  - Tracks recent `cache_prefix` values per model in a bounded in-memory LRU and automatically splits a mutated tail at the line-aligned Longest Common Prefix boundary (`>= 4096` chars), keeping byte-identical input tokens while preserving hot `cache_read` on the unchanged prefix and emitting `[cache-lcp: ...]` / `[cache-drift: diverged@char=...]` diagnostics.
- **In-flight singleflight deduplication (`_singleflight_call`):**
  - Coalesces concurrent identical stateless calls (opt-out via `BIFROST_MCP_SINGLEFLIGHT=0`) into one upstream request without altering outputs.

## [2.1.1] - 2026-12-26

- **Bifrost spend-delta worker wrapper (`examples/recipes/sleep-loop-worker.sh`):** added a thin, zero-coupling POSIX/Python wrapper that snapshots read-only `SUM(cost)` from `BIFROST_LOGS_DB` before and after any CLI worker invocation (e.g. `codex exec`), writes the exact USD delta atomically to `$TASK_SPEND_FILE` (or `$ASKIT_TASK_SPEND_FILE`), and preserves the worker's exact exit code.

## [2.1.0] - 2026-12-26

- **Sleep-safe MCP cost & context guards (`scripts/bifrost-mcp-server.py`):**
  - Added `StreamDeadlineError` so post-prefill wall-clock timeouts (after SSE `message_start`/`thinking_delta`) do not cascade-retry across fallback providers and burn duplicate cold `Cache Write` charges.
  - Added `BudgetExceededError` hard 100% rolling-24h budget pause (`BIFROST_MCP_DAILY_BUDGET_USD` queried read-only against local `logs.db`; never triggers fallback).
  - Added opt-in JetBrains Observation Masking (`BIFROST_MCP_OBSERVATION_MASKING=1`, `BIFROST_MCP_MASK_KEEP_TURNS`, `BIFROST_MCP_MASK_MIN_CHARS`) for older bulky user observations in stateful `thread_id` sessions while preserving `cache_prefix` and `system` byte-identically.
  - Added opt-in append-only JSONL event log (`BIFROST_MCP_EVENT_LOG`).
- **Byesu single-key allowlist example (`examples/providers/byesu.example.json`):** added verified 3-way protocol split template (`byesu`, `byesu-chat`, `byesu-anthropic`) with explicit per-adapter model allowlists and CEL redirect.

## [2.0.0] - 2026-12-26

- **Breaking — anti-NIH trim (−2,200+ LOC of commodity wrappers):** removed duplicated client wiring, custom benchmark, and skill-sync engines so `bifrost-agent-kit` stays laser-focused on the local gateway, OAuth loopback broker, model-council MCP, Codex catalog/roles sync, and diagnostics:
  - Removed `scripts/install-clients.py` and `presets/clients.json` (merge snippets in `clients/` directly or adopt `caliber-labs/ai-setup`).
  - Removed `scripts/roles-bench.py` (use Promptfoo templates in `examples/evals/` and `bifrost-doctor` SLO diagnostics).
  - Removed `scripts/ai-skills-sync.py` and `presets/skills/skills.lock.example` (use `agentskills.io` / `caliber-labs/ai-setup`).
- **Prior-Art Funnel Gate (`presets/skills/AGENTS-skills-guardrail.md`):** replaced legacy `skills.lock` rule with a tiered Buy/Adopt-vs-Build gate (`≤10` fast-track for `150–1000 LOC`, full `50–300` funnel only for new layers/`>1000 LOC`, maintenance/CI/deps adoptability filter, pain-driven refresh only).
- **Retained unique core:** `bifrost-mcp-server.py`, `bifrost-mcp-http.py`, `oauth-token-broker.py`, `bifrost_health.py`, `probe-models.py`, `doctor.py`, `sync-codex-catalog.py`, `sync-roles.py`, and compact `sync-ai-policy.py` (cross-client SSOT sync including Antigravity `~/.gemini/config/rules/`).

## [1.14.1] - 2026-12-25

- **Live Bifrost v2.9.2 E2E fixes for OAuth & public GigaChat API templates (`examples/providers/gigachat-public-api.example.json`, `examples/providers/oauth-loopback-broker.example.json`):**
  - Updated official public GigaChat API `base_url` from retired `gigachat.devices.sberbank.ru/api/v1` to `https://api.giga.chat` (and `https://api.vendor.example` in the generic template) — without a trailing `/v1`, because Bifrost automatically appends `/v1/models` and `/v1/chat/completions` for `base_provider_type: "openai"` (trailing `/v1` caused upstream `/v1/v1/*` 404s in live testing).
  - Removed the non-existent `use_oauth` key field (Bifrost enables OAuth directly from `oauth_key_config`).

## [1.14.0] - 2026-12-25

- **Standard Unix `PREFIX` / `BIN_DIR` portability (`install.sh`, `install-clients.py`, `doctor.py`, `sync-codex-catalog.py`, `bifrost-mcp-server.py`):** added `--prefix DIR` plus `BIFROST_PREFIX` / `PREFIX` / `BIFROST_BIN_DIR` / `AGENT_BIN_DIR` resolution across the installer and all helper scripts (removing hardcoded `~/.local/bin` assumptions for restricted/relocatable workspaces).
- **Stdlib loopback OAuth2/JWT token broker (`scripts/oauth-token-broker.py`, installed as `bifrost-oauth-broker`):** binds strictly to loopback (`127.0.0.1` / `localhost` / `::1`) for Bifrost `oauth_key_config.token_url`, supporting `oauth-client` (with per-request UUID header like `RqUID`, custom `ca_cert_file`, and `expires_at` ms/s normalization), `token-file` (with stdlib JWT `exp` decoding), and `exec` modes without logging credentials.
- **Gateway custom CA & bridge templates:** added optional `ca_cert_file` (`GATEWAY_CA_CERT_FILE` or `gateway.json`) TLS trust support in `bifrost-mcp-server.py`, plus `examples/providers/oauth-loopback-broker.example.json`, `examples/providers/gigachat-public-api.example.json`, and `examples/gateways/openai-bridge.gateway.json`.
- **Generic Codex catalog sync upgrades (`scripts/sync-codex-catalog.py`):** added `capabilities.modalities` fallback, `--effective-context-percent`, dynamic `--auto-compact-token-limit 0` (`min(85% cw, cw - 33000)`), and opt-in `--tool-mode` / `--experimental-supported-tools` flags (default neutral).

## [1.13.1] - 2026-12-25

- **Avoid wasted `+25%` 5m Anthropic cache-write surcharge on stateless one-shots (`bifrost-mcp-server.py`):** `auto_cache_sys` now enables automatic `cache_control` on large `system` blocks only inside stateful `thread_id` sessions (`enable_turn_cache=True`, or opt-in `BIFROST_STATELESS_AUTO_CACHE=1`), preventing unread 5-minute cache writes on one-shot calls while preserving explicit `cache_prefix`/`cache_prefix_files` caching.

## [1.13.0] - 2026-12-25

- **Replaceable gateway adapter (`GATEWAY_ADAPTER` / `~/.config/agent/gateway.json`):** decoupled `bifrost-mcp-server.py` from Bifrost-only routes and SQLite databases (`adapter=bifrost` default, or `openai-compatible` / `anthropic-compatible` with `GATEWAY_BASE_URL` + `GATEWAY_API_KEY`). Swapping Bifrost for LiteLLM, OpenRouter, or vLLM now requires editing one gateway JSON file while preserving `roles.json`, `compare_models`, `cache_prefix_files`, and `receipt/v1` emission to `$AGENT_RECEIPTS_DIR`.
- **Zero sibling-repo coupling + 1-command workstation profile sync:** removed all `askit` commands from `presets/skills/AGENTS-skills-guardrail.md` (verified by CI test) and upgraded `sync-ai-policy.py` to compose arbitrary `guardrail_fragments` from `~/.config/agent/workstation.json` across all local clients in one command.
- **Gateway swap templates & portable skill:** added `examples/gateways/{bifrost,litellm,openrouter}.gateway.json`, `examples/gateways/workstation.example.json`, and `skills/model-council/SKILL.md` (`agentskills.io`).

## [1.12.0] - 2026-12-25

- **Self-describing `receipt/v1` + epistemic `independence` metrics (`bifrost-mcp-server.py`):**
  - `compare_models` now emits full `receipt/v1` records (preserving all legacy v1.10/v1.11 fields for backwards compatibility) including `producer`, `quorum`, `models` (`provider`, `family`, `output_sha256`), and `independence: {providers, families, shared_prefix, effective_n}`.
  - Added automatic dual-write to `.agent/receipts/bifrost-quorum.jsonl` (when `BIFROST_EVIDENCE_RECEIPTS_DIR` is set or `<cwd>/.agent/receipts` exists) so `agent-evidence-kit` (`aek`) verifies receipts offline with zero `roles.json` lookup.
- **Optional Streamable HTTP MCP transport (`scripts/bifrost-mcp-http.py`):** thin wrapper over the official Python MCP SDK (`FastMCP(..., stateless_http=True)`) exposing `ask_model`, `compare_models`, `list_models`, and `bifrost_status` with `transport=mcp-http`.
- **Zero Dead JSON & Phase-0 interoperability hygiene:**
  - Wired `presets/clients.json` into `scripts/install-clients.py` (`load_client_manifest()`, `--emit-snippet` emitting zero-mutation native `mcp add` commands & snippets).
  - Marked `run_codex_task` deprecated (stderr notice only; zero stdout change) and added `CONTRIBUTING.md` anti-harness-creep guardrail + CI DAG boundary check.

## [1.11.0] - 2026-12-25

- **Cross-protocol static-first prefix caching (`bifrost-mcp-server.py`):**
  - Fixed prefix ordering in `_call_chat` and `_call_responses` from `(system, cache_prefix)` to `(cache_prefix, system)` (matching `_call_anthropic`), so minor system/role prompt variations no longer bust prompt caches on Qwen, Grok, DeepSeek, Kimi, or GPT.
  - Added `cache_prefix_files` (`list[str]`, up to 16 local UTF-8 files, bounded at 512 KiB/file and 1 MiB total) to both `ask_model` and `compare_models` (resolved once before parallel fan-out), enabling parallel subagents and multi-wave councils to share byte-identical static prefixes without copy drift.
  - Enabled automatic Anthropic `cache_control` on large `system` blocks (`>= 4096` chars) when `cache_prefix` is omitted.
- **Stale MCP server drift detection (`bifrost-mcp-server.py`):** detects when the on-disk script's `SERVER_VERSION` is newer than the running process and surfaces `[stale-mcp-server: running=... on_disk=... — reload MCP]` in `bifrost_status` and tool footers so pending MCP reloads never go unnoticed.
- **Critic tail-latency default & operational grounding rules:** changed `critic.reasoning_effort` default from `"high"` to `"medium"` in `examples/roles/roles.example.json` (cutting 240s+ decode tails without truncating reasoning via `max_tokens`), and updated `presets/skills/AGENTS-skills-guardrail.md` with explicit URL-scoped deployment claims, live-timeout / `STALE-CACHE` rules, and `cache_prefix_files` + `cache_ttl="1h"` wave guidance.

## [1.10.0] - 2026-12-25

- **Transport provenance (`mcp-stdio` vs `inproc`) & server quorum receipts (`bifrost-mcp-server.py`, `doctor.py`):**
  - Tagged every upstream request `User-Agent` and `x-bf-transport` header with `transport=mcp-stdio` (enabled strictly inside `main()`) vs `transport=inproc` (exposing direct `SourceFileLoader` module imports bypassing MCP). `bifrost-doctor` and `bifrost_status` now surface `transport=inproc` bypasses directly from `logs.db`.
  - Minted deterministic server-issued `receipt_id=q_...` on every `compare_models` call (emitted in `[quorum: ...]` and persisted as metadata-only `0600` JSONL in `~/.cache/bifrost/quorum-receipts.jsonl`) so `agent-session-kit` (`askit audit record --council-receipt`) can verify quorum and transport integrity fail-closed.
- **Cache discipline without one-shot write waste:** added non-blocking `[cache-hint]` when `>=16 KB` prompts are sent to Anthropic or `compare_models` without `cache_prefix` / `thread_id`, guiding callers to separate static packs from incremental diffs instead of blindly paying Anthropic's +25% cache-write penalty on unique diffs.
- **Dual-SSOT policy + guardrail sync & unified client manifest:** upgraded `sync-ai-policy.py` to sync and `--check` both `ai-providers-policy.md` and `skills-guardrail.md` across Antigravity, Codex, Claude Code, Qwen Code, and GigaCode; refactored `presets/skills/AGENTS-skills-guardrail.md` out of mega-bullets into structured rules; added `presets/clients.json` as the single declarative 5-client manifest.
- **Optional QA/Auditor recipe & adversarial CI tests:** added `examples/recipes/independent-auditor-and-blind-qa.md` (keeping L4 Blind QA, 6-dim Auditor Charter, and `skip-ledger` cleanly out of core CLI bloat), added `tests/test_anti_gaming_and_provenance.py`, and wired `examples/evals/**/*.yaml` validation into CI.

## [1.9.2] - 2026-12-24

- **Config-as-data `max_tokens` per role (`roles.json` + `bifrost-mcp-server.py` + `sync-roles.py`):** added optional validated `max_tokens` (`[256, 131072]`) in `roles.json` (Zero Dead JSON), strict explicit `max_tokens` validation, and raised Anthropic defaults to `32768` / `49152` (configurable via `BIFROST_ANTHROPIC_MAX_TOKENS` / `BIFROST_ANTHROPIC_HIGH_MAX_TOKENS`) to eliminate extended-thinking truncations on `effort=medium`.

## [1.9.1] - 2026-12-24

- **Data-driven SSE stream idle timeout (`bifrost-mcp-server.py`):** removed the hardcoded `120.0s` per-line socket cap in `_read_streaming_response` (which previously severed silent-thinking reasoning streams before `timeout_s` expired without triggering fallback). Idle timeout is now driven by `BIFROST_STREAM_IDLE_TIMEOUT_S` (default `0`, i.e., full remaining `timeout_s`) or per-role `stream_idle_timeout_s` / `timeout_s` in `roles.json` (validated under Zero Dead JSON in `sync-roles.py`).
- **Fail-closed quorum signaling in `compare_models`:** added optional `min_quorum` (defaulting to all requested targets) and a structured header `[quorum: status=COMPLETE|DEGRADED|INCONCLUSIVE quorum_met=true|false succeeded=K/N min_quorum=M degraded=true|false]` so partial council failures never read as silent passes.
- **Mega-session & fail-closed guardrail update:** updated `presets/skills/AGENTS-skills-guardrail.md` for `quorum_met=false` blocking, oracle-bound `askit audit`, `askit pin` invariants, and `askit brief` subagent inheritance.

## [1.9.0] - 2026-12-24

- **Vendor-neutral domain MCP presets (`presets/mcp/`):** added zero-secret presets (`code-intel`, `browser-devtools` with a 12-tool `enabled_tools` allowlist trimmed from 38 raw tools, `research-lit`, `lean-math`, `postgres-ro`) for maintaining cross-client MCP capability parity across Codex CLI, Claude Code, Qwen Code, and Antigravity without hitting Codex's 100-tool deferred threshold.
- **Cross-client preset installer & live MCP smoke probe (`bifrost-install-clients --mcp-preset` / `--check-mcp`):** renders domain presets idempotently into Codex TOML (preserving manual/OAuth sections without duplicating tables) and Claude (`~/.claude.json`), Qwen, and Antigravity JSON configs, and probes configured MCP servers (`initialize` + `tools/list`, latency, HTTP `401/403` auth reporting, and effective tool-budget warning at `>= 80`).

## [1.8.1] - 2026-12-24

- **Tiered Verification & Stale-Audit Gate:** added a concise rule to `presets/skills/AGENTS-skills-guardrail.md` separating Tier 1 (deterministic + cross-artifact ref checks), Tier 2 (diff-scoped 2–3 family checks), and Tier 3 (frozen-RC blind matrix) and forbidding citing `STALE` audit receipts (`askit audit check --strict`) as current `PASS` after coupled files change.

## [1.8.0] - 2026-12-24

- **Phase-level latency attribution:** `bifrost-mcp-server.py` now measures and reports semaphore wait (`q=`), time-to-first-byte (`ttfb=`), and streaming time (`stream=`) in response footers so slow calls show whether time went to local queueing, upstream thinking/cold-prefill, or streaming.
- **Idempotent 4-client installer (`bifrost-install-clients`):** added `scripts/install-clients.py` to wire, check (`OK/MISSING/STALE/SKIPPED`), dry-run, or uninstall the four supported client configs (`codex`, `claude-code`, `qwen-code`, `antigravity`) with timestamped backups and atomic `0600` writes.
- **CI-attested releases:** added `.github/workflows/release.yml` to build tagged `.tar.gz` archives, generate `SHA256SUMS`, and publish GitHub build provenance attestations (`actions/attest-build-provenance@v2`).

## [1.7.1] - 2026-12-24

- **Typed upstream errors (zero regex scraping):** replaced string/regex parsing in `bifrost-mcp-server.py` with `BifrostUpstreamError(status_code, error_code, transient, payload)` raised directly from `_http_json` and `_assemble_sse`. Fixes the live SSE `response.failed` `"status_code": 502` spacing bug, covers full `520–529` + `upstream_error`/`overloaded` transient codes, and removes the unsafe `503` unknown-status default.
- **Typed truncation result:** introduced `_CallResult(display_text, footer, visible_text=..., truncated=bool)` and removed footer-suffix sniffing and warning-stripping regexes; tightened `_THREAD_ID_RE` to `\A...\Z`.
- **Role-nudge ergonomics (zero regex):** `ask_model` looks up explicit `model=` against `roles.json` and emits `[hint: matches role=<name>; pass role='<name>' for auto-fallback & SLO]`, plus opt-in `BIFROST_MCP_STRICT_ROLES=1` to reject hardcoded `model=` calls.
- **Prod blind-review guardrail:** updated `presets/skills/AGENTS-skills-guardrail.md` so `Prod` release checks require raw code/diffs via `askit handoff --view blind` (disqualifying summary-only `PASS` verdicts).

## [1.7.0] - 2026-12-24

- **F1 (Anthropic prompt caching):** placed `cache_prefix` static-first (before dynamic `system` text) in `bifrost-mcp-server.py`, added optional `cache_ttl` (`"5m"` | `"1h"`) on `ask_model` / `compare_models`, and added a `cache=unwritten` diagnostic token when a prefix is supplied yet neither read nor created.
- **F2 (Truncated thread continuity):** committed truncated (`max_tokens` / `length` / `incomplete`) turns into `thread_id` with sanitized partial text and `[thread=<id> turns=<N> truncated=true]` instead of silently dropping Turn 1 and pinned `cache_prefix`.
- **F3 (Codex headless worker profiles):** added optional `disabled_mcp_servers` in `roles.json` (`sync-roles.py` renders TOML-quoted `[mcp_servers.<name>] enabled = false` in `<role>.config.toml`) and updated `run_codex_task` to pass `-p <role>` when a synced profile exists.
- **Concurrency & runtime circuit breaker:** added per-provider concurrency semaphores (`BIFROST_PROVIDER_CONCURRENCY`, `BIFROST_PROVIDER_LIMITS`), file-locked (`flock`) `update_health_entry` in `bifrost_health.py`, and bounded runtime circuit-breaker failover (`60s -> 180s -> 300s` after 2 consecutive transient errors) with warm-thread pinning and all-degraded probe guards.
- **SLO-aware diagnostics:** upgraded `bifrost-doctor` with trailing `--slo-hours 24` (`--strict-slo`) checks separating upstream errors from `499` cancellations, min-sample-gated `p95`, cache-eligible long-context hit %, and active circuit-breaker cooldown reporting; added `role=direct` hint in `bifrost_status`.

## [1.6.3] - 2026-12-23

- Added GitHub Actions CI matrix across Python 3.10–3.13 (`unittest`, JSON template validation, `bash -n`).
- Added `clients/qwen-code/` preset for Qwen Code CLI (`0.31+`), generic `openai-compatible.example.json` / `anthropic-compatible.example.json` templates alongside existing named gateway examples, and `pyproject.toml`.
- Rewrote `README.md` for clarity, moved optional roles/skills and full troubleshooting tables into `docs/`, added `CHANGELOG.md` and `CONTRIBUTING.md`.
- Updated authorship metadata in `NOTICE` and `pyproject.toml` (Maxim Kolpakov and Fedor Kolpakov) and removed untracked local scratch artifacts.

## [1.6.2] - 2026-12-23

- Preserved provider prefixes for slash-containing model IDs (`provider/org/model`) in `bifrost_health.py`.
- Switched `bifrost-mcp-server.py` truncation check to a structural `| truncated]` footer tag.
- Fixed `--notify` newly-degraded detection in `sync-codex-catalog.py` and added `PRAGMA table_info(logs)` schema guards in `roles-bench.py`.

## [1.6.0] - 2026-12-23

- Enforced strict `roles.json` validation (`Zero Dead JSON`), `extensions` passthrough, and runtime `fallback_models` failover in `bifrost-mcp-server`.
- `1.6.1` tightened regex anchoring (`\A...\Z`) in `sync-roles.py` and raised Promptfoo Anthropic `max_tokens` to `16384`.

## [1.5.0] - 2026-12-23

- Added stateful `thread_id` sessions, `cache_prefix` Anthropic prompt-cache breakpoint pinning, and cold-prefill diagnostics in `bifrost-mcp-server` and `roles-bench`.

## [1.4.0] - 2026-12-23

- Added epistemic role contracts (`execution`, `author_visibility`, `world_grounding`) and 3-arm blind grounding Promptfoo benchmark template.

## [1.3.0] - 2026-12-23

- Added stdlib SSE streaming by default across Anthropic, Responses, and Chat protocols in `bifrost-mcp-server` (`1.3.1`–`1.3.2` added blind consumer persona matrix template and oracle-first routing docs).

## [1.2.0] - 2026-12-22

- Added inferred role and Top Tools observability (`1.2.0`–`1.2.1`), Anthropic `output_config.effort` forwarding (`1.2.2`), concurrent MCP dispatch (`1.2.3`), grounding ratio reporting (`1.2.4`), and Promptfoo evaluation suites (`1.2.5`–`1.2.7`).

## [1.1.0] - 2026-12-22

- Added local image attachment (`images: list[str]`) to `ask_model` and `compare_models` (`1.1.0`) and reasoning truncation warnings (`1.1.1`).

## [1.0.0] - 2026-12-22

- Initial stable release: local Bifrost `systemd --user` setup, protocol presets, stdio MCP bridge, `probe-models`, `sync-codex-catalog`, `sync-roles` / `bifrost-resolve-role`, `ai-skills-sync`, `sync-ai-policy`, and `doctor` (`1.0.1`–`1.0.2` updated Codex `0.178+` standalone profiles and review contracts).
