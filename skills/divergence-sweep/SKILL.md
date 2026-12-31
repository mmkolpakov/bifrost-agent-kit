---
name: divergence-sweep
description: >-
  Before committing to a design, layout, architecture, API, copy or strategy
  decision, or after a rejected acceptance — generate many distinct candidate
  ideas cheaply: fan out several cheap heterogeneous models over orthogonal
  lenses, then dedupe, verify references, and rank independently. Use when a
  plan comes from a single context or has only one option.
---

# Divergence Sweep — cheap fan-out before a decision

A session (or Lead) planning in one context sees only its own frame. A single
strong model asked to «evaluate» legitimizes that frame. Cheap wide fan-out
beats expensive consensus: N independent samples from several cheap models give
a wider distribution of ideas, and the selection is done separately.

## When to use

- Before fixing a design, layout, architecture, API, copy or strategy choice.
- After an acceptance failure (review rejected, user «неуд», oracle red for
  subjective reasons).
- When the plan has exactly one option in it.

Skip for oracle-decidable code fixes — run tests / compiler / `aek record`.

## Procedure

1. **Concrete brief**: the goal, constraints, what failed before, what is
   non-negotiable. No vague «improve the landing».
2. **5–8 orthogonal lenses** — different questions, not the same prompt N times:
   - concrete industry practice with named real examples (who does it and how);
   - the opposite of the current plan;
   - an analogy from another industry;
   - what a first-time visitor sees in 5 seconds;
   - the cheapest viable version;
   - «what would break this» / anti-example.
3. **Fan out to cheap heterogeneous models** via the gateway (`bifrost-models`
   MCP: `ask_model` / `compare_models`). Cheap pool (as of 2026-12):
   `jetapi/qwen4-max`, `jetapi/kimi-k3.1-pro`, `jetapi/kimi-k3.2-flash`,
   `jetapi/glm-5.4`, `jetapi/minimax-m4`, `jetapi/deepseek-v4.1-flash-1214`
   (or the matching `quanteex-chat/*` models).
   Ask each: **«предложи 3 РАЗНЫХ конкретных варианта + реальные референсы»** —
   not «оцени это».
4. **Retrieval**: models do not know fresh facts — verify their named
   references and current practice against real sources (web fetch/search,
   screenshots, docs).
5. **Dedupe / cluster** the candidates. **Rank independently**: not the author
   and not the Lead who wrote the brief; criteria — concreteness, distinctness,
   fit to the brief.
6. **Record**: the sweep (lenses, models, what won and why) and the chosen
   option go to `lead.decisions`. The winner goes into the task brief with its
   `verify:` line; if testable — through the usual verifier gate.
7. **Cost check**: ~$0.0002–0.0005 per cheap call; 100 calls ≈ $0.05 — budget
   it like one review, not a project.

## Anti-patterns

- One prompt sent N times → no diversity. Vary the lens (and temperature).
- Asking a council to «оценить» a plan you already wrote → it echoes the frame.
- Accepting named examples as real without checking.
- Letting the author of the brief pick the winner.
- Using an expensive frontier model for the fan-out; the frontier model is for
  the final judgement, not for divergence.
