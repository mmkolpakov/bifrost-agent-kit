# Optional Client Recipes: Web Search, Local Markdown Search, and Anti-Tunnel Research

Web search, local knowledge indexing, and deep-research workflows live in your **agent client** (MCP servers + workspace files), not inside the Bifrost gateway. Keep these servers optional (`required = false` in Codex; omit the entry in clients without a `required` flag) so an unavailable search backend never blocks coding sessions.

## 1. Local Markdown & Converted-PDF Search (`@tobilu/qmd`)

For private notes, project docs, and PDFs converted to Markdown via `docling`, [`tobi/qmd`](https://github.com/tobi/qmd) (`@tobilu/qmd`) runs hybrid search (BM25 + local GGUF embeddings + local reranking) completely on-device:

```bash
npm install -g @tobilu/qmd@2.9.0   # requires Node >= 22
qmd collection add ~/notes --name notes
qmd embed
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.qmd]
command = "qmd"
args = ["mcp"]
required = false
```

Claude Code (`~/.claude.json`, under `"mcpServers"`):

```json
{
  "mcpServers": {
    "qmd": {
      "command": "qmd",
      "args": ["mcp"]
    }
  }
}
```

Re-run `qmd update && qmd embed` after adding documents; treat `qmd` as discovery and verify exact quotes against the source file (`rg`).

## 2. Optional Web Search MCPs (Pick at Most One)

Do not attach three overlapping web search MCPs at once. Pick the one that matches your workflow and billing access (pass API keys via environment variables or headers, never in query-string URLs):

```toml
# Codex (~/.codex/config.toml) examples:

# Option A: Tavily (RAG-first clean snippets; free tier available)
# [mcp_servers.tavily]
# command = "npx"
# args = ["-y", "tavily-mcp"]
# env = { TAVILY_API_KEY = "REPLACE_ME" }
# required = false

# Option B: Exa (semantic search for papers, repos, and niche technical docs)
# [mcp_servers.exa]
# url = "https://mcp.exa.ai/mcp"
# required = false

# Option C: Self-hosted SearXNG (zero API billing; requires your own SearXNG instance)
# [mcp_servers.searxng]
# command = "npx"
# args = ["-y", "mcp-searxng"]
# env = { SEARXNG_URL = "http://127.0.0.1:8085" }
# required = false
```

Note: Hosted search APIs receive your query terms and snippets; keep proprietary code and credentials out of external search queries. Heavy multi-container research frameworks (`DeerFlow`, `Perplexica`, `LightRAG`) and hosted answer engines (`Perplexity Sonar`) are intentionally outside this repository's scope.

## 3. Cross-Family Anti-Tunnel Delta (On Top of Pinned `ARIS` Skills)

Use pinned `ARIS` skills (`idea-discovery`, `research-lit`, `citation-audit`, `kill-argument`) for the core research loop. Add only this local cross-family / filesystem delta to prevent context rot and confirmation bias:

1. **Filesystem evidence ledger (`research/<topic>/`):** keep `brief.md`, `claims.tsv` (`id`, exact quote/page/URL, date, `supports|refutes`, confidence), and `dissent.md` on disk rather than accumulating raw search logs in chat.
2. **Cross-family dissent pass:** feed only `claims.tsv` to a different model family (`bifrost-resolve-role critic` or `auditor`) tasked exclusively with disconfirming evidence and counterexamples before synthesis.
3. **Hard stop:** cap at 3 cycles (or 60–90 min), or stop when two consecutive passes add no high-confidence claims; preserve unresolved contradictions explicitly.
