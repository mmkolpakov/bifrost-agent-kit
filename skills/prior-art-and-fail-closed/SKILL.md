---
name: prior-art-and-fail-closed
description: >-
  Enforces license-compatible prior-art reuse before writing custom parsers,
  serializers, validators, or protocol glue, and requires fail-closed security
  defaults plus honest degradation instead of fake fallback heuristics. Use
  before adding dependencies, implementing standard specs, handling secrets or
  config defaults, or writing fallback paths. Not for open-ended design
  ideation (use brainstorming or divergence-sweep) or pure domain logic.
---

# Prior-Art Reuse & Fail-Closed Boundaries

Agents create maintenance debt in two predictable ways: hand-rolling commodity
specifications instead of wrapping battle-tested libraries, and hiding missing
models, secrets, or services behind plausible-looking fake fallbacks.

## When to use

- Before implementing any standard format, serializer, canonicalizer (e.g. RFC
  8785 JCS), schema validator, HTML/XML/SVG sanitizer, parser, or protocol
  adapter.
- Before adding a third-party package, schema, or dataset to a repository.
- Whenever writing configuration loading, secret/key handling, auth/HITL
  verification, or fallback/degradation paths for optional engines (ML/ONNX,
  search, external RPC).

## When NOT to use

- Pure domain business rules or novel scientific math that are the product's
  core differentiator (`KEEP_CUSTOM`).
- Open-ended feature ideation or option fan-out before technical implementation.
- Small local fixes inside existing functions that add no new abstraction,
  dependency, config knob, or fallback branch.

## Procedure

1. **Check stdlib and already-installed packages first:** inspect lockfiles and
   manifests (`pyproject.toml`, `package.json`, `build.gradle.kts`, `go.mod`,
   `Cargo.toml`), including transitive dependencies, and search the workspace
   before creating a new helper or adding a package. Keep zero-dependency
   packages zero-dependency unless the user approves adding a runtime dependency.
2. **Classify `WRAP_THIN` vs `KEEP_CUSTOM` + Outbound-Compatible SPDX Gate:**
   - Commodity specs and parsers default to **`WRAP_THIN`** over a maintained
     library whose SPDX license (and transitive tree) is compatible with the
     repository's outbound license (for permissive/commercial repos: `MIT`,
     `Apache-2.0`, `BSD-2-Clause`, `BSD-3-Clause`, `ISC`, `0BSD`, `CC0-1.0`,
     `Unlicense`).
   - Treat `UNKNOWN`/missing licenses, `CC-BY-NC*`, `AGPL`, `GPL`, and unapproved
     weak-copyleft (`LGPL`, `MPL-2.0`, `EPL`) as fail-closed blocks in
     permissive/commercial builds unless an explicit architectural isolation
     boundary and user authorization are recorded. For dual licenses (e.g.
     `MIT OR GPL-3.0`), explicitly elect and record the permissive side.
   - Log evaluated but rejected candidates (and why) in
     `docs/reviewed-not-adopted.md` when the repository tracks design docs.
3. **Enforce Fail-Closed Security & Config:**
   - Missing, empty, whitespace-only, unsubstituted (`${VAR}`), or placeholder
     (`changeme`, `dev-secret`, `example`) secrets, signing keys, or tokens — as
     well as `verify=False` TLS/signature bypasses or silent ephemeral-key
     auto-generation in production modes — MUST raise an immediate startup or
     call-time error.
   - Require explicit sentinel validation for boundary config values (`0`, `-1`,
     negative timeouts/limits) so "infinite" or "disabled" cannot be triggered
     accidentally.
4. **Honest Degradation (Zero Theater) for Optional Engines:**
   - When an optional model, weight file, or upstream index is absent, corrupt,
     checksum-mismatched, or stale, return an explicit degraded contract
     (`status="abstain"`, `semanticScore=null`, `mode="bm25-only"`) or fail
     closed — never fabricate output via hash tricks (`hashCode() % N`), random
     numbers, regex-as-XML-parser, or silent in-memory stores posing as durable
     persistence.
5. **Evidence before completion:** report the reused library/primitive (or
   `KEEP_CUSTOM` rationale), its verified SPDX license, and run an executed
   negative test proving missing/placeholder config or missing/corrupt model
   fails closed or abstains cleanly.

## Anti-Rationalizations

| Excuse | Why it fails | Required action |
|---|---|---|
| "RFC 8785 / XML parsing is only ~120 lines; faster to write inline." | Hand-rolled serializers miss edge cases (`-0.0`, UTF-16 surrogates, entity bombs) and multiply across repos. | Wrap a standard permissive library and verify against official conformance vectors. |
| "Weights/API aren't present in CI, so I hashed tokens into a fake embedding vector so tests pass." | Fake heuristics poison production silently and turn tests into theater. | Return explicit `null` / `ABSTAIN` / declared lexical mode, and test real vs abstain paths separately. |
| "A default or auto-generated secret makes local dev work out of the box." | Dev defaults and silent ephemeral keys leak into production (`insecure-defaults`). | Fail closed when unset or placeholder; provide an explicit local `.env.example` generator instead. |
| "I kept the old fallback parser alongside the new library for safety." | Dual paths drift and hide broken migrations. | Keep one canonical path and cover it with conformance tests. |
