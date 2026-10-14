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
  no language pack loads, and no pack can shadow them. An utterance that is a control phrase, or
  one control phrase repeated ("stop stop", "Stop! Stop!"), is that control intent: control
  phrases are keyed by primitive root, so a phrase and its repetitions always share one meaning
  and no pack can make "stop stop" mean cancel. The panic phrase (Phase 3) joins them.
- **Language packs supply phrasings only.** A pack maps phrase templates to intents defined in
  code. What an intent means, and the type of each slot, is fixed in code, so a pack cannot turn
  "volume up" into a file move or widen a slot. Phrases from all loaded packs are matched
  together, which supports code-switching; conflicting matches are `AMBIGUOUS`.
- **Trust is explicit; a bad community pack is left out, not fatal.** `Reflex(trusted=...,
  community=..., apps=...)` loads the built-in pack, then trusted packs (Orvane's own, reviewed),
  then community packs, each checked against those loaded before it, so trusted packs always win.
  A trusted pack that fails the checks is a defect and raises. A community pack that would break
  the safety net, repeats a language, exceeds the pack limit or is too complex to check is
  rejected and reported (`Reflex.rejected_packs`), blaming the pack that introduced the conflict.

## Contract

- Not a tool and holds no capability. `Reflex.match(utterance)` returns `ReflexMatch(intent,
  languages)` or `Unmatched(reason)` with reason `NO_MATCH`, `AMBIGUOUS`, `TOO_LONG` or
  `TOO_COMPLEX`; it never raises for user input.
- Input text is the user's own; it is never put into a privileged prompt by this layer.
- Latency: every unit of matching work is charged to a per-utterance budget (below), which caps
  the worst case at tens of milliseconds on one core whatever the packs or app list hold.

## Design

| Module | Responsibility |
|--------|----------------|
| `orvane.reflex.normalize` | `normalize(text) -> Tokens` (raises `UtteranceTooLongError`), `tokenize`: drop apostrophes and invisible format characters, case-fold and NFKC until stable, other punctuation to spaces, drop marks stranded at a word's start |
| `orvane.reflex.catalog` | `IntentKind`, slot signatures, intent value types (`Stop`, `SetVolume`, `OpenApp`, ...), `build_intent` |
| `orvane.reflex.grammar` | Template language: `parse_template`, `Template.readings(tokens, budget)` |
| `orvane.reflex.budget` | `WorkBudget`, `UTTERANCE_BUDGET` |
| `orvane.reflex.apps` | `AppEntry` (an id and up to 2 names), `AppResolver` snapshot: `resolve_exact` (aliases, names), `resolve_fuzzy` |
| `orvane.reflex.packs` | `Phrase`, `GrammarPack` (validated when built), `parse_pack`, `load_pack`, `packs_in`, `bundled_packs`; built-in control phrases |
| `orvane.reflex.matcher` | `Reflex`, `ReflexMatch`, `Unmatched`, `PackRejection` |
| `orvane/reflex/intents/en.yaml` | English pack |

**Template language.** Written by pack authors, parsed by Orvane; never a regular expression, so
a pack cannot cause catastrophic backtracking.

- `word` matches one normalised token; `[a|b c]` optionally matches one alternative; `(a|b c)`
  matches exactly one alternative; `{slot}` captures a slot. Groups do not nest and cannot hold
  slots. A template needs at least one required word, and holds at most 24 elements (fewer than
  the 32 words an utterance may have, so every plain phrase can be said).
- Slots and their types come from the intent: `level` is a whole percent `0`..`100` in the digits
  of one script (`50`, `50%`), `app` is one to four words resolved by `AppResolver`.
- A template must use exactly the slots its intent declares, each once; `Phrase` re-checks this
  however it is built, and requires control phrases to be plain words.

**Matching.**

1. Normalise; more than 1,024 characters (checked first) or 32 words is `TOO_LONG`.
2. The utterance's primitive root (the shortest phrase whose repetition gives it) is looked up in
   the control table. This shortcut is exact because no other template may match a control
   phrase or any repetition of one within 32 words.
3. Every other template whose required words all occur in the utterance is matched with
   memoised positions, so its work is bounded by elements x tokens x alternatives.
4. Each captured app span resolves on its own: by alias or exact name, else by fuzzy similarity.
5. One distinct intent across all readings is a match; more, or any ambiguous app, is
   `AMBIGUOUS`; none is `NO_MATCH`. A slot whose words cannot fill it (`101`, an unknown app)
   drops that reading. So readings naming different apps disagree, and no pack can silence
   another reading by resolving exactly.

Work is charged to a 150,000-unit budget. A unit is one cell of a bounded edit distance, which
does the same constant work whatever the text; measured at 0.32 to 0.36 microseconds per unit
across short and long, random and repetitive inputs once fixed costs are charged too: 6 units per
edit-distance call, 3 per row, 16 per app name scored within the cutoff, 1 per distinct name
length (a whole length bucket out of reach is skipped), 2 plus one per distinct character for the
character-count bound, 10 plus one per four characters to count a spoken span, and 3 per
template state, group alternative or slot width. Each cost was measured at or below its charge. Exhausting the budget is `TOO_COMPLEX`. Pack conflict checks have
their own 600,000-unit budget per pack.

**App resolution.** Each app has an id and up to two names (display name and short name), so "firefox" finds "Firefox Web Browser" when the platform lists both. Exact resolution
tries learned aliases (an alias to an uninstalled app is unknown, never redirected to a
same-named app), then names. Fuzzy resolution scores `1 - d / max(len)`, with `d` the Levenshtein
distance of the whole phrase and name texts, in exact fractions: at least 0.85 with a lead of at
least 0.1 over the best *other* app. Names that cannot reach 0.75 can neither match nor make a
match ambiguous. Three filters, cheapest first, keep the work down: a length bucket out of reach
is skipped whole; a name whose character counts differ from the span's by more than the cutoff
is skipped (each edit changes the surplus or the deficit of characters by at most one); and the
remaining distances are computed only up to the cutoff (a banded Levenshtein that stops once a
whole row is beyond it). The resolver is an immutable snapshot of at most 256 apps
and 512 aliases, sized so an utterance can fuzzily resolve all its app spans within the budget: a
misspelled "open the X Y app" needs four. Desktops typically list 100 to 300 apps; with more, the
platform layer passes the most relevant (for example, the most recently used). The platform layer
rebuilds the snapshot when apps or aliases change. Distance counts a transposition as two edits,
so "obs studoi" for "OBS Studio" is 0.8 similar and declines.

**Measured** (one core, this development machine): commands without app names about 0.1 ms; app
names at the full 256-app catalog resolve in 1 to 4 ms, including names of up to three long
words and names clustered at the spoken length (the heaviest, a misspelled "open the libreoffice
impres app", spends about 15,000 units, a tenth of the budget). Only names built to resemble the
spoken one in both length and characters (near-identical names, low-entropy names over two
letters) need the full edit distance for every name; those catalogs, a hostile pack fitted to a
crafted utterance, and seven hostile packs of 128 exponential-shaped templates decline as
`TOO_COMPLEX` in 38 to 55 ms, while "stop" still matches at once.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** language packs (community-contributed in Section 20). They are loaded with
   the strict document loader, bounded in size and count, can only phrase intents defined in
   code, cannot use regular expressions, cannot shadow stop or cancel, and a bad pack is left out
   without disabling the others. The utterance itself is bounded before any matching, and all
   matching work is budgeted.
2. **New sinks:** none. The layer returns values; acting is downstream.
3. **Worst hijacked action:** a malicious pack phrasing "volume up" as `open {app}`; the user sees
   an app proposal that still goes through policy, and the pack review (Section 20) catches it.
   A pack cannot make stop or cancel (or their repetitions) do anything else, stop them from
   working, or knock out a trusted pack.
4. **Data leaving the machine:** none.
5. **Undo / forgetting:** not applicable; the layer stores nothing.

## Proof

- Normalisation: case, width, compatibility and accent-composition variants agree; apostrophes,
  invisible format characters and stranded marks are handled; over-long input is refused before
  tokenising; idempotent for every BMP code point in several contexts and under a property test.
- Templates: each construct parses; slots and required words are reported; malformed templates
  (unbalanced or nested groups, empty alternatives, unknown, repeated or missing slots, slot
  inside a group, no required word, over-size) are refused without quoting the pack.
- Packs: errors name source and location, never pack text, and are unchained; non-JSON input is
  refused cleanly; language tags are case-insensitive; `Phrase` and `GrammarPack` refuse invalid
  contents however they are built; file names must match languages.
- Matching: every English phrase matches its intent; percent bounds and scripts; two slot
  readings, two intents, or an exact and a fuzzy reading naming different apps are `AMBIGUOUS`
  (including when a hostile pack adds the exact reading); trailing words are `NO_MATCH`; bad
  community packs are reported and left out; a failing trusted pack raises; a community pack
  cannot knock out a trusted one.
- Apps: alias beats name; alias to an uninstalled app is unknown; exact name; any of an app's
  names; fuzzy within threshold, decided exactly at 0.85; close runner-up is ambiguous; fuzzy
  work is charged exactly (one unit less raises) and bounded by the cells within the cutoff;
  lengths out of reach cost one unit each.
- Edit distance: equals a textbook Levenshtein within the limit and `limit + 1` beyond it
  (property test), symmetric in result and work (equal-length texts are ordered canonically),
  never more work than the band, early exit. The character-count bound never exceeds the
  distance (property test, including transpositions) and is charged per distinct character.
- Safety net: stop and cancel match with no pack; repeated and disguised stop is stop; a pack that
  shadows a control phrase or a repetition of one, gives a phrase or its repetition two control
  meanings, or turns an accepted phrase into a control phrase is rejected, the right pack is
  blamed, and stop still works.
- Bounds: matching work for a template that is exponential without memoisation is counted and
  stays within states x alternatives; ordinary app commands, including misspelled four-span ones
  and catalogs whose names cluster at the spoken length, resolve at the full catalog; hostile
  packs and catalogs of near-identical names exhaust the budget and fall through as
  `TOO_COMPLEX` while stop still matches.
