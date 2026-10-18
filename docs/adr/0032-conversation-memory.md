# 0032: Short-term conversation memory, kept U7-safe

**Status:** accepted
**Date:** 2026-10-18

## Context

The planner planned every request on its own. In a live conversation the user said "I'm in the
ADC headquarters, the one for Microsoft in Nairobi. I heard they are shutting down. Can you
verify that?", and Orvane searched and confirmed it; the next request, "Why are they shutting
down?", got "could you clarify who you are referring to?".

The planner is privileged: untrusted content reaches it only as handles (blueprint U7, ADR
0029). Copying the earlier conversation into its prompt would break that, because Orvane's
replies hold untrusted text: the search answer above was written by the quarantined model from
web pages and shown to the user, and the planner never saw it.

## Decision

- **`Conversation`** (`orvane_daemon.conversation`) keeps the current session's last 8
  exchanges, in memory only. A quiet spell of 15 minutes, a new session, `orvane forget` of the
  session, or a restart starts afresh. The Ledger remains the record.
- **An exchange holds only trusted text:**
  - *said*: the user's own words;
  - *did*: Orvane's own account of the turn, in the third person. A planner reply is kept as
    the planner wrote it, with handles named by their Orvane-written labels and never filled
    in. A read or search becomes "Orvane searched the web for "<the planner's query>" and showed
    the user the answer". An action becomes the tool and how it ended ("Orvane ran notes.create:
    done", "... asked the user to approve ...; it has not run"), with no arguments or preview
    text, which can carry untrusted content. Explain-Why answers are not repeated.
- **Given as a record, not as turns.** The exchanges go into the new request (`user_turn`), set
  apart as "the conversation so far (a record for context, not a request)", and one fixed system
  line says to use it for what *they*, *it* or *that* mean, never to reply in its words, and to
  call tools again. The system prefix stays fixed, so the prompt cache still holds it.
- Routine steps are not remembered separately; the request that ran the routine is.

## Why a record and not earlier messages

The first version gave the exchanges back as the user's and the assistant's earlier messages.
Live, with Gemini, the planner understood the follow-up but answered "I searched the web for
'... reasons' and showed the user the answer" without calling a tool: it continued its own
earlier lines, which is a false claim of an action. As a third-person record, the same request
made a real `web_search` for "Microsoft Africa Development Centre Nairobi closure reason why",
with Gemini and with the local Qwen 4B model, and the local run answered with the reason.

## Consequences

- Follow-ups work in a conversation, by voice or typed, across both models.
- Answers Orvane looked up are not remembered in content; a follow-up that needs their facts
  looks them up again. This costs a search, and keeps web text out of the planner.
- Requests grow by at most about 8 x 1,000 characters.
- `tests/safety/test_memory_injection_safety.py` reads an injected page in one turn and checks
  that none of it reaches the next turn's planner request or the conversation, both when the
  answer was shown at once and when the planner replied with its handle.
