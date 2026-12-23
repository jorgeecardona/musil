---
title: No way to replay allowed transitions and refused actions of a model on a real store
status: done
area: conformance
owner: null
filed: 2026-12-23
fixed_in: 4d88dfb
needs:
  - MU-13
scope: "?"
verify: test
---

Start after the MU-12 acceptance example (pm priority).

Today: `generate_traces` + `replay`/`areplay` (src/musil/conformance.py) produce only allowed transitions, and `replay` reuses the same `start` object for every trace (`real = start if restart`), so a mutable store is not reset.

Design (lead):
1. A function in `musil.conformance` that takes the model and a `make_store()` factory returning a clean store in the initial state. A new store per sequence.
2. Each sequence runs through `musil.machine.Machine`: the shortest path to a state, then either one allowed transition, or one action name that is not enabled there.
3. A refused action must raise `Refused` and leave the stored state unchanged.
4. Stop at the first difference and report it (reuse `Divergence` / `ConformanceResult`).
5. Async variant for `AsyncStore`, same loop, as `areplay` does.
6. Add to `musil.conformance.__all__`. Nothing new at the top level.

Not covered: application code that does not use `Machine`; concurrent writers.

Done when: a test with a deliberately wrong store (not reset-safe `compare_and_set` or a lossy `load`) fails and names the first differing step; a correct store passes.