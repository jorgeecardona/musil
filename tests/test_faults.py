"""Faults that build and faults that correlate: the bounded accumulator, the lockstep growth step,
and cohort failure as one atomic transition."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

import pytest

from musil import (
    Accumulator,
    Action,
    Model,
    accumulator,
    check,
    cohort_faults,
    coverage,
    explore,
    in_lockstep,
)


@dataclass(frozen=True)
class Proc:
    used: int = 0
    alive: bool = True


def _leak(
    *, limit: int = 3, step: int = 1, grows: Callable[[Proc], bool] | None = None
) -> Accumulator[Proc]:
    return accumulator(
        get=lambda s: s.used,
        put=lambda s, n: replace(s, used=n),
        limit=limit,
        step=step,
        name="mem",
        grows=grows,
    )


# ---------------------------------------------------------------------------
# accumulator — the fault that builds
# ---------------------------------------------------------------------------


def test_the_limit_bounds_the_space_where_an_unbounded_counter_only_looks_green() -> None:
    # an unbounded growth action: check hits the cap and returns ok=True with truncated=True, which
    # reads as success. This is the failure mode the bound exists to remove.
    runaway = Model(
        init=Proc(), actions=[Action("leak", lambda _s: True, lambda s: replace(s, used=s.used + 1))]
    )
    loose = check(runaway, max_states=200)
    assert loose.ok and loose.truncated  # "OK", having proved nothing

    leak = _leak(limit=3)
    # terminal=at_limit for the same reason the clock needs it: once the counter stops growing this
    # model has nothing left to do, and a sink is not a deadlock.
    bounded = check(
        Model(init=Proc(), actions=[leak.action], terminal=leak.at_limit), max_states=200
    )
    assert bounded.ok and not bounded.truncated
    assert bounded.states_explored == 4  # used in {0, 1, 2, 3}


def test_growth_clamps_at_the_limit_so_a_step_that_does_not_divide_it_stays_finite() -> None:
    graph = explore(Model(init=Proc(), actions=[_leak(limit=3, step=2).action]))
    assert sorted(s.used for s in graph.states) == [0, 2, 3]


def test_grows_gates_the_growth_on_the_rest_of_the_state() -> None:
    leak = _leak(limit=3, grows=lambda s: s.alive)
    assert leak.action.enabled(Proc(used=0, alive=True))
    assert not leak.action.enabled(Proc(used=0, alive=False))
    assert not leak.action.enabled(Proc(used=3, alive=True))  # at the limit


def test_accumulator_rejects_a_negative_limit_and_a_non_advancing_step() -> None:
    with pytest.raises(ValueError, match="limit must be >= 0"):
        _leak(limit=-1)
    with pytest.raises(ValueError, match="step must be >= 1"):
        _leak(step=0)


def test_the_fault_fires_exactly_once_the_counter_crosses_the_threshold() -> None:
    leak = _leak(limit=3)
    kill = leak.fault(name="oom", threshold=2, effect=lambda s: replace(s, alive=False))
    assert not kill.enabled(Proc(used=1))
    assert kill.enabled(Proc(used=2))
    assert kill.enabled(Proc(used=3))

    model = Model(
        init=Proc(),
        actions=[leak.action, kill],
        invariants={"alive": lambda s: s.alive},
    )
    result = check(model)
    assert not result.ok
    assert result.invariant == "alive"
    # two growth steps to reach the threshold, then the kill -- the trace names the cause
    assert [step.action for step in result.trace] == ["<init>", "mem:grow", "mem:grow", "oom"]


def test_a_threshold_above_the_limit_is_refused_instead_of_passing_green() -> None:
    leak = _leak(limit=3)
    with pytest.raises(ValueError, match="could never fire"):
        leak.fault(name="oom", threshold=4, effect=lambda s: s)
    with pytest.raises(ValueError, match="threshold must be >= 0"):
        leak.fault(name="oom", threshold=-1, effect=lambda s: s)


def test_when_narrows_the_fault_beyond_the_threshold() -> None:
    leak = _leak(limit=3)
    kill = leak.fault(
        name="oom",
        threshold=2,
        effect=lambda s: replace(s, alive=False),
        when=lambda s: s.alive,  # a dead process is not killed again
    )
    assert kill.enabled(Proc(used=2, alive=True))
    assert not kill.enabled(Proc(used=2, alive=False))


def test_reached_and_saturated_answer_whether_the_growth_got_anywhere() -> None:
    leak = _leak(limit=3, grows=lambda s: s.alive)
    # a process that is never alive never leaks: nothing guarded on the counter ever fired
    graph = explore(Model(init=Proc(alive=False), actions=[leak.action]))
    assert not leak.reached(graph, 1)
    assert not leak.saturated(graph)

    graph = explore(Model(init=Proc(), actions=[leak.action]))
    assert leak.reached(graph, 3)
    assert leak.saturated(graph)


# ---------------------------------------------------------------------------
# in_lockstep — shared time, not interleaved growth
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Pair:
    age: tuple[int, int] = (0, 0)


def _pair_ages(
    *, limit: int, grows: Callable[[Pair], bool] | None = None
) -> tuple[Accumulator[Pair], ...]:
    def get(i: int) -> Callable[[Pair], int]:
        return lambda s: s.age[i]

    def put(i: int) -> Callable[[Pair, int], Pair]:
        return lambda s, n: replace(s, age=(n, s.age[1]) if i == 0 else (s.age[0], n))

    return tuple(
        accumulator(get=get(i), put=put(i), limit=limit, name=f"a{i}", grows=grows) for i in (0, 1)
    )


def test_lockstep_growth_never_lets_one_counter_run_ahead_of_the_other() -> None:
    ages = _pair_ages(limit=2)
    graph = explore(Model(init=Pair(), actions=[in_lockstep(*ages, name="time")]))
    assert sorted(s.age for s in graph.states) == [(0, 0), (1, 1), (2, 2)]

    # the same two accumulators as separate actions: the interleaving is explored, which is right
    # for independent resources and wrong for shared time
    interleaved = explore(Model(init=Pair(), actions=[a.action for a in ages]))
    assert (1, 0) in {s.age for s in interleaved.states}


def test_lockstep_reads_its_guards_from_the_state_before_the_step() -> None:
    # a guard that goes false as soon as ANY member advances -- an urgency condition ("time cannot
    # pass while somebody is overdue"). Folding naively, the first member's growth switches the
    # guard off and the rest stand still, which silently destroys the "they move together" claim.
    ages = _pair_ages(limit=3, grows=lambda s: max(s.age) < 2)
    step = in_lockstep(*ages, name="time")
    assert step.apply(Pair(age=(1, 1))).age == (2, 2)


# ---------------------------------------------------------------------------
# cohort_faults — the fault that correlates
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Fleet:
    down: frozenset[int] = frozenset()
    log: tuple[int, ...] = ()


def _fleet_cohort(
    when: Callable[[Fleet, tuple[int, ...]], bool] | None = None,
) -> tuple[Action[Fleet], ...]:
    return cohort_faults(
        cohorts={"rack": (0, 1, 2)},
        fail=lambda s, m: replace(s, down=s.down | {m}, log=(*s.log, m)),
        failed=lambda s, m: m in s.down,
        when=when,
    )


def test_a_cohort_fails_in_one_step() -> None:
    (fail,) = _fleet_cohort()
    assert fail.name == "cohort:rack:fail"
    assert fail.apply(Fleet()).down == frozenset({0, 1, 2})


def test_members_that_are_already_down_are_left_alone() -> None:
    (fail,) = _fleet_cohort()
    after = fail.apply(Fleet(down=frozenset({1})))
    assert after.down == frozenset({0, 1, 2})
    assert after.log == (0, 2)  # 1 was not failed twice


def test_a_cohort_that_is_wholly_down_has_nothing_left_to_do() -> None:
    (fail,) = _fleet_cohort()
    assert not fail.enabled(Fleet(down=frozenset({0, 1, 2})))


def _down(s: Fleet, m: int) -> Fleet:
    return replace(s, down=s.down | {m})


def _up(s: Fleet, m: int) -> Fleet:
    return replace(s, down=s.down - {m})


def _is_down(s: Fleet, m: int) -> bool:
    return m in s.down


def _serving(s: Fleet) -> bool:
    return len(s.down) < 3


def test_heal_brings_the_whole_cohort_back_in_one_step() -> None:
    fail, heal = cohort_faults(
        cohorts={"rack": (0, 1, 2)},
        fail=_down,
        failed=_is_down,
        heal=_up,
    )
    assert heal.name == "cohort:rack:heal"
    assert not heal.enabled(Fleet())
    assert heal.apply(fail.apply(Fleet())).down == frozenset()


def test_when_gates_the_whole_cohort_and_receives_its_members() -> None:
    seen: list[tuple[int, ...]] = []

    def gate(_s: Fleet, members: tuple[int, ...]) -> bool:
        seen.append(members)
        return False

    (fail,) = _fleet_cohort(gate)
    assert not fail.enabled(Fleet())
    assert seen == [(0, 1, 2)]


def test_an_empty_cohort_is_an_error_rather_than_an_action_that_can_never_fire() -> None:
    with pytest.raises(ValueError, match="no members"):
        cohort_faults(
            cohorts={"rack": ()},
            fail=lambda s, _m: s,
            failed=lambda _s, _m: False,
        )


def test_independent_faults_under_a_budget_cannot_reach_what_the_cohort_reaches() -> None:
    """The whole argument for the primitive: with 'at most one down at a time', every interleaving
    of single failures leaves a survivor, so the check is green. The correlated failure is not a
    voluntary disruption, the budget does not constrain it, and the same invariant breaks."""
    def budget(s: Fleet) -> bool:
        """At most one node down at a time -- what a disruption budget buys."""
        return not s.down

    def die(i: int) -> Callable[[Fleet], Fleet]:
        return lambda s: replace(s, down=s.down | {i})

    def back(i: int) -> Callable[[Fleet], Fleet]:
        return lambda s: replace(s, down=s.down - {i})

    def is_down(i: int) -> Callable[[Fleet], bool]:
        return lambda s: i in s.down

    singles = [Action(f"die:{i}", budget, die(i)) for i in range(3)]
    restarts = [Action(f"back:{i}", is_down(i), back(i)) for i in range(3)]
    serving = {"serving": _serving}

    independent = Model(init=Fleet(), actions=[*singles, *restarts], invariants=serving)
    assert check(independent).ok  # green, and the design is not safe

    correlated = Model(
        init=Fleet(), actions=[*singles, *restarts, *_fleet_cohort()], invariants=serving
    )
    broken = check(correlated)
    assert not broken.ok
    assert broken.invariant == "serving"
    assert [step.action for step in broken.trace] == ["<init>", "cohort:rack:fail"]


def test_a_cohort_fault_that_can_never_fire_shows_up_as_a_dead_action() -> None:
    # green + dead cohort fault is the evidence a design PREVENTS correlated failure; green with the
    # fault silently absent is not, and coverage is what tells them apart.
    never = _fleet_cohort(lambda _s, _members: False)
    model = Model(
        init=Fleet(),
        actions=[Action("idle", lambda _s: True, lambda s: s), *never],
        invariants={"serving": lambda s: len(s.down) < 3},
    )
    assert check(model).ok
    assert "cohort:rack:fail" in coverage(model).dead_actions
