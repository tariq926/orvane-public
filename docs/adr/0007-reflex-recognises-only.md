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
- **Templates, not regular expressions; counted work.** Pack authors write a small template
  language (words, optional and choice groups, slots) that Orvane parses and matches with
  memoisation. Every unit of matching work, including fuzzy app-name comparison, is charged to a
  per-utterance budget. Fuzzy comparison is a banded edit distance rather than `difflib`, whose
  cost on repetitive text cannot be charged in advance; each edit-distance cell costs the same
  whatever the text, so charging cells plus calibrated fixed costs per call and row tracks time;
  a character-count lower bound skips most names before any distance is computed. Exhausting the budget declines the utterance
  (`TOO_COMPLEX`), so latency is bounded whatever packs or app lists hold.
- **Decline rather than guess.** If any two readings of an utterance disagree (two intents, two
  slot readings, or an app name close to two apps), the result is `AMBIGUOUS` and the utterance
  falls through to cognition, which can ask.
- **The safety net is built in and exact.** "stop" and "cancel" are compiled into code under the
  language tag `und`. Pack control phrases must be plain words, so every other template can be
  checked against them and their repetitions exactly. Control phrases are matched first from a
  table keyed by primitive root, so "stop" and "stop stop" always mean the same. `Phrase` and
  `GrammarPack` enforce these rules when constructed.
- **Trust is explicit; a bad community pack is left out, never fatal.** `Reflex` takes trusted
  packs (Orvane's own) and community packs separately and loads them in that order, each checked
  against those before it. A trusted pack failing the checks raises (a defect). A community pack
  whose phrase could match a control phrase or repetition, whose control phrase an accepted phrase
  matches, that gives one root both control meanings, repeats a language, exceeds the limit or is
  too complex to check is rejected and reported, blaming the pack that introduced the conflict.

## Consequences

- Adding an intent is a code change with review, never a pack change.
- Packs that phrase badly fail loudly at load with content-free, located errors.
- Ambiguity costs a model call, never a wrong action. Reflex coverage (target 60 percent of
  everyday commands) is traded for determinism where they conflict.
- App resolution depends on the platform listing short names; the resolver itself never guesses.
