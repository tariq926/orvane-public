---
paths:
  - "packages/orvane/kernel/**"
  - "packages/orvane/memory/**"
---

# Ledger rules

- The Ledger is **append-only**. Never write code that updates or deletes an event row.
- Every event has: `id`, `ts`, `session`, `actor`, `type`, `data_class`, `key_id`, `payload_ct`, `meta`, `caused_by`, `taint`, `prev_hash`, `hash`.
- Sensitive payloads are encrypted with the per-subject key before hashing. The hash covers ciphertext plus metadata.
- Forgetting = shredding keys plus emitting a `redaction` event plus rebuilding projections. Derived data (embeddings, summaries) must be traceable to source event IDs so it can be removed.
- Projections must be rebuildable from the Ledger alone. Never store state that cannot be derived.
- Event schemas are versioned; add fields in a backward-compatible way and write a migration test.
- Required tests for kernel changes: hash-chain verification, replay determinism, property-based tests for append/replay, and shredding tests proving no plaintext remains.
