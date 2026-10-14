# Setting up Cursor for Orvane

## 1. Install the kit
Copy everything in this folder into the root of your `orvane/` repository, and the blueprint is `docs/blueprint.md`. Then:

    python -m venv .venv
    source .venv/bin/activate        # Windows: .venv\Scripts\activate
    make install

## 2. Check the rules loaded
In Cursor, open Settings, then Rules, and confirm the `.cursor/rules` files appear. `00-core` is always on; the others attach automatically by file path.

## 3. Turn on the MCP servers
Open Settings, then MCP (or Tools & Integrations), and confirm the servers from `.cursor/mcp.json` are listed and enabled.
- **context7**: current library docs. The most important one. Add "use context7" to prompts involving any library.
- **github**: issues and pull requests. Needs a `GITHUB_PERSONAL_ACCESS_TOKEN` environment variable with minimal scopes. Requires Docker; remove it if you don't use Docker.
- **playwright**: lets Cursor test the HUD and browser features in a real browser.

Only add MCP servers from sources you trust. An MCP server can read your code and feed instructions to the agent, which is exactly the prompt-injection risk Orvane is designed to defend against.

Never commit tokens. Keep them in environment variables.

## 4. The workflow for every feature
1. New chat, Plan mode: paste `docs/prompts/1-plan.md`. Review and edit the plan.
2. Agent mode: paste `docs/prompts/2-implement.md`, one plan step at a time.
3. New chat: paste `docs/prompts/3-review.md`. Let it find and fix problems.
4. You review the diff yourself, then commit. Pre-commit hooks and CI must pass.

## 5. Habits that matter more than any tool
- Use the strongest available model for planning and review; a faster one is fine for small edits.
- Start a fresh chat for each feature so old context doesn't confuse it.
- Reference files with @ (for example @AGENTS.md, @packages/orvane/kernel/ledger.py) instead of describing them.
- Build in blueprint milestone order. Ask for one small piece at a time; "build the Ledger" gets worse code than "implement hash chaining for Ledger events with these tests."
- Read every diff. You are the senior engineer; Cursor is a very fast junior.
