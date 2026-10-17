---
title: Only three fixed liveness forms; no way to state an arbitrary temporal property
status: open
area: liveness
owner: null
filed: 2026-08-12
scope: L
verify: test
---

Source: gitlab.com/jorgeecardona/musil issue #2 (item 2 of four), filed 2026-08-12.

## MEASURED (in this repo)

`check_liveness` offers exactly three shapes, selected by keyword ([src/musil/liveness.py:62-96](../../src/musil/liveness.py#L62-L96)):

- default — `<>P` (eventually)
- `everywhere=True` — `[]<>P`
- `leadsto_from=Q` — `always (Q implies eventually P)`

plus `fair` / `fair_strong`. There is no `U` (until), `X` (next), `R` (release), `W` (weak until), no nesting, and no safety-LTL such as `always (p implies next q)`.

What already exists and would be reused: `_tarjan` ([src/musil/liveness.py:188](../../src/musil/liveness.py#L188)), `_fair_admissible` ([src/musil/liveness.py:163](../../src/musil/liveness.py#L163)), `_simple_cycle` ([src/musil/liveness.py:273](../../src/musil/liveness.py#L273)), `_bfs` and `_stem`. The three fixed forms are already implemented as three seedings of one shared ¬P-subgraph analysis ([src/musil/liveness.py:105-150](../../src/musil/liveness.py#L105-L150)).

## The split that matters, and it is not the one the upstream issue draws

The upstream proposal is "a small formula AST checked via the standard automata-theoretic route (product with a Büchi automaton)". That framing hides where the work actually is.

- **The search half is nearly free.** Given a Büchi automaton, the product with `Graph` and the fair-cycle search is the machinery listed above, already written and already tested.
- **The translation half is a project.** LTL → Büchi (LTL2BA / Gerth-Peled-Vardi-Wolper, or the tableau construction) is the part nobody writes in an afternoon, and getting it subtly wrong produces a checker that answers confidently and wrongly — the worst failure mode this repo recognises.

So this issue should not be picked up as one piece. INFERRED, and stated as inference: the cheap useful subset is likely one of

1. accept a caller-supplied automaton (states, transitions labelled by state predicates, accepting set) and do the product — all search, no translation; or
2. safety-LTL only (`[]`, `X`, `->` over a bounded horizon), which is a monitor rather than a Büchi product and needs no SCC search at all; or
3. keep the fixed forms and add the two or three that come up in practice (`U`, `W`) as further seedings of the existing analysis.

Which of those is worth building is not answerable from here — it needs a real property somebody wanted to state and could not.

## MEASURED 2026-08-13 — a survey for exactly that property, and it is not in the tree

Four places were searched for a property someone wanted and the three forms could not carry. Three came back empty; the fourth turned up a single instance, and a cheap one:

1. **The one adoption report in the tree.** `IDEAS.md` (written 2026-07-30 from verifying pymodelica's discrete layer — event iteration, FMI 3.0 calling sequence, an SSP co-simulation master) ranks five wants. Its temporal item is #2, and it is not an operator: `everywhere=True` was *documented* as `AG EF` and *implemented* as `AG AF`, and what it asked for was the wording plus a reachability primitive. Both landed (`reaches`, and the corrected docstring at [src/musil/liveness.py:75-83](../../src/musil/liveness.py#L75-L83)). The report asks for no operator that does not exist.
2. **Prose across `docs/`, `examples/`, `src/`.** Grep for `until`, `never again`, `as long as`, `within <n>`, `immediately`: every hit is either protocol narration that the model expresses as an action guard ("retransmits until it sees the bit echoed", `examples/alternating_bit.py`) or `Simulator.run(until=...)`, a stop condition rather than a formula. No property is stated in prose and left unchecked.
3. **Ghost variables — the tell — found exactly one, and it is cheap.** When a property language is too weak, the workaround is a history field carried in the state for no reason but to express the property. Across the 17 examples there is one: `Link.bad` in [examples/alternating_bit.py:60](../../examples/alternating_bit.py#L60) (and again at line 139 for the FIFO variant), written as `bad=s.bad or idx != s.r_idx` on delivery and read only by the invariant `{"in-order": lambda s: not s.bad}`. No guard reads it. The property it encodes is about a *transition* — "a delivery never hands up a frame out of order" — and musil invariants are predicates over a state, so the state has to remember. In LTL that is `always (deliver implies next in_order)`, one `X` away from statable directly.

   That is a real instance and it should be counted as one. It is also the weakest kind: the workaround cost **one boolean field**, it is local, and it reads clearly. Nothing else in the 17 needs one — TCAS's `reversed` and `ra_coordinated` look like history flags and are not, since guards read both ([examples/tcas.py:247-248](../../examples/tcas.py#L247-L248)).
4. **How the third form actually arrived.** `leadsto_from` is the precedent for adding one, and [docs/paper.md:401-411](../../docs/paper.md#L401-L411) records why: the platform case study's I5 ("no resource stuck in a transient state") *is* `placed ~> running`, and the paper says outright that each capability "was added because faithfully modeling the real system required it". No system has since forced a fourth.

INFERRED, and cheaper than the split above suggests: `P U Q` would be a fourth seeding, not a Büchi product. Take `bad = P ∧ ¬Q`, seed from the initial states, and the existing analysis answers it, with one addition — an edge from a `P ∧ ¬Q` state to a `¬P ∧ ¬Q` state is a violation (P broke before Q arrived), which is one predicate test inside the loop at [src/musil/liveness.py:128-130](../../src/musil/liveness.py#L128-L130). `W` (weak until) is the same thing minus the fair-cycle case. So option 3 is perhaps half a day.

That makes the cost argument weaker and the demand argument decisive: the work is small, and the total demand the tree can show for it is one boolean field in one example. Note also that the one instance found wants `X`, not `U` — so option 3 as the issue states it (`U`, `W`) would not have removed it. The measurement does not settle the issue, it moves it: from "is this affordable" to "does anyone want it", which is a decision, not a search.

## Done

Either a landed subset with the property that motivated it named in the CHANGELOG, or a recorded decision that the three fixed forms plus fairness are enough and why. What must NOT happen is a half-built LTL layer that accepts formulas it silently mis-translates.

`verify: test` — whichever subset lands, the evidence is a property that fails with a lasso counterexample and passes after the model is fixed.

## Deliberately NOT doing

- **Not starting with the AST.** Designing `Not/And/Or/Next/Until/Always/Eventually/Release` first commits to the translation being written, which is the expensive half, before anyone has shown a property they needed it for.
- **Not touching the existing three forms** until a general layer is real. They are documented, tested, and correct; making them sugar over an unfinished general path would trade working code for a refactor.
- Blocked on nothing, but it should not be picked up ahead of [[12-08-2026-a-green-check-cannot-say-whether-an-action-was-ever-enabled-or]], which is smaller and pays off immediately.