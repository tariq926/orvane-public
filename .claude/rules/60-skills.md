---
paths:
  - "packages/orvane/skills/**"
  - "skills-community/**"
  - "apps/mcp_server/**"
---

# Skills

- Every skill has `skill.yaml`, code, `README.md` and `tests/`.
- Every tool in a manifest declares: `risk`, `reversibility`, `postcondition`, `capabilities`, and parameters as JSON Schema.
- Skills never access files, network or apps directly; they use the `ctx` interfaces, which enforce capability tokens.
- Every tool has a postcondition check implemented and a test where the postcondition fails.
- R0 and R1 tools register undo or compensation in the journal; R2 tools go through the Outbox; R3 tools document why they cannot be undone.
- MCP tools without declared reversibility default to tier 2 and R3.
