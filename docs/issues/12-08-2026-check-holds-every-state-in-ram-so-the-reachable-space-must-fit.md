---
title: check holds every state in RAM, so the reachable space must fit in memory
status: open
area: core
owner: null
filed: 2026-08-12
scope: M
verify: inspect
---

Source: gitlab.com/jorgeecardona/musil issue #2 (item 4 of four), filed 2026-08-12. Ranked last there and last here.

## MEASURED (in this repo)

- `check` keeps `seen: set[S]` of whole states plus `parent: dict[S, tuple[S, str] | None]` for trace reconstruction ([src/musil/core.py:172-173](../../src/musil/core.py#L172-L173)), and `explore` keeps `seen: dict[S, list[tuple[str, S]]]` — every state *and* its out-edges ([src/musil/core.py:270](../../src/musil/core.py#L270)). Memory is O(states + transitions) in full Python objects.
- The only bound today is `max_states`, default 1,000,000 ([src/musil/core.py:152](../../src/musil/core.py#L152)), which reports `truncated=True` with `ok=True` ([src/musil/core.py:213](../../src/musil/core.py#L213)).

So the constraint is real: past roughly a million frozen-dataclass states the process is the limit, and hitting the cap yields a green result that proved nothing.

## MEASURED 2026-08-13 — the measurement the "Done" section asked for

Model: `examples/leader_election.py` re-parameterised by `N` and `MAX_TERM` (the example pins N=3, MAX_TERM=2 = 681 states). State is two N-tuples plus a `frozenset` of `(term, voter, candidate)` ballots — a realistic frozen-dataclass state, not a synthetic counter. Threshold is the majority. One child process per data point, `resource.setrlimit(RLIMIT_AS, 4 GiB)` so a runaway dies instead of thrashing. Python 3.13.14, 30 GB machine.

`check` (holds `seen` + `parent`):

| N | MAX_TERM | states | peak RSS | bytes/state | secs |
| --- | --- | --- | --- | --- | --- |
| 3 | 3 | 10,396 | 7.5 MB | 756 | 0.3 |
| 3 | 4 | 152,603 | 119 MB | 818 | 4.6 |
| 3 | 5 | 1,000,000 (**cap**) | 913 MB | 957 | 38 |
| 3 | 6 | 3,000,000 (cap raised) | 2,989 MB | 1,045 | 84 |
| 3 | 6 | **MemoryError** at the 4 GiB rlimit | — | — | 119 |

`explore` (adds the out-edges, and is what `check_liveness` runs):

| N | MAX_TERM | states / edges | peak RSS | bytes/state | secs |
| --- | --- | --- | --- | --- | --- |
| 3 | 4 | 152,603 / 287,682 | 262 MB | 1,798 | 5.9 |
| 3 | 5 | 1,000,000 (**cap**) / 1,801,782 | 1,810 MB | 1,898 | 38 |

Four things follow, and the first two change how the issue should be read:

1. **A state costs about 1 KB in `check` and about 1.9 KB in `explore`.** So the default `max_states = 1,000,000` is roughly **0.9 GB** for `check` and **1.8 GB** for `explore`/`check_liveness`. On any machine with a few GB free the *cap*, not RAM, is what stops a sweep — the cap is doing the job the issue title attributes to memory.
2. **Past the cap the failure mode is an uncaught `MemoryError`, not a `Result`.** Raising `max_states` to escape a truncated run buys a traceback rather than a verdict. That is a worse ergonomic than the truncated green, and it is the concrete cost of "raising the cap just moves where the process dies".
3. **Time arrives with memory, not after it.** ~26–36k states/sec on this model: the 1M-state cap is 38 seconds. Filling 30 GB would be ~30M states and ~15 minutes of pure BFS, before any invariant work.
4. **Under symmetry reduction, time binds long before memory does.** N=3, MAX_TERM=4: the full sweep is 152,603 states in 4.6 s (33k states/s); the same run under `canonical_by_permutations` is 25,521 states in 18.2 s (1.4k states/s). Reduction bought the expected 6× (=3!) in states and cost **4× in wall-clock**. Reaching 1M *reduced* states — still only ~1 GB — would take about 12 minutes, and 30 GB about 6 hours. The reduced sweep runs out of patience roughly an order of magnitude before it runs out of RAM.

**Answer to the question the issue asked**: no model here exhausts memory under symmetry reduction, and the reason is not that the models are small. It is that the reduction's own per-state cost (N! relabels, each rebuilding the state) makes the reduced sweep slow enough that the clock is the wall. A bitstate mode removes the memory wall and leaves the time wall exactly where it is.

## Why it is ranked last anyway

The upstream proposal is SPIN-style bitstate/hash-compaction: store `hash(state)` instead of the state, accept a quantified miss probability. Two problems with that as the *next* thing:

1. **It makes the answer approximate, and musil's whole claim is exhaustiveness.** A passing bitstate run is evidence, not proof. That is a legitimate mode, but it is a second kind of result that every docstring saying "every reachable state" would need to be qualified against — and the register already carries one deferred decision of that shape ([[12-08-2026-decide-whether-probabilistic-dtmc-mdp-checking-belongs-in-musil-at-all]]).
2. **It also breaks the counterexample.** `parent` maps state → predecessor; with only hashes stored there is nothing to reconstruct a trace from. `Result.trace` is the thing that makes a musil failure actionable, and a mode that returns "violated, no trace" is a large ergonomic step backwards. INFERRED, not measured: this is a design consequence, not something observed running.

INFERRED and worth stating: the cheaper answers to the same pressure are exact and already partly in hand — symmetry reduction now has constructions to derive it ([[12-08-2026-symmetry-reduction-can-be-validated-but-not-derived-no-way-to-explore]], landed), and partial-order reduction is the documented next lever (REDUCTION_NOTES.md). Both shrink the space without weakening the claim. Bitstate is what you reach for when those are exhausted, and there is no measurement in this repo showing they are.

## Done

Either a recorded decision that bitstate is not wanted and why, or — if it is built — `check(..., bitstate=True, hash_bits=...)` that reports an estimated coverage/collision figure and renders its result in a form that cannot be mistaken for a proof, with the trace limitation stated in the docstring rather than discovered.

Before either: a measurement. A real model that exhausts memory under symmetry reduction, named, with its state count. Without one this is a feature for a problem nobody in this repo has hit.

**That measurement was taken on 2026-08-13 (section above) and found no such model** — not because the models are small, but because the reduction costs enough per state that wall-clock binds an order of magnitude before RAM. So what is left is the decision, and the measurement argues for "no": bitstate removes a wall that is not the one being hit.

`verify: inspect`.

## Deliberately NOT doing

- **Not building it now.** No measured instance of the problem exists here.
- **Not raising `max_states`.** The cap is a runaway guard, not a memory strategy; raising it just moves where the process dies.