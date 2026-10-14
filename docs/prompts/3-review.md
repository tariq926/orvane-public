# Prompt: strict self-review (run in a NEW chat after implementing)

Act as a strict principal engineer and security reviewer who did not write this code. Review the diff on this branch against AGENTS.md and `.cursor/rules`.

Check for:
1. Invariant violations (untrusted text in prompts, missing risk/reversibility/postcondition, Ledger mutation, non-loopback binding, secrets in logs).
2. Bugs: edge cases, error handling, async misuse (blocking calls, unhandled cancellation), race conditions.
3. Design: unclear responsibilities, hidden state, missing Protocols, duplicated logic, functions too long.
4. Tests: missing failure paths, missing attack tests, non-deterministic tests, weak assertions.
5. Readability: names, docstrings, comments explaining why.

List findings by severity (blocker, major, minor) with file and line, and a concrete fix for each. Do not praise; only report problems. Then fix the blockers and majors.
