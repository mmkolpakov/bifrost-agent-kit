## Skills Scope & Review Guardrail (Composable Engineering + Research)

### 1. Routing & Ceremony Budget
- Prefer `superpowers` (`brainstorming`, `writing-plans`, `test-driven-development`, `systematic-debugging`, `requesting-code-review`) for software/UI/infra delivery, and `ARIS` (`idea-discovery`, `paper-plan`, `proof-writer`, `proof-checker`, `lean-formalize`, `citation-audit`, `paper-claim-audit`, `kill-argument`) for research, literature review, papers, or formal proofs. Combine freely on hybrid tasks under one single checklist.
- Skip planning ceremonies for non-pivot edits (< ~30 lines), config/typo/doc tweaks, or when a repo's `AGENTS.md` defines its own workflow. Project `AGENTS.md` and direct user instructions override any skill.
- **Upstream-First (Anti-NIH):** before writing a new `SKILL.md`, check GitHub/`agentskills.io` (skip `NO LICENSE`), pin audited upstream by commit SHA in `skills.lock`, and author only the local/language delta.

### 2. Autonomous Execution Without Human Micromanagement
- **Keep routine work autonomous:** never pause to ask a human for approval on routine code, tests, refactors, or operational `askit pin` rules (`authority="agent"`). Reserve human `GO` strictly for irreversible actions, scientific/architectural direction pivots, and external releases/submissions.
- **Anti-Gaming Invariant (`verifier != actor`):** never substitute self-written markdown checks or declared-only digests for executed oracles. Bind code audits with `askit audit record --class code --run-oracle ...` (plus `--coverage` on Tier 3 and `--council-receipt <q_...>` from `compare_models`). Always invoke `bifrost-models` through MCP (never direct `SourceFileLoader` / `urllib` bypasses). Never treat `STALE`, `LEGACY`, `INVALID`, `STALE-CACHE`, `UNVERIFIED`, or `quorum_met=false` (`INCONCLUSIVE`) as `PASS`.
- **Live Grounding & Endpoint Scope:** every deployment status/version claim MUST cite the exact URL observed (unchecked aliases/endpoints stay `OBSERVED`, never `VERIFIED`). If a live upstream fetch times out, report `UNVERIFIED` — never silently substitute a stale local mirror/cache as live data (any cached fallback MUST carry `STALE-CACHE` + snapshot timestamp and stay capped at `OBSERVED`).

### 3. Stage Gate & Evidence Regimes
- State the target stage (`RFC` / `Prototype` / `Pilot (RC)` / `Prod`) and done criteria before every review.
- *Oracle-backed (code/build/security):* `FAIL`/`critical` requires a reproducible defect (`path:line`, broken build/BOM/security/stage gate); missing later-stage features on `Prototype` go under `deferred/info`.
- *No-oracle (RFC/idea/paper/narrative):* `FAIL` is admissible for unclear contribution, narrative collapse, absent novelty vs prior art, or `SHOULD-NOT-EXIST` (one sentence + cheapest falsifying test); advisory only.

### 4. Oracle-First 4-Contour Topology & Raw Inputs
- Default to 4 contours: (1) **Retriever** (`scout` + `Exa`/`context7` with URL/DOI anchors), (2) **Cheap Proposer / `Best-of-N`** (`multi-agents` `best:workers=...,judge=check --check "<oracle>"`, ≤4 `scout` / ≤2 `worker` in-flight), (3) **Deterministic Oracle** (compiler/tests/diff-exec decides `PASS`/`FAIL`), and (4) **Single Disprover** (`critic`/`editor` tasked with a concrete counterexample or repro).
- Pass raw diffs (`git diff -U15`) or full draft text — never summaries — plus a Grounding Pack (`path:line`, live outputs, primary sources, explicit unknowns). Separate `harness_status` (machine exit code + SHA-256) from `advisory_verdict` (LLM `PASS|DEFER|FAIL`). Coordinator MUST fact-check `critical`/`major` claims against live files before aggregating; `≥2` independent families close oracle-backed engineering checks.
- **Cache Discipline:** pass shared static context (grounding pack, charter, spec) via `cache_prefix_files` (for byte-identical cross-subagent reuse) or `cache_prefix` with a stable `thread_id` (and `cache_ttl="1h"` on multi-round waves >5 min apart), keeping only the incremental diff in `prompt`.
- **Anti-Ratchet & Post-Pivot Gate:** narrative/novelty checks require the whole artifact/skeleton unchunked (`DEFER` if it cannot fit); after ≤2 review rounds, run a consolidation pass authorized to **cut** caveats/hedges. Any core-decision reversal triggers a full-file `critic` review + `grep` for retired terms regardless of diff size.

### 5. Blind Consumer Matrix, 3-Plane Isolation & Mega-Session Continuity
- **Blind to Author ≠ Blind to World:** keep **Policy Plane** (immutable rules), **World Grounding Plane** (retrieved standards/docs/logs — mandatory before blind critique, else `INSUFFICIENT_GROUNDING`), and **Author Plane** (chat history/excuses — stripped via `askit handoff --view blind`) orthogonal. `synthetic_audience` panels stay capped at `OBSERVED` (never `PROVEN`/`GO`).
- Pin durable prohibitions via `askit pin add --kind NEVER|MUST ...` (default `agent`; human pins are immutable to agents) and prepend `askit brief` to spawned subagents.
