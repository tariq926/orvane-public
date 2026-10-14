# 0007: The reflex layer recognises; code defines meaning, packs only phrase it

**Status:** accepted
**Date:** 2026-10-14

## Context

The reflex layer (U2) handles common commands with no model, in under 100 ms. Its grammars come
from language packs, which communities contribute (blueprint Section 20) and which are therefore
untrusted. It is also the safety net: "stop" and "cancel" must never depend on a model (U18
detects them in the audio engine too). Speed tempts a shortcut: letting a matched phrase call the
OS directly.

## Decision

- **Recognise, never act.** `Reflex.match` returns a typed intent or declines. Intents take the
  same path as a model's plan: policy, capability token, action, verify, Ledger (invariant 1).
- **Meaning lives in code.** `orvane.reflex.catalog` defines every intent and the type of each
  slot. A pack maps phrase templates to those intents and cannot add an intent, change a slot's
  type, or widen what a slot accepts.
- **Templates, not regular expressions.** Pack authors write a small template language (words,
  optional and choice groups, slots) that Orvane parses and matches with memoisation, so work is
  bounded whatever a pack contains.
- **Decline rather than guess.** If any two readings of an utterance disagree (two intents, two
  slot readings, or an app name close to two apps), the result is `AMBIGUOUS` and the utterance
  falls through to cognition, which can ask.
- **The safety net is built in and exact.** "stop" and "cancel" are compiled into code under the
  language tag `und`. Pack control phrases must be plain words, so every other template can be
  checked against them exactly: a pack whose phrase could match a control phrase is refused, as is
  one phrase naming both control intents.

## Consequences

- Adding an intent is a code change with review, never a pack change.
- Packs that phrase badly fail loudly at load with content-free, located errors.
- Ambiguity costs a model call, never a wrong action. Reflex coverage (target 60 percent of
  everyday commands) is traded for determinism where they conflict.
- App resolution depends on the platform listing short names; the resolver itself never guesses.
