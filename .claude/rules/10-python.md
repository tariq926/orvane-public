---
paths:
  - "packages/**/*.py"
  - "apps/**/*.py"
  - "scripts/**/*.py"
  - "tests/**/*.py"
---

# Python standards

## Typing
- Python 3.11+. Every function fully annotated, including return types. Must pass `mypy --strict`.
- No `Any` unless unavoidable; if used, add a comment explaining why.
- Use `typing.Protocol` for dependencies so implementations can be swapped and faked in tests.
- Use `Literal`, `Enum` and `NewType` for domain values (risk tiers, reversibility classes, event IDs) instead of bare strings and ints.

## Structure
- One responsibility per module. Keep functions under about 40 lines; split when longer.
- Inject dependencies through constructors. No module-level mutable state, no singletons, no hidden globals.
- Pydantic v2 models for anything crossing a boundary (IPC, config, manifests, events, tool arguments). Frozen dataclasses for internal values.
- Use `pathlib.Path`, never string paths.

## Async
- The daemon is asyncio. Never block the event loop: no `time.sleep`, no `requests`, no synchronous file I/O in `async def`. Use `asyncio.to_thread` for unavoidable blocking calls.
- Every external call has a timeout. Use `asyncio.TaskGroup` for concurrent work and handle cancellation correctly (re-raise `CancelledError`).

## Errors
- Raise specific exceptions from `packages/orvane/common/errors.py` (for example `PolicyDeniedError`, `VerificationFailedError`, `CapabilityExpiredError`; ruff N818 requires the `Error` suffix). Never `except Exception: pass`.
- Catch exceptions only where you can handle them meaningfully; add context when re-raising (`raise X(...) from err`) if the original carries no content.
- If the original may quote content (pydantic `ValidationError`, `UnicodeError`, `JSONDecodeError`, parser errors, errors from third-party callbacks), raise the new error after the `except` or `suppress` block so it chains nothing: `raise ... from None` still leaves the original reachable through `__context__`. Test with `assert_unchained` from `tests/assertions.py`.
- Error messages must never include secrets or untrusted text verbatim.

## Logging
- Use the structured logger from `packages/orvane/common/log.py`. Never `print`.
- Log events, not prose: `log.info("action.verified", tool=tool, rung=rung)`.
- Never render tracebacks with frame locals (rich or structlog `show_locals`, Sentry local variables, `pytest --showlocals` in CI): frames hold keys, prompts and untrusted text.

## Style
- Ruff handles formatting and linting; do not fight it.
- Google-style docstrings on all public classes and functions, explaining purpose, arguments, return value and raised exceptions.
- Names describe intent: `verify_postcondition`, not `check2`.
