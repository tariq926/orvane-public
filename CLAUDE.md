# Orvane (Claude Code)

@AGENTS.md

## Session setup

1. Open this folder as the workspace root (`~/Desktop/orvane`).
2. Before starting Cursor, run: `source scripts/claude-orvane-env.sh` (sets `ORVANE_CONFIG`, `ORVANE_DATA`, warns if GitHub token missing).
3. In the Claude Code panel: sign in with your **Claude subscription** (not Cursor models).
4. **MCP:** In the Claude **chat prompt** (not the empty “Add server” dialog), type **`/mcp`**. You should see **context7**, **github**, and **playwright** from [`.mcp.json`](.mcp.json). Approve if prompted. The Customize → “MCP servers” screen only lists servers you add by hand; project servers from `.mcp.json` appear under **`/mcp`**.
5. If **`/mcp`** is empty: **File → Open Folder → `orvane`** (repo root, not `Desktop`), then **Developer: Reload Window**, start a **new** Claude chat.

## Engineering bar

Read `.claude/rules/` for path-specific standards. Run `make check` before claiming work is done. Use the **context7** MCP for library API verification (not guesses).
