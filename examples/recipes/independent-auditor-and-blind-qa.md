# Optional Recipe: Independent Auditor Council & L4 Blind Exploratory QA

> **Design rule:** These patterns live as an optional recipe/skill rather than core `askit`/`bifrost` CLI bloat. Use them on multi-repo platforms, web apps, and pre-release RC gates where automated unit tests alone miss live UX/RBAC/IP defects.

## 1. Six-Dimension Independent Auditor Council (Read-Only)
Run a deterministic, zero-dependency collector (<20s, read-only) that captures verbatim slices (`path:line`, manifests, `dist/` bundle grep, CI workflow status, `skip-ledger.json`, and `askit audit` receipts), then invoke `compare_models` with 3 independent families (`["architect", "editor", "critic"]`, `min_quorum=2`):
- **D1 Architecture:** dependency cycles, module boundary tests, public ABI/API dumps, dual-backend contract parity.
- **D2 Idiomatics:** active CI self-blocks, unsafe shell/exec, untyped boundary casts, swallowed errors.
- **D3 Stack & Dependencies:** `-local`/`file:`/RC pins in release branches, cross-repo SDK drift, SPDX/license gates.
- **D4 IP / Contour Leaks:** internal codenames, internal gateway/model slugs, personal `/home/...` paths in `dist/` or public docs.
- **D5 Code Bloat (Advisory, NEVER hard LOC fail-gate):** identify monoliths and copy-paste qualitatively without hard LOC ceilings that trigger semicolon-packing Goodharting.
- **D6 Verification Discipline:** vacuous-pass tests (`if (!path) return;`), unledgered skips, `UNVERIFIED`/`STALE` receipts.

**Coordinator Fact-Check Rule:** verify every `P0`/`P1` claim against live files before aggregating; mark benign hits (e.g., negative test guards) as `BENIGN`.

## 2. L4 Blind Manual Exploratory QA Gate (Web / UI Apps)
When unit + E2E tests pass yet live screens still hide S0 crashes, RBAC bypasses, or broken exports:
1. Spawn an author-blinded explorer (`askit handoff --view blind`) armed with closed-verb Playwright/browser actions over live Light & Dark viewports (`1024×768`, `1280×720`, `1440×900`).
2. Run deterministic validators (`V-01..V-05`): zero console/page errors, zero WCAG AA contrast failures (`axe`), negative RBAC probes (`POST`/`PUT` denied in public-demo mode), real export/artifact byte integrity, and semantic UI-copy review.
3. **Semantic Anti-Slop UI Copy (NO regex blacklists):** judge rendered screens semantically via a blind `editor` rubric — ban self-justifying AI adjectives (*"real 3D mesh"*, *"honest solver"*, *"seamless next-gen"*) and require naming the concrete artifact or method instead. Never encode prose taste as brittle Python/CI regex keyword blacklists.

## 3. Fail-Closed `skip-ledger.json`
Eliminate silent `assumeTrue` / `pytest.mark.skip` rot by tracking every intentional test skip in `skip-ledger.json` and binding it to `askit audit record --skip-ledger skip-ledger.json`:
```json
{
  "skips": [
    {
      "test": "test_live_gpu_solver",
      "reason": "Requires CUDA runner unavailable in CPU CI",
      "owner": "platform-team",
      "expires_utc": "2027-03-01T00:00:00Z"
    }
  ]
}
```
Any expired or unowned entry fails the audit closed (`verdict=FAIL`).
