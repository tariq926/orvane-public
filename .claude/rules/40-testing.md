---
paths:
  - "tests/**"
  - "**/test_*.py"
  - "**/*_test.py"
---

# Testing standards

- pytest with `pytest-asyncio`; Hypothesis for property-based tests of the Ledger, policy engine, interpreter and parsers.
- Tests are deterministic: no real network, no real clock (inject a clock), no real models (use fakes implementing the same Protocol), no sleeping.
- Arrange / Act / Assert structure, one behavior per test, descriptive names: `test_tainted_recipient_requires_confirmation`.
- Test the failure paths, not just the happy path.
- Fakes over mocks: prefer small fake implementations of Protocols to `unittest.mock` patching.
- Never delete, skip or weaken an existing test to make new code pass. If a test is wrong, explain why and fix it explicitly.
- Coverage minimum is enforced in `pyproject.toml`; kernel and glassbox should be close to full coverage.
