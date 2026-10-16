# Kill switch, stop, panic phrase and safe mode (Phase 3, increment 3.4)

**Phase:** P3 Glass · **Upgrades:** U8 (kill switch), U19 (Outbox cancel) · **Catalog:** 59

## Behavior

Three controls. **No model is ever involved**: the phrases are reflex control phrases (matched
exactly, in every language, before any other intent), the key comes from the audio process, and
the commands are typed.

| Control | Triggers | Does |
|---|---|---|
| **Stop** | "stop", "cancel"; the stop key (Esc, Meta+Esc); `orvane stop` | Silences speech and drops the current reply; refuses every action asked for before it; cancels everything in the Outbox; revokes outstanding capability tokens |
| **Panic** | "panic", "emergency stop"; `orvane panic` | Everything Stop does, then turns **safe mode** on |
| **Resume** | `orvane resume` only (typed) | Turns safe mode off |

**Every action asked for before a stop is refused.** The `Brake` keeps a stop epoch. A request
remembers the epoch at which it began (`since`), and the gateway refuses it with `StoppedError`
if a stop came in between. For example, the planner was still thinking when the user said
"stop": its tool call is refused instead of running a moment later.

An action already inside its handler finishes and is verified. Interrupting an OS operation
half-way would leave it half-done, which is worse than letting it end. Its result can still be
undone.

**In safe mode the gateway refuses every action except undo** (`SafeModeError`). Undo stays
open, so the user can reverse what happened before the panic. Held actions are never committed
in safe mode; the timer cancels instead.

**Safe mode lasts until a typed resume.**
- **It survives a restart.** Safe mode is the latest of `safety.panic` and `safety.resume` in
  the Ledger, so a panic outlives a crash.
- **Voice cannot resume.** `resume` with any source but typed raises `SafetyError`. Like tier 3
  confirmation, it needs a factor a cloned voice cannot supply (AGENTS.md invariant 8).

**Every control is recorded.** `safety.stop`, `safety.panic` and `safety.resume` record the
source (voice, key or typed) and how many held actions were cancelled. Their metadata is
structural only.

**What the user is told:**

| Outcome | Said / printed |
|---|---|
| Stop, nothing waiting | "Stopped." |
| Stop, N cancelled | "Stopped. I cancelled N waiting actions." (singular for one) |
| Panic | "Safe mode is on. Everything is stopped. Type orvane resume to continue." |
| Refused in safe mode | "Safe mode is on, so I won't do that. Type orvane resume to continue." |

**Speech is silenced from any source.** A stop or panic from the key or a typed command also
makes the voice session stop speaking now. A spoken one is already the current turn, so its
reply is spoken.

## Proof

- `tests/unit/glassbox/test_kill_switch.py`:
  - the epoch refuses stale requests and lets new ones through;
  - stop and panic cancel the Outbox, revoke tokens and record events;
  - safe mode refuses all but undo, survives a restart, and is resumed only from typed;
  - listeners are told, with the source.
- `tests/unit/glassbox/test_outbox.py`: a held action is cancelled, not committed, in safe mode.
- `tests/unit/reflex`: "panic" and "emergency stop" are control phrases in every pack;
  "don't panic" is not.
- `tests/integration/test_daemon_utterance.py`:
  - "stop" said during a delete countdown cancels it, with no model;
  - "panic", then any request, is refused;
  - a planner tool call arriving after a stop is refused.
- `tests/unit/voice/test_session.py`: the stop key asks the daemon to halt; an outside stop
  silences speech.
- `tests/safety/test_kill_switch_safety.py`:
  - the panic phrase cancels everything in the Outbox (Phase 3 exit criterion);
  - voice cannot resume;
  - nothing commits in safe mode;
  - a restart keeps safe mode.

## Threat check (sdlc 6.2)

1. **Untrusted input:** none new. The control phrases are fixed, and the commands are
   authenticated loopback calls.
2. **New sink:** none. Stop and panic only reduce what can happen.
3. **Worst case from a hijacked model:** it cannot trigger stop or panic (they are not tools)
   and cannot lift safe mode. A planner tool call arriving after a stop is refused.
4. **Data class:** the `safety.*` events are PUBLIC and structural (source, count). No user
   content.
5. **Undo:** stop and panic cancel the Outbox (each held action is put back). Safe mode keeps
   undo open.

## Limits and follow-ups

- **No panic hotkey yet.** It needs a new audio protocol message in both the Python and Rust
  audio engines (Phase 2b parity). The panic phrase and `orvane panic` cover it until then.
- **Missions are not paused,** because they don't exist yet (U10, Phase 8).
- **Revoking client sessions** applies to capability tokens only. Channel and mesh sessions
  arrive in Phases 5 and 12.
