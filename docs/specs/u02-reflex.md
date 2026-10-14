# U2: Reflex layer

**Phase:** P1 · **Upgrades touched:** U2, U18 (safety net groundwork), Section 20 (language packs)

## Behavior

The reflex layer turns a short user utterance (typed, or a transcript of the user's own speech)
into a typed intent with no model, deterministically, or says it does not recognise it so the
utterance falls through to cognition (U3). It only *recognises*; it never acts. Every intent it
produces goes through the same path as a model's plan: policy, capability token, action, verify,
Ledger.

First intents (sdlc Phase 1): stop, cancel, undo, what time is it, set volume to a level, volume
up, volume down, mute, unmute, open an app.

- **Determinism over coverage.** When an utterance could mean two different things (two intents,
  two slot readings, two apps), the reflex layer declines with `AMBIGUOUS` instead of picking one.
  It never guesses an app: a name must resolve to exactly one known app or alias.
- **Safety net.** "stop" and "cancel" are built into code for every language. They work even if
  no language pack loads, and no pack can remove them or reuse their phrases for another intent.
  The panic phrase (Phase 3) joins them.
- **Language packs supply phrasings only.** A pack maps phrase templates to intents defined in
  code. What an intent means, and the type of each slot, is fixed in code, so a pack cannot turn
  "volume up" into a file move or widen a slot. Phrases from all loaded packs are matched
  together, which supports code-switching; conflicting matches are `AMBIGUOUS`.

## Contract

- Not a tool and holds no capability. Produces `ReflexMatch(intent, language)` or
  `Unmatched(reason)`; never raises for user input.
- Input text is the user's own; it is never put into a privileged prompt by this layer.
- Latency: bounded work per utterance (below), well under the 100 ms budget on the floor tier.

## Design

| Module | Responsibility |
|--------|----------------|
| `orvane.reflex.normalize` | `normalize(text) -> Tokens \| None`: NFKC, casefold, drop apostrophes, other punctuation to spaces, bounded length |
| `orvane.reflex.intents` | `IntentKind`, slot signatures, intent value types (`Stop`, `SetVolume`, `OpenApp`, ...) |
| `orvane.reflex.grammar` | Template language: parse, compile, match into slot readings |
| `orvane.reflex.apps` | `AppEntry` (an id and up to 8 names), `AppResolver` snapshot (aliases, then exact, then fuzzy with a margin) |
| `orvane.reflex.packs` | `GrammarPack` loaded from YAML through `orvane.common.documents`; built-in control phrases |
| `orvane.reflex.matcher` | `Reflex.match(utterance) -> ReflexMatch \| Unmatched` |
| `orvane/reflex/intents/en.yaml` | English pack |

**Template language.** Written by pack authors, parsed by Orvane; never a regular expression, so
a pack cannot cause catastrophic backtracking.

- `word` matches one normalised token; `[a|b c]` optionally matches one alternative; `(a|b c)`
  matches exactly one alternative; `{slot}` captures a slot. Groups do not nest.
- Slots and their types come from the intent: `level` is a whole percent `0`..`100` (`50` or
  `50%`), `app` is one to four tokens resolved by `AppResolver`.
- A template must use exactly the slots its intent declares, each once.

**Matching.** Each template is matched over the token list with memoised positions, so work is
bounded by templates × tokens × slot width. Every distinct complete reading is resolved to an
intent; one distinct intent across all templates and packs is a match, more is `AMBIGUOUS`, none is
`NO_MATCH`. A slot whose words cannot fill it (`101`, an unknown app) drops that reading; an app
name that fits several apps makes the utterance `AMBIGUOUS`. Utterances longer than 256
characters or 32 tokens are `TOO_LONG` (not commands).

**App resolution.** Each app has an id and up to eight names (display name, short name, generic
name), so "firefox" finds "Firefox Web Browser" when the platform lists both. Order: learned
aliases (exact phrase, e.g. "my editor"), then any exact name, then fuzzy name similarity
(`difflib` ratio, deterministic) of at least 0.85 with a lead of at least 0.1 over the best
*other* app. Names scoring below 0.75 cannot affect the outcome and are skipped with difflib's
cheap upper bounds. The resolver is an immutable snapshot of at most 2,048 apps and 512 aliases;
the platform layer rebuilds it when apps or aliases change.

**Measured** (2,003 apps, English pack, one core): words-only commands about 0.1 ms; app names
that need fuzzy matching up to about 16 ms.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** language packs (community-contributed in Section 20). They are loaded with
   the strict document loader, bounded in size and count, can only phrase intents defined in
   code, cannot use regular expressions, and cannot shadow stop or cancel. The utterance itself is
   bounded before any matching.
2. **New sinks:** none. The layer returns values; acting is downstream.
3. **Worst hijacked action:** a malicious pack phrasing "volume up" as `open {app}`; the user sees
   an app proposal that still goes through policy, and the pack review (Section 20) catches it.
   A pack cannot make stop or cancel do anything else.
4. **Data leaving the machine:** none.
5. **Undo / forgetting:** not applicable; the layer stores nothing.

## Proof

- Normalisation: case, width and accent-composition variants agree; apostrophes and punctuation
  are handled; over-long input is refused before tokenising work.
- Templates: each construct parses; malformed templates (unbalanced or nested groups, empty
  alternatives, unknown or repeated slots, missing slots, slot inside a group) are refused
  without quoting the pack.
- Matching: every English phrase in the pack matches its intent; optional and alternative groups;
  percent bounds; two slot readings or two intents are `AMBIGUOUS`; trailing words are
  `NO_MATCH`.
- Apps: alias beats name; exact name; fuzzy within threshold; close runner-up is unresolved;
  unknown app falls through.
- Safety net: stop and cancel match with no pack loaded; a pack that reuses a control phrase or
  targets an unknown intent is refused.
- Bounds: a template that takes exponential time without memoisation (19 groups over 31
  tokens) finishes at once; with memoisation disabled it does not finish in 10 seconds.
