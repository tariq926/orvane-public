# Security Policy

Orvane controls a computer, so it is judged on safety first. This file is an outline that grows with the system; the full design is in [docs/blueprint.md](docs/blueprint.md) Section 13.

## Status

Pre-release. The project is developed privately and runs only on the maintainer's machine. There is no public deployment, Skill Hub or relay yet.

## Reporting a vulnerability

Report privately to the maintainer. Do not open a public issue. A private reporting channel and a 90-day coordinated disclosure policy will be published before any public release.

## Design commitments

- **The model never touches the OS directly.** Every action passes the policy engine, a capability token, verification and the Ledger.
- **Safety never depends on the model refusing.** Development uses a model with refusals removed; every control is enforced in code.
- **Untrusted content enters the planner only as handles** and is read only by a quarantined model with no tools.
- **Voice never authorizes tier 3 actions.** They need a real second factor.
- **Network listeners bind to loopback only.** There is no option to expose them.
- **Secrets never appear in logs, prompts, events or exceptions.**
- **The Ledger is append-only and hash-chained;** forgetting is done by destroying encryption keys.

## Threat model

To be written in Phase 3 (Glass), based on blueprint Section 13.5, and updated with every architecture change.
