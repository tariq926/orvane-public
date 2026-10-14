# Prompt: fix a bug

Bug: <describe what happens, what should happen, how to reproduce, error output>.

1. Find the root cause first and explain it before changing code. Do not patch symptoms.
2. Write a regression test that reproduces the bug and fails.
3. Fix the root cause with the smallest correct change.
4. Run `make check` and report results.
5. Note whether similar bugs could exist elsewhere and where.
