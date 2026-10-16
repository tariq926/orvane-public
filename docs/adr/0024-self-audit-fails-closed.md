# 0024: The security self-audit runs at every start and fails closed

**Status:** accepted
**Date:** 2026-10-17

## Context

U21 says the most damaging agent incidents came from configurations users did not notice:
- exposed ports;
- readable key files;
- a policy loosened by mistake.

Orvane already refuses non-loopback binds in code. A self-audit covers what code cannot prevent
on its own: file permissions, process privilege, keychain state, policy files, model integrity.

## Decision

- **Pure checks over gathered facts.** `audit(facts) -> AuditReport` in
  `orvane.glassbox.self_audit` is a pure function. Probes for `/proc`, permissions, the keychain,
  the modes file, the Ledger-derived state and models live in `orvane_daemon.doctor`, so the
  checks are tested without the machine.
- **The daemon audits before serving.** After binding (so its real sockets are inspected) and
  cancelling the Outbox, it runs the quick audit, which skips model hashes.
  - **Any FAIL stops it** before it serves a request. There is no flag to continue, as U21 has
    no "exposure mode".
  - **Warnings are logged** and published as the health badge.
- **The full audit, with hashes, runs on request** (`GET /v1/doctor/security`,
  `orvane doctor --security`).

## Consequences

- A misconfiguration such as world-readable `ledger.db` stops the daemon, with the exact `chmod`
  to run. That is deliberate friction.
- New checks are added as one function and one facts field each.
