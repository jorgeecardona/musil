# Fleet aging — a correlated failure independent faults cannot reach

**What this teaches:** a green `check` under per-actor faults is not a claim about *correlated* failure. The disruption budget that makes single failures survivable is exactly what makes the fleet-wide state unreachable, so the model has to be told that a set of actors can share a fate — and that the thing which causes it is an age that *builds*.

## The incident

A node cohort born together in one roll. Each node dying at about ten hours of age — a leak, or a credential with a TTL. Because they were born together they aged together, so the whole fleet reached the death age in the same minute and went down at once. Not one node failing, and not N independent failures: one failure, with N nodes in it.

Two things have to be in the model before that state is reachable, and neither could be said with a fixed-schedule fault.

## 1. The fault has to build

`Crash` and `Partition` fire over `[start, end)` in virtual time; an `EnvironmentSpec` behavior fires wherever its guard holds. Neither ties a fault to a quantity that *accumulates*. Hand-picking a `start` time reproduces the symptom and drops the cause — the model no longer says why the node died, so it cannot answer whether capping the age would have kept the fleet up.

```python
ages = tuple(
    accumulator(get=get(i), put=put(i), limit=DEATH_AGE, name=f"node{i}:age", grows=_rolling)
    for i in range(N)
)
tick = in_lockstep(*ages, name="age")
death = ages[i].fault(name=f"paas:die:{i}", threshold=DEATH_AGE, effect=_die(i), when=whole)
```

`accumulator` bounds the counter at `limit`, so the age contributes a fixed number of values to the state space — finite by construction rather than by hitting `max_states`. `Accumulator.fault` refuses a threshold above that limit: a fault that can never fire would leave the check green having explored nothing.

`in_lockstep` is the part that is easy to get wrong. Handing the checker one growth action per node says the ages advance *independently*, and the BFS dutifully explores states where one node aged three steps while its neighbour aged none. For a leak per process that is right. For age it is wrong physics, and it is precisely the state "they all reach T together" that the interleaved model spends its time stepping around.

## 2. The fault has to correlate

Real models bound concurrent failure — a PodDisruptionBudget, "at most f of N", a guard that lets only one node be down at a time. That bound is right about *voluntary* disruptions. Under it, every interleaving of independent single deaths leaves a survivor, so the availability invariant holds and the run is green.

```python
cohort_faults(
    cohorts={"fleet": range(N)},
    fail=lambda s, m: _die(m)(s),
    failed=lambda s, m: m in s.dead,
    when=lambda s, members: all(ages[m].over(DEATH_AGE)(s) for m in members),
)
```

One action, all three nodes, one step. A shared-fate failure is not a voluntary disruption, so the budget does not constrain it — and the counterexample is legible: one transition named for the cohort, instead of N steps a reader has to recognise as simultaneous.

## The three runs

```
synchronized, independent deaths:  OK — 22 states, no violations
synchronized, correlated fault:    INVARIANT VIOLATED: serving
Init: Fleet(age=(0, 0, 0), dead=frozenset())
→ age:grow: Fleet(age=(1, 1, 1), dead=frozenset())
→ age:grow: Fleet(age=(2, 2, 2), dead=frozenset())
→ age:grow: Fleet(age=(3, 3, 3), dead=frozenset())
→ cohort:fleet:fail: Fleet(age=(3, 3, 3), dead=frozenset({0, 1, 2}))
jittered, correlated fault:        OK — 9 states, no violations
```

The first run is the false assurance: the design is not safe, the model just could not express what breaks it.

The third run is the design fix — nodes started at staggered ages, so no two ever reach the death age together — and it comes with its own evidence:

```python
assert "cohort:fleet:fail" in coverage(composed).dead_actions
```

Green *plus a dead correlated fault* says the stagger prevents it. Green alone would not distinguish that from nobody having injected the fault at all. That is what [`coverage`](../api.md#musil.metrics) is for.

## What the result is worth

Two assumptions carry the jittered proof, and `check_open` prints both rather than letting them sit in the guards:

```
[unverified] paas:one-node-down-at-a-time
             Node replacement is serialised: the platform takes at most one node down at a
             time. True of every VOLUNTARY disruption (a roll, a drain, a budgeted eviction)
             and false of shared fate, which is why the cohort fault is not subject to it
[unverified] paas:replacement-faster-than-age-spread
             A replacement node is serving again before the remaining nodes age appreciably,
             so no second node reaches the death age while the first is still down
```

The second one is measurable: compare the fleet's MTTR against the spread between node ages. If replacement is slower than the spread, the stagger collapses and the third run's green stops meaning anything — the model says so instead of hiding it.

## Source

```python
--8<-- "examples/fleet_aging.py"
```

## Run it

```
python examples/fleet_aging.py
```

## See also

- [Open systems (conceptual guide)](../open-systems.md) — `EnvironmentSpec`, `check_open`, and `Assumption`.
- [Pre-built environments](../environments.md) — including `linux.memory_leak`, the growth-driven counterpart to the instantaneous OOM kill.
- [API reference: Faults](../api.md#faults-accumulator-cohort_faults) — `accumulator`, `in_lockstep`, `cohort_faults`, and `sim.shares_fate` for the simulation layer.
