# AGENTS.md: Instructions for AI coding agents working on Orvane

Read this file before every task. The full product design is in `docs/blueprint.md`; the section numbers below refer to it.

## What Orvane is

A local-first, voice-native, screen-aware assistant that operates the user's computer safely. Python 3.11+ orchestration (`packages/`, `apps/daemon`), a Rust real-time audio engine (`apps/audio`), a Tauri HUD (`apps/hud`).

## Non-negotiable invariants (never violate, never "temporarily" bypass)

1. **The model never touches the OS directly.** Every action goes: planner → `glassbox` policy → capability token → `action` plane → verify → Ledger.
2. **Untrusted content enters the planner only as handles** (web, email, files, screen, forwarded chat, MCP client requests). Never put untrusted text into a privileged prompt. See `packages/orvane/glassbox/handles.py` and blueprint U7.
3. **Every tool declares** `risk` (0-4), `reversibility` (R0-R3) and a `postcondition`. No exceptions.
4. **The Ledger is append-only.** Never update or delete events. Forgetting is done only by shredding keys (`packages/orvane/kernel/shred.py`).
5. **Network listeners bind to loopback only.** Never add a config option for other interfaces.
6. **Secrets never appear in logs, prompts, events, exceptions or test snapshots.**
7. **No pickle, no `eval`, no `exec`, no `shell=True`.** Models load only as GGUF, safetensors or ONNX.
8. **Voice is never an authorization factor** for tier 3 actions.

If a task seems to require breaking an invariant, STOP and explain why instead of writing code.

## How to work

1. **Plan before coding.** For anything beyond a one-line fix, first write a short plan: files to touch, public interfaces, data flow, tests to add, risks. Wait for approval on large changes.
2. **Small, focused diffs.** One concern per change. Do not refactor unrelated code.
3. **Tests first** for `packages/orvane/kernel`, `packages/orvane/glassbox` and `packages/orvane/action`: write the failing test, then the implementation.
4. **Run `make check` before saying a task is done.** It must pass. Report the result honestly.
5. **Never weaken a check to make it pass:** no deleting or skipping tests, no `# type: ignore` or `# noqa` without a specific code and a comment explaining why, no lowering coverage thresholds, no broad `except Exception: pass`.
6. **Use current documentation.** Use the Context7 MCP to check library APIs instead of relying on memory.
7. **When unsure, ask.** Do not invent APIs, config keys or file paths.

## Engineering standard

Orvane is held to a world-class bar: every change should read as if a senior engineer with many years of production experience wrote it. Prototype-grade, "good enough" or placeholder code is not acceptable.

- Design before typing: clear module boundaries, explicit contracts, invariants enforced by types and constructors rather than by convention.
- Model the domain precisely: dedicated types, enums and value objects instead of loose strings, dicts and booleans.
- Handle failure deliberately: every error path is considered, named, tested and leaves the system in a consistent state.
- Tests prove behavior, not lines: properties, edge cases, failure and attack paths, with fakes for clocks, keychains, network and models.
- Code is written for the next reader: precise names, small cohesive units, docstrings that explain intent and trade-offs.
- No shortcuts: no TODO stubs, no dead code, no copy-paste, no silent fallbacks, no suppressed checks without a specific, justified reason.

## Code standards (summary; details in `.cursor/rules/`)

- Fully typed; `mypy --strict` clean.
- Depend on `Protocol` interfaces, not concrete classes; inject dependencies through constructors. No module-level mutable state.
- Pydantic v2 models at boundaries (IPC, config, manifests, events); frozen dataclasses inside.
- Async code never blocks: no `time.sleep`, no synchronous file or network I/O in async functions.
- Errors are explicit: use the project exception hierarchy in `packages/orvane/common/errors.py`; never return `None` to mean failure.
- Small functions, clear names, docstrings on every public function (Google style).
- Structured logging through `packages/orvane/common/log.py` (which redacts secrets). Never `print`.

## Definition of done

- [ ] `make check` passes (lint, format, types, tests, coverage, security scan)
- [ ] Tests cover the happy path, edge cases and at least one failure path
- [ ] Safety-relevant code has a test proving the unsafe path is blocked
- [ ] Public functions documented; `docs/` updated if behavior changed
- [ ] Risk, reversibility and postconditions declared for any new tool
- [ ] No new dependencies without stating why and checking the license
