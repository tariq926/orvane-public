# 0001: The kernel is the bottom layer

**Status:** accepted
**Date:** 2026-10-14

## Context

The blueprint places `data_classes.py` under `packages/glassbox/`. The Ledger (kernel) must know data
classes to refuse Secret data and to apply retention. If the kernel imported from `glassbox`, and
`glassbox` records its decisions in the Ledger, the two packages would depend on each other.

## Decision

`orvane.kernel` depends only on `orvane.common` and third-party libraries. Domain vocabulary the
Ledger needs (`DataClass`, `RetentionPolicy`, event identifiers) lives in `orvane.kernel`. Higher
layers (`glassbox`, `action`, `cognition`, `memory`) import it from there. The egress gate and data
classifiers stay in `glassbox` as the blueprint describes.

## Consequences

- Imports flow one way: `common` ← `kernel` ← everything else.
- `orvane.glassbox.data_classes` will not exist as a separate definition; the egress gate uses
  `orvane.kernel.data_classes.DataClass`.
