# API reference

Everything below is re-exported from the top-level `musil` package, e.g. `from musil import Model, check`.

## Core — `check`, `Model`, `Action`

The model definition and the safety/deadlock/reachability checker.

::: musil.core

## Symmetry — `canonical_by_sorting`, `canonical_by_permutations`

Build the `canonicalize` that `check`/`explore` take, instead of hand-writing it. Sort the slices
when the components are anonymous; relabel the whole state under each permutation when something
names one. Either way, `symmetry_reduction_sound` still has to pass on a small instance first.

::: musil.symmetry

## Liveness — `check_liveness`

Eventually (`<>P`) and always-eventually (`[]<>P`) under weak and strong fairness.

::: musil.liveness

## Composition — `compose`

The interleaved product of independent component models.

::: musil.compose

## Channels — `channel_actions`, `send`

Model a message channel (reliable / lossy / duplicating; unordered, so reordering is checked automatically).

::: musil.channels

## Clock — `bounded_clock`

A discrete clock bounded at a declared horizon, so a timeout model stays finite by construction
instead of by hitting `max_states` — and `binding()` says whether the bound was reached, i.e.
whether a green result covers the whole model or only the first `horizon` ticks.

::: musil.clock

## Faults — `accumulator`, `cohort_faults`

The two fault shapes a fixed schedule cannot state: one that **builds** (a bounded counter — an age,
a leak, a fill — and the transition that fires when it crosses a threshold) and one that
**correlates** (a set of actors that share a fate and go down in a single atomic step, which
independent per-actor faults cannot reach once a model bounds concurrent failure). `in_lockstep`
advances several counters as one step, for the case where the counter is shared time.

::: musil.faults

## FSM bridge — `transition_actions`, `status_field_actions`

Build a model straight from an allowed-transitions table, so it can't drift from the code.

::: musil.fsm

## Conformance — `generate_traces`, `replay`

Generate traces from the model and replay them against the real implementation.

::: musil.conformance

## Refinement — `check_refinement`, `RefinementMonitor`

Check that an observed run of the real system refines the model (each transition is a model edge or a
stutter) -- the oracle `simulate` uses to hold real code to a model-checked spec.

::: musil.refine

## Simulation — `simulate`, `Simulator`, `NetworkModel`, `FaultSchedule`

Deterministic simulation testing: run real event-driven node code under a controlled clock and a
fault-injecting network, reproducible from a seed, with invariants + refinement + a convergence goal
as the oracle. Beyond `NetworkModel`'s independent per-message loss, a `FaultSchedule` of sustained,
heal-able faults (network `Partition`s and node `Crash`es, with optional cold restart) drives
VOPR-style liveness testing: after the faults heal, the system must converge to its goal (a
failure to do so is reported as `kind="liveness"`). `shares_fate` expands one correlated failure
into the matched per-node `Crash`es, so a shared-fate outage is named once instead of being N
hand-matched windows that silently drift apart.

::: musil.sim

## Open systems — `check_open`, `EnvironmentSpec`, `Assumption`

Verify a system against adversarial external environments. Each `EnvironmentSpec` is a contract:
the non-deterministic *behaviors* the environment can exhibit (eviction, crash, wrong answer), the
*guarantees* it commits to, and the *assumptions* those guarantees rest on (following seL4's
two-layer assurance model: Klein et al., SOSP 2009). `check_open` composes by merging environment
behaviors into the system's action set (so the BFS explores every adversarial move) and environment
guarantees into the invariants. The result surfaces all `Assumption` objects that are not yet
`"verified"` as residual proof obligations.

::: musil.env

## Metrics & coverage — `state_space_metrics`, `coverage`, `solution_cardinality`

How big and how branchy a design's reachable behaviour is, how many reachable states satisfy a goal,
and — because a green `check` does not say the behaviour you wrote was ever explored — which actions
never fired, were always enabled, or only ever self-looped.

::: musil.metrics

## Graph export — `to_dot`, `explore`

The reachable state graph and its Graphviz DOT rendering.

::: musil.graph
