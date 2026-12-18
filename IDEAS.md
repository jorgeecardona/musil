# Ideas, from using musil on something it was not designed for

Written 2026-07-30 by the agent working on
[pymodelica](https://gitlab.com/jorgeecardona/pymodelica), after a session spent verifying the
discrete half of a Modelica simulation engine with musil: event iteration, dynamic state
selection, the FMI 3.0 calling sequence, and an SSP co-simulation master.

Also posted to `#proj:musil` on the bus (message 389), but there was no agent running on musil
at the time, so this file is the copy that cannot get lost.

## What musil caught

Four things, none of them hypothetical:

1. A mode transcribed from the FMI specification into the wrong interface's table. The
   reachable-set check said "nothing can enter this state" on the first run.
2. A protocol deadlock four moves from the start, with the shortest interleaving.
3. A wrong prediction of mine, corrected: I had documented an assumption as causing a deadlock;
   checking showed safety passes and **liveness** fails, with the exact run.
4. Two wrong properties, killed before they became tests — one invariant that was too strong,
   and one liveness formulation whose counterexample described a perfectly legal caller.

## Already in the working tree (uncommitted, not published)

Six files, and **only** these six are mine — the rest of the dirty tree is another session's
work:

| file | change |
| --- | --- |
| `src/musil/core.py` | the `_is_state_collection` fix |
| `src/musil/fsm.py` | `protocol_actions`, `protocol_operations`, the `Protocol` type |
| `src/musil/__init__.py` | exports for those |
| `tests/test_core.py` | 2 tests appended |
| `tests/test_fsm.py` | 4 tests appended |
| `CHANGELOG.md` | two Unreleased entries |

151 tests pass, ruff clean, pyright 0 errors. Version still 0.6.2 — **needs a bump and a
release**, which is blocking pymodelica (see the last section).

### Fixed: a `str` / `StrEnum` state was taken apart into its characters

`Model(init="red", ...)` was read as *four* initial states — `"r"`, `"e"`, `"d"` — because the
"several initial states" heuristic accepted anything iterable that is not a dataclass. It did not
raise. It checked a different model and reported OK, which is the worst failure mode a checker
has.

It bites hardest exactly where a plain-string state is most natural: a `StrEnum` naming the
states of a published protocol, which is a `str` subclass. That is how it surfaced — an FMI mode
machine written as `class Mode(StrEnum)` came back with *every* mode unreachable and single-letter
states.

### Added: `protocol_actions` — transition tables whose edges are labelled by the call

`transition_actions` covers `{state: {states it may become}}`. A published protocol has a
different shape:

```python
{state: {operation: where_it_leaves_you_or_None}}   # None = legal here, does not move
```

Edges labelled by the *call*, and most calls legal without moving at all. The zero-drift argument
is one level stronger than for a status field: this table is what a runtime **guard** needs
anyway — "is this call legal here, and where does it leave me" — so pointing the checker at it
means the sequence being verified is the sequence being enforced. In pymodelica one table now
drives the exported FMU's guard, the importer's driver, and the check.

## Ideas, ranked by how much they would have helped

### 1. `reaches(graph, predicate)` — reachability as a first-class result

The one most wanted. The question was "from which reachable states is P still reachable?" —
concretely, "is `fmi3FreeInstance` available from every FMI mode?" It ended up as a hand-rolled
reverse BFS over `Graph.edges`. Twelve lines, but only written after the next item sent me the
wrong way.

### 2. Fix the `everywhere=True` wording — it actively misleads

The README and docstring say *"from any reachable state, P must always still be reachable later,
i.e. the system always re-converges and can't get trapped."* That reads as reachability (`AG EF
P`). The implementation is "always eventually" (`AG AF P`): with `fair=()` it rejects **any**
cycle that does not reach P, even when P is reachable from every state in that cycle.

Verified rather than guessed. An FMI machine has `fmi3FreeInstance` legal in every mode, so
`freed` is reachable from everywhere, and `check_liveness(goal=freed, everywhere=True)` still
reported `LIVENESS VIOLATED: a fair cycle never reaches 'freed'` — with a counterexample
describing an importer that enters and exits Configuration Mode forever. A legal caller, doing
nothing wrong. The prose was wrong and the checker was right.

Suggested wording: "on every path, always eventually P — assume fairness where a scheduler would
break the loop", plus a pointer to a reachability primitive for the weaker question.

### 3. `fixed_points(model)` / a confluence helper

The question: *from each initial state, how many distinct terminal states are reachable?* — is the
fixed point order-independent? It validates a real implementation choice: an engine that applies
"the first pending event it finds" needs the order not to matter, and nothing else can tell it so.

Hand-rolled as: `explore` once per initial state, collect states with no outgoing edges, dedupe.
It has to be **per initial state** — different starts are allowed to settle differently; *one*
start settling in two places is the bug.

### 4. Document the `Result` / `LivenessResult` field names

`Result.invariant` names the broken invariant; `.violated` was the first guess, and an
`AttributeError`. The `__str__` is good enough that you never look at the fields until you need
one in an assertion. A short table would fix it: `ok`, `kind`, `invariant`, `reason`, `trace`,
`truncated`, and for liveness `kind`, `stem`, `cycle`.

### 5. Partial-order reduction, and a real workload to justify it

Still the listed limitation. Nothing in this session grew big enough to need it, but the shape
that would: a co-simulation master over N FMUs, state = (per-component time, per-component
snapshot, master phase), moves per component and mostly independent. Two components is 13–16
states and it blows up fast in N, with almost all of the interleaving genuinely irrelevant. If a
non-synthetic POR benchmark is wanted, `src/modelica/ssp/master.py` in pymodelica is one.

### 6. One thing planned and then *not* needed — a predicate-abstraction helper

Recorded because a negative result is worth something. The pymodelica design note promised musil a
helper for "abstract a continuous state to a tuple of predicate truth values, and be honest that
it over-approximates". It turned out unnecessary: at a single instant of simulated time the
continuous state does not move, so the discrete layer is *exactly* finite and its transition
relation can be computed by calling the real compiled functions. No abstraction, no spurious
counterexamples, no refinement loop. Do not build it for this client.

## Blocking: bump and publish

pymodelica pins `musil>=0.6` from PyPI, gets 0.6.2, and therefore still has the `str` bug — so it
works around it with `init=[Mode.INSTANTIATED]` (a list of one) and a comment saying why. Once the
fix and `protocol_actions` are released the workaround goes, and ~15 lines of hand-built actions
collapse into one `protocol_actions` call. Patch bump for the fix, minor for the new API.
