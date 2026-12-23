---
title: No way to force an application to change modelled state only through the checked actions
status: done
area: conformance
owner: null
filed: 2026-12-22
fixed_in: 2c014c1
needs:
  - MU-12
scope: "?"
verify: test
---

check() proves things about the model only. Nothing stops the application code from differing from it.

Seen (read, not measured):
- PaaS builds status models from the `ALLOWED` table that `TransitionService.apply` enforces (packages/api/src/paas/api/services/transitions.py:50-53). `repositories.py` also assigns `.status =` directly at lines 382, 4210, 4639, 4886, 7366; not checked whether those entities have a table.
- At most 5 PaaS files replay a model against code (`replay(`), 2 check observed states, out of 324 files that import musil.
- Tyko's tyko-server model tests (e.g. tests/test_anonymous_access_model.py) are hand-written copies of the code.
- Today musil offers conformance.replay, refine.check_refinement and musil.fsm. All are tests or after-the-fact reports.

Proposed, for the lead to design:
1. One guarded write path: `machine.apply(action)`; a check fails on any other write.
2. Atomic store adapter (`UPDATE ... WHERE status = :from`).
3. Guard and write of one action in one transaction.
4. A test that fails when a model action has no code function, or the reverse.

Not covered: networks, timeouts, other machines, which stay tests.

Done when: in an example application, a write that bypasses the model fails CI, and a refused transition raises.