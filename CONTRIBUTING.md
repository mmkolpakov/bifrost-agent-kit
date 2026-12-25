# Contributing & Anti-Harness-Creep Guardrail

`bifrost-agent-kit` is the **Model & Council Capability Plane** in a 3-repo unidirectional DAG:

- **`bifrost-agent-kit`** (this repo): model access, multi-family quorum deliberation (`compare_models`), self-describing `receipt/v1` emission (with `independence` metrics), and Bifrost gateway ops (`doctor`, `sync-codex-catalog`).
- **`agent-session-kit`**: session portability, backup, redaction, and handoff.
- **`agent-evidence-kit`** (leaf): offline verification, claim ledger, pins, stateless hooks, SARIF/in-toto CI.

## Non-Negotiable Boundaries

Pull requests introducing any of the following are **rejected by default**:

1. **No nested agent loops or task launchers:** never spawn another coding harness (`codex exec`, `claude`, etc.) from inside an MCP tool (`run_codex_task` is deprecated).
2. **No sibling repo imports:** never import `agent_session_kit` or `agent_evidence_kit`. Communicate solely via versioned `receipt/v1` JSONL files (`.agent/receipts/` and `~/.cache/bifrost/quorum-receipts.jsonl`).
3. **No private eval harnesses or skill sync engines:** use Promptfoo / Inspect AI / Harbor for evals and `agentskills.io` (`SKILL.md`) for skills (`roles-bench.py` and `ai-skills-sync.py` are deprecated).
4. **No dead configuration files:** every file under `presets/` must be actively loaded by runtime code (Zero Dead JSON).
