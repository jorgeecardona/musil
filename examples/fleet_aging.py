"""A fleet that dies of old age, all at once — the failure independent faults cannot reach.

The incident this is drawn from: a node cohort born together in one roll, each node dying at about
ten hours of age (a leak, or a credential with a TTL), so the whole fleet reached the death age in
the same minute and went down together. A model built the usual way does not find it. Two things
have to be in the model, and until now neither could be said:

1. **The fault has to BUILD.** The nodes did not fail at a scheduled moment, they failed at an
   *age*. ``accumulator`` gives each node a bounded age counter; ``Accumulator.fault`` is the death
   that fires when it crosses ``DEATH_AGE``. ``in_lockstep`` advances every live node's age in one
   atomic step, because time is shared — handing the checker one tick per node would model nodes
   ageing independently, which is the wrong physics and exactly what hides this bug.

2. **The fault has to CORRELATE.** Real models bound concurrent failure (a disruption budget, "at
   most one node down at a time"), and that bound is right about voluntary disruptions. Under it,
   every interleaving of independent single deaths leaves a survivor and the check passes.
   ``cohort_faults`` is the one atomic transition the budget does not get to constrain: the whole
   cohort, down in one step.

Three runs:

- **synchronized fleet, independent deaths only** — OK. The false assurance: the design is not
  safe, the model just cannot express what breaks it.
- **synchronized fleet, plus the cohort fault** — VIOLATED, in four steps: three ticks to the
  death age, then one ``cohort:fleet:fail``.
- **jittered fleet, same cohort fault** — OK, and ``coverage`` reports ``cohort:fleet:fail`` as
  never enabled. That is the point of the third run: green plus a *dead* correlated fault is the
  evidence that the stagger prevents it, rather than that somebody forgot to inject it.

  python examples/fleet_aging.py
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from musil import (
    Accumulator,
    Action,
    Assumption,
    EnvironmentSpec,
    Model,
    accumulator,
    check_open,
    cohort_faults,
    coverage,
    in_lockstep,
)

N = 3            # nodes in the fleet
DEATH_AGE = 3    # ticks a node survives before the leak (or the TTL) kills it


@dataclass(frozen=True)
class Fleet:
    """Ages of the N nodes, and which of them are currently dead (down, awaiting replacement)."""

    age: tuple[int, ...]
    dead: frozenset[int] = frozenset()


def _rolling(s: Fleet) -> bool:
    """Time may pass only while the fleet is whole and nobody is overdue.

    Two modelling facts in one guard. **No node is dead**: a replacement is fast compared to the
    spread between node ages — the assumption the staggered design rests on, stated below as
    ``paas:replacement-faster-than-age-spread`` rather than hidden here. **No live node is at
    ``DEATH_AGE``**: the death is not something a scheduler chooses to do later, it is the leak
    killing the node, so it fires before the clock moves again (the urgency condition of timed
    automata, written as a guard because musil's explicit-state layer has no notion of urgent).

    Without the second half the clamp at ``DEATH_AGE`` would quietly destroy the stagger — nodes
    parked at the limit compare equal — and the jittered design would report a violation it does
    not have."""
    return not s.dead and max(s.age) < DEATH_AGE


def _ages() -> tuple[Accumulator[Fleet], ...]:
    """One bounded age counter per node. ``limit=DEATH_AGE`` keeps the space finite by construction:
    ages live in ``[0, DEATH_AGE]``, so the whole model is at most ``4**3 * 2**3`` states."""
    def get(i: int) -> Callable[[Fleet], int]:
        return lambda s: s.age[i]

    def put(i: int) -> Callable[[Fleet, int], Fleet]:
        return lambda s, n: replace(s, age=_with(s.age, i, n))

    return tuple(
        accumulator(get=get(i), put=put(i), limit=DEATH_AGE, name=f"node{i}:age", grows=_rolling)
        for i in range(N)
    )


def _with(ages: tuple[int, ...], i: int, value: int) -> tuple[int, ...]:
    return (*ages[:i], value, *ages[i + 1 :])


def _die(i: int) -> Callable[[Fleet], Fleet]:
    return lambda s: replace(s, dead=s.dead | {i})


def _restart(i: int) -> Callable[[Fleet], Fleet]:
    """Replacement: a fresh node, age zero. This is what preserves the stagger in the jittered
    design — the replacement inherits the dead node's slot, not the fleet's average age."""
    return lambda s: replace(s, age=_with(s.age, i, 0), dead=s.dead - {i})


def _fleet_model(*, initial_ages: tuple[int, ...]) -> tuple[Model[Fleet], tuple[Accumulator[Fleet], ...]]:
    """The system: nodes age in lockstep, a dead node is replaced. The deaths live in the
    environment (below), because the leak is the platform's behaviour, not the system's."""
    ages = _ages()
    def is_dead(i: int) -> Callable[[Fleet], bool]:
        return lambda s: i in s.dead

    restarts = [Action(f"replace:{i}", is_dead(i), _restart(i)) for i in range(N)]
    model = Model(
        init=Fleet(age=initial_ages),
        actions=[in_lockstep(*ages, name="age"), *restarts],
        invariants={"serving": lambda s: len(s.dead) < N},
    )
    return model, ages


ONE_AT_A_TIME = Assumption(
    name="paas:one-node-down-at-a-time",
    description=(
        "Node replacement is serialised: the platform takes at most one node down at a time. "
        "True of every VOLUNTARY disruption (a roll, a drain, a budgeted eviction) and false of "
        "shared fate, which is why the cohort fault is not subject to it"
    ),
    status="unverified",
    source="Kubernetes docs: Tasks > Run Applications > Configure a Disruption Budget",
)

REPLACEMENT_FAST = Assumption(
    name="paas:replacement-faster-than-age-spread",
    description=(
        "A replacement node is serving again before the remaining nodes age appreciably, so no "
        "second node reaches the death age while the first is still down. Encoded as: time does "
        "not pass while a node is dead"
    ),
    status="unverified",
    source="Operational assumption -- measure MTTR against the age spread per fleet",
)


def _leak_env(ages: tuple[Accumulator[Fleet], ...], *, correlated: bool) -> EnvironmentSpec[Fleet]:
    """The platform's behaviour: nodes die of old age.

    ``correlated=False`` is the model everyone writes — one death per node, each gated on that
    node's own age and on the one-at-a-time budget. ``correlated=True`` adds the cohort fault: one
    transition, every member of the cohort, gated on *all* of them having aged past the threshold.
    """
    def whole(s: Fleet) -> bool:
        """The disruption budget: no node dies while another is already down."""
        return not s.dead

    behaviors = [
        acc.fault(name=f"paas:die:{i}", threshold=DEATH_AGE, effect=_die(i), when=whole)
        for i, acc in enumerate(ages)
    ]
    if correlated:
        behaviors.extend(
            cohort_faults(
                cohorts={"fleet": range(N)},
                fail=lambda s, m: _die(m)(s),
                failed=lambda s, m: m in s.dead,
                when=lambda s, members: all(ages[m].over(DEATH_AGE)(s) for m in members),
            )
        )
    return EnvironmentSpec[Fleet](
        name="paas",
        behaviors=behaviors,
        assumptions={ONE_AT_A_TIME.name: ONE_AT_A_TIME, REPLACEMENT_FAST.name: REPLACEMENT_FAST},
    )


def main() -> int:
    print("A fleet that dies of old age: independent faults vs one correlated fault\n")

    # 1. Synchronized fleet (one roll, everybody born at zero), independent deaths only.
    model, ages = _fleet_model(initial_ages=(0,) * N)
    independent = check_open(model, _leak_env(ages, correlated=False))
    print(f"  synchronized, independent deaths:  {independent.result}")
    assert independent.ok, str(independent)
    print("    FALSE ASSURANCE — the budget makes 'all three at once' unreachable, so it passes\n")

    # 2. Same fleet, same ages, plus the correlated fault.
    correlated = check_open(model, _leak_env(ages, correlated=True))
    print(f"  synchronized, correlated fault:    {correlated.result}")
    assert not correlated.ok
    assert correlated.result.invariant == "serving"
    print("    FLEET-WIDE OUTAGE — every node reaches the death age in the same step\n")

    # 3. Jittered fleet: the same fault, and now it can never fire.
    jittered_model, jittered_ages = _fleet_model(initial_ages=tuple(range(N)))
    jittered = check_open(jittered_model, _leak_env(jittered_ages, correlated=True))
    print(f"  jittered, correlated fault:        {jittered.result}")
    assert jittered.ok, str(jittered)

    composed = Model(
        init=jittered_model.init,
        actions=[*jittered_model.actions, *_leak_env(jittered_ages, correlated=True).behaviors],
        invariants=jittered_model.invariants,
    )
    cov = coverage(composed)
    assert "cohort:fleet:fail" in cov.dead_actions, cov.dead_actions
    print("    STAGGER HOLDS — coverage reports cohort:fleet:fail as never enabled, which is the")
    print("    difference between 'the design prevents it' and 'nobody injected it'\n")

    print(f"  Residual proof obligations ({len(jittered.unverified_assumptions)} unverified):")
    for a in jittered.unverified_assumptions:
        print(f"    [{a.status}] {a.name}")
        print(f"             {a.description}")

    print(
        "\nKey insight: a green check under independent faults is not a claim about correlated\n"
        "failure — the disruption budget that makes single failures survivable is exactly what\n"
        "makes the fleet-wide state unreachable. Model shared fate as one atomic transition, and\n"
        "the age that causes it as a counter that builds, and the incident reproduces in 4 steps."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
