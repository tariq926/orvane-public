# 0029: The planner works with handles, and a shipped flow policy decides where they may go

**Status:** accepted
**Date:** 2026-10-17

## Context

Blueprint U7 adopts the dual-LLM and capability approach (CaMeL):
- **The privileged planner** never reads untrusted content. It plans over opaque handles.
- **A quarantined model** reads the content and returns typed values.
- **A deterministic interpreter** applies a flow policy before anything acts.

The quarantine side exists (ADR 0006). This decides the planner-side contract.

## Decision

- **Handles are whole arguments.** A planner argument is either its own trusted literal or
  exactly one handle reference. Interpolating handles into strings, or nesting them, is refused
  rather than given a combined taint. Mixing makes the provenance shown to the user ambiguous,
  and no tool needs it.
- **Sinks are declared per argument in the manifest,** next to risk, reversibility and the
  postcondition, from a closed set. An argument without a declared sink cannot be registered.
- **The policy ships with the code.** `flow_policy.yaml` is package data, not user
  configuration, so a changed config file cannot loosen it. The code also has a floor:
  - `path`, `shell` and `payment` refuse untrusted values whatever the file says;
  - tier 2 and 3 tools turn an allowed untrusted flow into a confirmation.
- **Provenance travels with the invocation** to the gateway. The gateway alone opens approval
  cards, and it explains the source in fixed words that Orvane wrote, never in text from the
  source.
- **Planner literals are trusted.** The planner's context holds only trusted text and
  Orvane-written handle labels, so its literals are trusted by construction. The structural
  test of invariant 2 keeps it that way.

## Consequences

- A prompt-injected page can at most propose values that the user then sees with their source.
  It can never place one in a file path, command or payment.
- Adding a tool means classifying each argument. The tests catch a missing classification.
- Interpolation, such as building a file name from a page's title, needs a typed quarantine
  output and the user's confirmation. That is deliberate friction.
