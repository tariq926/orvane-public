# 0002: Ledger cryptography

**Status:** accepted
**Date:** 2026-10-14

## Context

The Ledger encrypts each payload with a per-subject key and forgets data by destroying keys
(blueprint U1). We need an authenticated cipher, a way to bind each ciphertext to the event it
belongs to, and a safe home for the root key.

## Decision

- **Cipher:** ChaCha20-Poly1305 from `cryptography` (Apache-2.0 OR BSD-3-Clause), with a random
  96-bit nonce per message. It is constant-time in software, which matters on CPU-only machines
  without guaranteed AES instructions.
- **Associated data:** every ciphertext is bound to `(purpose, event id, key id)`. A payload copied
  into another event, or an undo record swapped with a payload, fails authentication.
- **Key hierarchy:** one 256-bit master key in the OS keychain via `keyring` (MIT), under service
  `orvane`, entry `ledger-master-key.v1`. Subject keys are random 256-bit keys stored in the Ledger
  database, wrapped (encrypted) by the master key with the key id as associated data.
- **Nonce budget:** subject keys rotate at least daily, so each key encrypts far fewer than the
  2^32 messages at which random 96-bit nonces become a concern.
- **PyNaCl is not used.** Its `SecretBox` has no associated data, and one cryptography library is
  easier to audit than two.

## Consequences

- Losing the keychain entry makes every encrypted payload unreadable. That is the intended
  behavior for "forget everything", and backup tooling must treat the master key as essential.
- Hashing covers ciphertext, so verification never needs keys and keeps working after shredding.
