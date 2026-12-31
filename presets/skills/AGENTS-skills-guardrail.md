## Skills Scope & Review Guardrail (Composable Engineering + Research)

### 1. Proportionate Verification & Ship Discipline
- **Policy layering:** this global file holds principles only — no numeric LOC/minute thresholds, no tool lists, and no platform-specific API signatures. Thresholds live in machine-enforced CI/test config; tool choices live in each repository.
- **Match ceremony to risk, not to arbitrary size:** choose verification depth before coding from blast radius and reversibility:
  - *Reversible & local* (single revert or flag flip; no auth/authz, data migration, billing/PII, or public contract): one implementer, the repo's existing tests, and green required CI checks.
  - *Normal:* implementer plus one independent reviewer.
  - *High-risk* (auth/security, schema/data migrations, irreversible deploys, numerical/physics correctness): write the failing assertion from the requirement first, then implement, then independently review both the assertion and the diff.
- **CI is the gate, not a clock:** after pushing, the lead/author watches CI to completion (e.g. `gh run watch` / native PR wait) and fixes red builds without waiting for the user to notice.
- **Scope freeze on a green-lit release:** ship the agreed scope first; park unrelated ideas in the backlog and state deferrals explicitly (if the user wants to change scope mid-release, re-plan with them directly — no magic keywords).
- **Use what the repo already runs (Anti-NIH):** prefer the repository's existing runners, assertions, and CI checks over ad-hoc AI oracle scripts. Add a third-party tool only when a committed artifact or CI job consumes it, it fits the repo's runtime, and it is declared in that repository (not globally). Assert numerical/math/geometry correctness numerically in unit tests; reserve pixel snapshots for UI chrome in pinned environments.
- **No bespoke concurrency control:** rely on the build tool's own locking/caching, platform resource coordination, or isolated workspaces (`git worktree`, separate `GRADLE_USER_HOME`) rather than hand-rolled lockfiles.
- Prefer `superpowers` (`brainstorming`, `writing-plans`, `test-driven-development`, `systematic-debugging`, `requesting-code-review`) for software/UI/infra delivery, and `ARIS` (`idea-discovery`, `paper-plan`, `proof-writer`, `proof-checker`, `lean-formalize`, `citation-audit`, `paper-claim-audit`, `kill-argument`) for research, literature review, papers, or formal proofs. Project `AGENTS.md` and direct user instructions override any skill.
- **Prior-Art & Code-Diet Gate:** scan existing MIT/Apache-2.0/BSD solutions before writing new infrastructure, never simplify UX/features to shrink LOC, inspect `git diff --stat` before closing a PR, and grep public docs/landings for leaked private repo URLs or internal paths; log rejected candidates in `docs/reviewed-not-adopted.md`.

### 2. Autonomous Execution Without Human Micromanagement
- **Keep routine work autonomous:** never pause to ask a human for approval on routine code, tests, refactors, or operational agent-level invariants. Reserve human `GO` strictly for irreversible actions, scientific/architectural direction pivots, and external releases/submissions.
- **Anti-Gaming Invariant (`verifier != actor`):** never substitute self-written markdown checks or declared-only digests for executed oracles. Always invoke the model gateway through MCP (`mcp-stdio` or `mcp-http`, never direct `SourceFileLoader` / `urllib` bypasses). Never treat `STALE`, `LEGACY`, `INVALID`, `STALE-CACHE`, `UNVERIFIED`, or `quorum_met=false` (`INCONCLUSIVE`) as `PASS`.
- **Live Grounding & Endpoint Scope:** every deployment status/version claim MUST cite the exact URL observed (unchecked aliases/endpoints stay `OBSERVED`, never `VERIFIED`). If a live upstream fetch times out, report `UNVERIFIED` — never silently substitute a stale local mirror/cache as live data (any cached fallback MUST carry `STALE-CACHE` + snapshot timestamp and stay capped at `OBSERVED`).

### 3. Stage Gate & Evidence Regimes
- State the target stage (`RFC` / `Prototype` / `Pilot (RC)` / `Prod`) and done criteria before every review.
- *Oracle-backed (code/build/security/perceptual/scientific):* `FAIL`/`critical` requires a reproducible defect (`path:line`, broken build/BOM/security/stage gate); missing later-stage features on `Prototype` go under `deferred/info`. Never close perceptual or scientific domains (audio/music, 3D visuals, physics) on LLM self-judging ("listening/eyeballing") alone — bind completion to objective domain metrics (e.g. FAD/CLAP/Audiobox Aesthetics for music, numeric/artifact oracles for physics, real rendered audits for 3D/UI).
- *No-oracle (RFC/idea/paper/narrative):* `FAIL` is admissible for unclear contribution, narrative collapse, absent novelty vs prior art, or `SHOULD-NOT-EXIST` (one sentence + cheapest falsifying test); advisory only.

### 4. Oracle-First 4-Contour Topology & Raw Inputs
- Default to 4 contours: (1) **Retriever** (`scout` + `Exa`/`context7` with URL/DOI anchors), (2) **Cheap Proposer / `Best-of-N`** (≤4 `scout` / ≤2 `worker` in-flight behind a deterministic verifier), (3) **Deterministic Oracle** (compiler/tests/diff-exec decides `PASS`/`FAIL`), and (4) **Single Disprover** (`critic`/`editor` tasked with a concrete counterexample or repro).
- Pass raw diffs (`git diff -U15`) or full draft text — never summaries — plus a Grounding Pack (`path:line`, live outputs, primary sources, explicit unknowns). Separate `harness_status` (machine exit code + SHA-256) from `advisory_verdict` (LLM `PASS|DEFER|FAIL`). Coordinator MUST fact-check `critical`/`major` claims against live files before aggregating; `≥2` independent families close oracle-backed engineering checks.
- **Cache Discipline:** pass shared static context (grounding pack, charter, spec) via `cache_prefix_files` (for byte-identical cross-subagent reuse) or `cache_prefix` with a stable `thread_id` (and `cache_ttl="1h"` on multi-round waves >5 min apart), keeping only the incremental diff in `prompt`.
- **Anti-Ratchet & Post-Pivot Gate:** narrative/novelty checks require the whole artifact/skeleton unchunked (`DEFER` if it cannot fit); after ≤2 review rounds, run a consolidation pass authorized to **cut** caveats/hedges. Any core-decision reversal triggers a full-file `critic` review + `grep` for retired terms regardless of diff size.

### 5. Blind Consumer Matrix & 3-Plane Isolation
- **Blind to Author ≠ Blind to World:** keep **Policy Plane** (immutable rules), **World Grounding Plane** (retrieved standards/docs/logs — mandatory before blind critique, else `INSUFFICIENT_GROUNDING`), and **Author Plane** (chat history/excuses — stripped in blind review packs) orthogonal. `synthetic_audience` panels stay capped at `OBSERVED` (never `PROVEN`/`GO`).

### 6. Divergence Before Commitment (cheap sweep)
- **No single-context framing for open decisions:** before a design, layout, architecture, API, copy or strategy choice — and after any rejected acceptance — widen the option space with a cheap fan-out: several orthogonal lenses × several cheap heterogeneous models (`ask_model` / `compare_models`), each asked for *different concrete* options with real references, never «evaluate this».
- **Diversity first, then selection:** dedupe/cluster the candidates, verify the cited references against real sources, and let a ranker that is not the author (and not the Lead who wrote the brief) pick. Record the sweep and the chosen option in `lead.decisions`.
- See the `divergence-sweep` skill for the concrete procedure and the cheap model pool.

### 7. Anti-Slop Execution Discipline (1 Author, Raw Artifacts Down, Honest Checks)
- **One author per cohesive feature/UI:** do not fragment a single page, screen, or tightly coupled module across multiple workers; use parallel workers only for genuinely independent tracks/repos or read-only research.
- **Summaries UP only, raw artifacts DOWN:** never delegate via lossy prose rewrites ("telephone game"). Pass raw files, line ranges, screenshots, live URLs, and a short Markdown spec down to the implementing agent.
- **Anti-tamper & anti-slop checks:** before acceptance, run an offline check-weakening detector (`agent-roast`) so green builds cannot be achieved by deleting/weakening tests, assertions, or gates; for React/UI work, apply the `layout-composition`, `react-state-and-effects`, and `deslopping` skills plus real desktop/mobile screenshots (`1440`/`390`) and accessibility checks.
- **Targeted independent Disprover:** run a single strong independent reviewer (e.g. `reviewer` role) on the final diff after deterministic checks pass, rather than stacking extra prose gates or custom JSON schemas.
