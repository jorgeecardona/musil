"""``musil.decompose`` (#47): a model of independent parts is checked one part at a time.

``check_decomposed`` gives the verdict of ``check`` on fewer states, returns a counterexample that
is a run of the whole model, refuses a footprint the model does not respect, and runs plain
``check`` when the model cannot be split.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Callable
from dataclasses import dataclass, make_dataclass, replace
from typing import Any

import pytest

from musil import Action, Model, Result, check
from musil.core import never
from musil.decompose import (
    Decomposition,
    Footprint,
    FootprintError,
    Footprints,
    check_decomposed,
    decompose,
)

type AnyModel = Model[Any]


def assert_real_run(model: AnyModel, result: Result[Any]) -> None:
    """Replay ``result.trace`` on the model and check that its last state is the violation."""
    actions = {a.name: a for a in model.actions}
    state = result.trace[0].state
    assert result.trace[0].action == "<init>"
    assert state in model.initial_states()
    for step in result.trace[1:]:
        action = actions[step.action]
        assert action.enabled(state), f"{step.action} is not enabled at {state}"
        assert action.apply(state) == step.state
        state = step.state
    if result.kind == "invariant":
        assert result.invariant is not None
        verdict = model.invariants[result.invariant](state)
        assert isinstance(verdict, str) or not verdict
    else:
        assert result.kind == "deadlock"
        assert not any(a.enabled(state) for a in model.actions)
        assert not model.terminal(state)


def shortest_violations(model: AnyModel) -> tuple[int, set[tuple[str, str | None]]]:
    """Return the depth of the shallowest violations of the whole model, and all of them.

    The depth is -1 when the model has none. This is the reference: a plain breadth-first sweep.
    """
    actions = tuple(model.actions)
    level = list(dict.fromkeys(model.initial_states()))
    seen = set(level)
    depth = 0
    while level:
        found: set[tuple[str, str | None]] = set()
        following: list[Any] = []
        for state in level:
            for name, inv in model.invariants.items():
                verdict = inv(state)
                if isinstance(verdict, str) or not verdict:
                    found.add(("invariant", name))
            successors = [a.apply(state) for a in actions if a.enabled(state)]
            if not successors and not model.terminal(state):
                found.add(("deadlock", None))
            for nxt in successors:
                if nxt not in seen:
                    seen.add(nxt)
                    following.append(nxt)
        if found:
            return depth, found
        level = following
        depth += 1
    return -1, set()


# -- the menu: k components, each with m settings of v values ------------------------------------


def menu(k: int, m: int, v: int, *, forbid: int | None = None) -> tuple[AnyModel, Footprints]:
    """Build a menu model. Each action sets one setting of one component to one value.

    One invariant per component reads all its settings. It holds everywhere, except in the
    component ``forbid``, where the state with every setting at its largest value breaks it.
    """
    names = [[f"c{i}_s{j}" for j in range(m)] for i in range(k)]
    board = make_dataclass(
        "Board", [(n, int, 0) for row in names for n in row], frozen=True
    )
    actions: list[Action[Any]] = []
    action_footprints: dict[str, Footprint] = {}
    for row in names:
        for n in row:
            for value in range(v):
                name = f"set_{n}_{value}"
                actions.append(
                    Action(
                        name,
                        lambda s, n=n, value=value: getattr(s, n) != value,
                        lambda s, n=n, value=value: replace(s, **{n: value}),
                    )
                )
                action_footprints[name] = Footprint(reads=n, writes=n)
    invariants: dict[str, Callable[[Any], bool]] = {}
    invariant_footprints: dict[str, list[str]] = {}
    for i, row in enumerate(names):
        limit = m * (v - 1) - (1 if i == forbid else 0)
        invariants[f"sum{i}"] = lambda s, row=row, limit=limit: (
            sum(getattr(s, n) for n in row) <= limit
        )
        invariant_footprints[f"sum{i}"] = row
    model: AnyModel = Model(init=board(), actions=actions, invariants=invariants)
    return model, Footprints(actions=action_footprints, invariants=invariant_footprints)


@pytest.mark.parametrize(("k", "m", "v"), [(2, 2, 3), (3, 2, 3), (2, 3, 3), (4, 2, 2), (3, 2, 4)])
def test_menu_same_verdict_on_the_sum_of_the_components(k: int, m: int, v: int) -> None:
    model, footprints = menu(k, m, v)
    plain = check(model)
    split = decompose(model, footprints)

    assert plain.ok and plain.states_explored == v ** (m * k)
    assert split.fallback is None
    assert split.result.ok and split.result.kind is None
    assert [c.states for c in split.components] == [v**m] * k
    assert split.result.states_explored == k * v**m
    assert split.product_states == plain.states_explored
    assert check_decomposed(model, footprints) == split.result


def test_fully_independent_settings_are_one_component_each() -> None:
    """The case of the issue: three settings of three values are 9 states, not 27."""
    model, footprints = menu(1, 3, 3)
    alone = Footprints(actions=footprints.actions)  # no invariant joins the settings
    model = replace(model, invariants={})
    split = decompose(model, alone)
    assert check(model).states_explored == 27
    assert split.result.ok and split.result.states_explored == 9
    assert [c.fields for c in split.components] == [("c0_s0",), ("c0_s1",), ("c0_s2",)]


def test_violation_in_one_component_is_a_run_of_the_whole_model() -> None:
    model, footprints = menu(3, 2, 3, forbid=1)
    plain = check(model)
    split = decompose(model, footprints)

    assert split.fallback is None
    assert (split.result.ok, split.result.kind, split.result.invariant) == (
        plain.ok,
        plain.kind,
        plain.invariant,
    )
    assert split.result.invariant == "sum1"
    assert len(split.result.trace) == len(plain.trace) == 3
    assert_real_run(model, split.result)
    # the other components stay at their initial values along the trace
    assert all(s.state.c0_s0 == 0 and s.state.c2_s1 == 0 for s in split.result.trace)
    assert split.result.states_explored == 27 < plain.states_explored


def test_invariant_over_two_components_joins_them() -> None:
    model, footprints = menu(3, 2, 3)
    cross = "cross"

    def under_four(s: Any) -> bool:
        return s.c0_s0 + s.c1_s0 < 4

    model = replace(model, invariants={**model.invariants, cross: under_four})
    footprints = replace(
        footprints, invariants={**footprints.invariants, cross: ["c0_s0", "c1_s0"]}
    )
    plain = check(model)
    split = decompose(model, footprints)

    assert split.fallback is None
    assert [len(c.fields) for c in split.components] == [4, 2]
    assert cross in split.components[0].invariants
    assert (split.result.ok, split.result.kind, split.result.invariant) == (False, "invariant", cross)
    assert (plain.kind, plain.invariant) == ("invariant", cross)
    assert len(split.result.trace) == len(plain.trace)
    assert_real_run(model, split.result)


def _always(_state: object) -> bool:
    return True


def test_invariant_over_every_component_is_one_component_and_plain_check() -> None:
    model, footprints = menu(2, 2, 3)
    every = [n for row in footprints.invariants.values() for n in row]
    model = replace(model, invariants={**model.invariants, "all": _always})
    footprints = replace(footprints, invariants={**footprints.invariants, "all": every})
    split = decompose(model, footprints)

    assert split.fallback == "the footprints join every field"
    assert len(split.components) == 1
    assert split.components[0].fields == tuple(every)
    assert split.components[0].states == 81
    assert split.result == check(model)
    assert "plain check" in str(split)


def test_report_shows_the_components_and_their_sizes() -> None:
    model, footprints = menu(2, 2, 3)
    split = decompose(model, footprints)
    text = str(split)
    assert text.startswith("2 components, 18 states explored (the whole model has 81)")
    assert "9 states: fields c0_s0, c0_s1" in text
    assert split.components[1].actions[0] == "set_c1_s0_0"
    assert split.components[1].invariants == ("sum1",)


# -- wrong footprints ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Pair:
    x: int = 0
    y: int = 0
    z: int = 0


def step(name: str, field: str, top: int = 2) -> Action[Pair]:
    return Action(
        name,
        lambda s: getattr(s, field) < top,
        lambda s: replace(s, **{field: getattr(s, field) + 1}),
    )


XY = {"inc_x": Footprint(reads="x", writes="x"), "inc_y": Footprint(reads="y", writes="y")}


def looping(name: str, field: str) -> Action[Pair]:
    return Action(
        name, lambda s: True, lambda s: replace(s, **{field: (getattr(s, field) + 1) % 3})
    )


def test_write_outside_the_declared_writes_is_refused() -> None:
    both = Action[Pair]("inc_y", lambda s: s.y < 2, lambda s: replace(s, y=s.y + 1, x=2))
    model = Model(init=Pair(), actions=[looping("inc_x", "x"), both])
    with pytest.raises(FootprintError, match=r"'inc_y' changes field 'x'.*not in its writes"):
        check_decomposed(model, Footprints(actions=XY))


def test_guard_that_reads_an_undeclared_field_is_refused() -> None:
    """Without the check the y component never moves, and the broken invariant is missed."""
    guarded = Action[Pair]("inc_y", lambda s: s.x == 2 and s.y < 2, lambda s: replace(s, y=s.y + 1))
    model = Model(
        init=Pair(), actions=[looping("inc_x", "x"), guarded], invariants={"y0": lambda s: s.y == 0}
    )
    footprints = Footprints(actions=XY, invariants={"y0": "y"})
    assert check(model).invariant == "y0"
    with pytest.raises(FootprintError, match=r"'inc_y': enabled changes with field 'x'.*reads"):
        check_decomposed(model, footprints)
    # with the comparison off, the declaration is trusted and the verdict is wrong
    assert check_decomposed(model, footprints, perturbations=0).ok


def test_written_value_that_reads_an_undeclared_field_is_refused() -> None:
    copy = Action[Pair]("inc_y", lambda s: True, lambda s: replace(s, y=s.x))
    model = Model(init=Pair(), actions=[looping("inc_x", "x"), copy])
    footprints = Footprints(
        actions={"inc_x": XY["inc_x"], "inc_y": Footprint(writes="y")},
    )
    with pytest.raises(FootprintError, match=r"'inc_y': the value written to 'y' changes with"):
        check_decomposed(model, footprints)


def test_invariant_that_reads_an_undeclared_field_is_refused() -> None:
    model = Model(
        init=Pair(),
        actions=[looping("inc_x", "x"), looping("inc_y", "y")],
        invariants={"small": lambda s: s.x + s.y < 4},
    )
    assert not check(model).ok
    with pytest.raises(FootprintError, match=r"invariant 'small': the verdict changes with field"):
        check_decomposed(model, Footprints(actions=XY, invariants={"small": "x"}))


def test_terminal_that_reads_an_undeclared_field_is_refused() -> None:
    model = Model(
        init=Pair(),
        actions=[step("inc_x", "x"), Action[Pair]("inc_y", lambda s: s.y == 0, _y_to_1_or_2(1)),
                 Action[Pair]("jump_y", lambda s: s.y == 0, _y_to_1_or_2(2))],
        terminal=lambda s: s.x == 2 and s.y == 1,
    )
    actions = {**XY, "jump_y": XY["inc_y"]}
    with pytest.raises(FootprintError, match=r"terminal: the verdict changes with field 'y'"):
        check_decomposed(model, Footprints(actions=actions, terminal="x"))


def _y_to_1_or_2(value: int) -> Callable[[Pair], Pair]:
    return lambda s: replace(s, y=value)


def test_a_name_the_model_does_not_have_is_a_value_error() -> None:
    model = Model(init=Pair(), actions=[step("inc_x", "x"), step("inc_y", "y")])
    with pytest.raises(ValueError, match="'q', which is not a field"):
        check_decomposed(model, Footprints(actions={**XY, "inc_x": Footprint(reads="q")}))
    with pytest.raises(ValueError, match="action 'inc_w', not in the model"):
        check_decomposed(model, Footprints(actions={**XY, "inc_w": Footprint()}))
    with pytest.raises(ValueError, match="invariant 'nope', not in the model"):
        check_decomposed(model, Footprints(actions=XY, invariants={"nope": "x"}))


def test_a_single_field_name_is_one_name_not_its_characters() -> None:
    assert Footprint(reads="xy").reads == frozenset({"xy"})
    assert Footprint(writes=["x", "y"]).writes == frozenset({"x", "y"})


# -- deadlock and terminal -----------------------------------------------------------------------


def y_actions() -> list[Action[Pair]]:
    """``y`` goes from 0 to 1 or to 2 and stops: two dead ends."""
    return [
        Action("inc_y", lambda s: s.y == 0, _y_to_1_or_2(1)),
        Action("jump_y", lambda s: s.y == 0, _y_to_1_or_2(2)),
    ]


Y2 = {**XY, "jump_y": XY["inc_y"]}


def test_deadlock_is_every_component_at_a_dead_end() -> None:
    model = Model(init=Pair(), actions=[step("inc_x", "x"), step("inc_y", "y")])
    plain = check(model)
    split = decompose(model, Footprints(actions=XY))

    assert split.fallback is None
    assert (split.result.ok, split.result.kind) == (False, "deadlock") == (plain.ok, plain.kind)
    assert len(split.result.trace) == len(plain.trace) == 5
    assert split.result.witness == Pair(2, 2, 0)
    assert_real_run(model, split.result)
    assert split.result.states_explored == 3 + 3 + 1  # x, y, and z that nothing uses


def test_component_with_no_dead_end_means_no_deadlock() -> None:
    model = Model(init=Pair(), actions=[step("inc_x", "x"), looping("inc_y", "y")])
    split = decompose(model, Footprints(actions=XY))
    assert split.fallback is None
    assert split.result.ok and check(model).ok


@pytest.mark.parametrize("declared", [None, ["x", "y"], "x"])
def test_terminal_is_checked_on_the_dead_ends(declared: list[str] | str | None) -> None:
    """``terminal`` with declared reads, and undeclared (it is then given every combination)."""
    actions = [step("inc_x", "x"), *y_actions()]
    reads_x_only = declared == "x"

    def accept_all(s: Pair) -> bool:
        return s.x == 2 and (reads_x_only or s.y in (1, 2))

    def accept_one(s: Pair) -> bool:
        return s.x == 2 and s.y == 2

    footprints = Footprints(actions=Y2, terminal=declared)
    fine = Model(init=Pair(), actions=actions, terminal=accept_all)
    assert check(fine).ok
    assert check_decomposed(fine, footprints).ok

    if reads_x_only:
        return
    bad = Model(init=Pair(), actions=actions, terminal=accept_one)
    plain = check(bad)
    split = decompose(bad, footprints)
    assert split.fallback is None
    assert (split.result.kind, plain.kind) == ("deadlock", "deadlock")
    assert split.result.witness == plain.witness == Pair(2, 1, 0)
    assert len(split.result.trace) == len(plain.trace)
    assert_real_run(bad, split.result)


def test_shortest_violation_wins_between_a_deadlock_and_an_invariant() -> None:
    actions = [step("inc_x", "x", top=1), step("inc_y", "y", top=3)]
    model = Model(init=Pair(), actions=actions, invariants={"y_small": lambda s: s.y < 3})
    footprints = Footprints(actions=XY, invariants={"y_small": "y"})
    plain = check(model)
    result = check_decomposed(model, footprints)
    assert (result.kind, result.invariant) == (plain.kind, plain.invariant) == ("invariant", "y_small")
    assert len(result.trace) == len(plain.trace) == 4

    late = Model(init=Pair(), actions=actions, invariants={"never": lambda s: s.y < 9})
    assert check_decomposed(late, Footprints(actions=XY, invariants={"never": "y"})).kind == "deadlock"


def test_deadlock_shorter_than_the_broken_invariant_is_the_one_reported() -> None:
    """``y`` has a dead end at depth 1 and a broken invariant at depth 3."""
    actions = [
        step("inc_x", "x", top=1),
        Action[Pair]("inc_y", lambda s: s.y < 3, lambda s: replace(s, y=s.y + 1)),
        Action[Pair]("jump_y", lambda s: s.y == 0, _y_to_1_or_2(5)),
    ]
    model = Model(init=Pair(), actions=actions, invariants={"y_not_3": lambda s: s.y != 3})
    plain = check(model)
    result = check_decomposed(model, Footprints(actions=Y2, invariants={"y_not_3": "y"}))
    assert (result.kind, plain.kind) == ("deadlock", "deadlock")
    assert result.witness == plain.witness == Pair(1, 5, 0)
    assert len(result.trace) == len(plain.trace) == 3
    assert_real_run(model, result)


@pytest.mark.parametrize("declared", [None, ["x", "y"]])
def test_deadlock_trace_is_the_shortest_over_the_dead_end_combinations(
    declared: list[str] | None,
) -> None:
    """Dead ends: ``x`` at 1 (depth 1) and 3 (depth 2), ``y`` at 1 (depth 1) and 6 (depth 5).

    ``terminal`` accepts only (1, 1). The combination (1, 6) comes first and is 6 steps away.
    The shortest deadlock is (3, 1), 3 steps away.
    """
    actions = [
        Action[Pair]("x_to_1", lambda s: s.x == 0, lambda s: replace(s, x=1)),
        Action[Pair]("x_to_2", lambda s: s.x == 0, lambda s: replace(s, x=2)),
        Action[Pair]("x_on", lambda s: s.x == 2, lambda s: replace(s, x=3)),
        Action[Pair]("y_to_1", lambda s: s.y == 0, lambda s: replace(s, y=1)),
        Action[Pair]("y_to_2", lambda s: s.y == 0, lambda s: replace(s, y=2)),
        Action[Pair]("y_on", lambda s: 2 <= s.y < 6, lambda s: replace(s, y=s.y + 1)),
    ]
    footprints = Footprints(
        actions={a.name: Footprint(reads=a.name[0], writes=a.name[0]) for a in actions},
        terminal=declared,
    )
    model = Model(init=Pair(), actions=actions, terminal=lambda s: s.x == 1 and s.y == 1)
    plain = check(model)
    result = check_decomposed(model, footprints)
    assert (result.kind, plain.kind) == ("deadlock", "deadlock")
    assert result.witness == plain.witness == Pair(3, 1, 0)
    assert len(result.trace) == len(plain.trace) == 4
    assert_real_run(model, result)


def test_action_and_invariant_with_no_field_go_to_the_first_component() -> None:
    idle = Action[Pair]("idle", lambda s: True, lambda s: s)
    model = Model(
        init=Pair(),
        actions=[step("inc_x", "x"), step("inc_y", "y"), idle],
        invariants={"true": lambda s: True},
    )
    split = decompose(
        model, Footprints(actions={**XY, "idle": Footprint()}, invariants={"true": []})
    )
    assert split.fallback is None
    assert split.components[0].actions == ("inc_x", "idle")
    assert split.components[0].invariants == ("true",)
    assert split.result.ok and check(model).ok  # idle is always enabled: no deadlock


# -- truncation (#47) ----------------------------------------------------------------------------


def test_capped_component_with_no_violation_is_truncated() -> None:
    model = Model(init=Pair(), actions=[step("inc_x", "x", top=50), looping("inc_y", "y")])
    split = decompose(model, Footprints(actions=XY), max_states=10)
    assert (split.result.ok, split.result.kind, split.result.truncated) == (False, "truncated", True)
    assert split.result.trace == ()
    assert [c.truncated for c in split.components] == [True, False, False]
    assert split.result.states_explored == 10 + 3 + 1
    assert str(split.result).startswith("INCONCLUSIVE")
    assert "(truncated)" in str(split)

    assert check_decomposed(model, Footprints(actions=XY), max_states=52).ok
    # like check, a component of exactly max_states states is truncated
    assert check(Model(init=Pair(), actions=[step("inc_x", "x", top=9)]), max_states=10).truncated
    exact = Model(init=Pair(), actions=[step("inc_x", "x", top=9), looping("inc_y", "y")])
    assert check_decomposed(exact, Footprints(actions=XY), max_states=10).kind == "truncated"


def test_violation_is_reported_when_another_component_is_capped() -> None:
    model = Model(
        init=Pair(),
        actions=[step("inc_x", "x", top=50), looping("inc_y", "y")],
        invariants={"y_small": lambda s: s.y < 2},
    )
    result = check_decomposed(
        model, Footprints(actions=XY, invariants={"y_small": "y"}), max_states=10
    )
    assert (result.ok, result.kind, result.invariant, result.truncated) == (
        False,
        "invariant",
        "y_small",
        False,
    )
    assert_real_run(model, result)


def test_too_many_dead_end_combinations_for_terminal_is_truncated() -> None:
    actions = [
        Action[Pair](f"x_to_{i}", lambda s: s.x == 0, lambda s, i=i: replace(s, x=i))
        for i in range(1, 6)
    ] + [
        Action[Pair](f"y_to_{i}", lambda s: s.y == 0, lambda s, i=i: replace(s, y=i))
        for i in range(1, 6)
    ]
    footprints = Footprints(
        actions={a.name: Footprint(reads=a.name[0], writes=a.name[0]) for a in actions}
    )
    model = Model(init=Pair(), actions=actions, terminal=lambda s: s.x > 0 and s.y > 0)
    assert check_decomposed(model, footprints).ok
    assert check_decomposed(model, footprints, max_states=24).kind == "truncated"


# -- plain check when the model cannot be split --------------------------------------------------


def test_fallbacks_run_plain_check_and_say_why() -> None:
    actions = [step("inc_x", "x"), looping("inc_y", "y")]
    model = Model(init=Pair(), actions=actions, invariants={"x_small": lambda s: s.x < 2})
    full = Footprints(actions=XY, invariants={"x_small": "x"})
    plain = check(model)
    assert decompose(model, full).fallback is None

    def reason(split: Decomposition[Pair]) -> str | None:
        assert split.result == plain
        assert split.components == ()
        return split.fallback

    assert reason(decompose(model)) == "no footprints are declared"
    assert reason(decompose(model, Footprints(actions={"inc_x": XY["inc_x"]}))) == (
        "action 'inc_y' has no footprint"
    )
    assert reason(decompose(model, Footprints(actions=XY))) == (
        "invariant 'x_small' has no footprint"
    )
    assert reason(decompose(model, full, canonicalize=lambda s: s)) == "canonicalize is given"
    def menu_of(_state: Pair) -> list[Action[Pair]]:
        return actions

    dynamic = replace(model, actions_fn=menu_of)
    assert reason(decompose(dynamic, full)) == "the model has actions_fn"


def test_edge_invariants_and_other_states_fall_back() -> None:
    actions = [step("inc_x", "x"), looping("inc_y", "y")]
    edged = Model(init=Pair(), actions=actions, edge_invariants={"no": never("inc_x")})
    split = decompose(edged, Footprints(actions=XY))
    assert split.fallback == "the model has edge invariants"
    assert split.result == check(edged) and split.result.kind == "edge-invariant"

    numbers = Model[int](init=0, actions=[Action("inc", lambda s: s < 3, lambda s: s + 1)])
    split_numbers = decompose(numbers, Footprints(actions={"inc": Footprint()}))
    assert split_numbers.fallback == "the states are not dataclass instances"
    assert split_numbers.result == check(numbers)


def test_initial_states_must_be_every_combination() -> None:
    actions = [looping("inc_x", "x"), step("inc_y", "y", top=1)]
    def not_both(s: Pair) -> bool:
        return not (s.x == 2 and s.y == 0)

    invariants = {"not_both": not_both}
    footprints = Footprints(actions=XY, invariants={})
    grid = [Pair(x, y) for x in (0, 1) for y in (0, 1)]
    product = Model(init=grid, actions=actions)
    split = decompose(product, footprints)
    assert split.fallback is None
    assert split.result.ok and check(product).ok
    assert [c.states for c in split.components] == [3, 2, 1]

    diagonal = Model(init=[Pair(0, 0), Pair(1, 1)], actions=actions, invariants=invariants)
    split = decompose(diagonal, Footprints(actions=XY, invariants={"not_both": ["x", "z"]}))
    assert split.fallback == (
        "the initial states are not every combination of their per-component parts"
    )
    assert split.result == check(diagonal)


# -- differential: random models against plain check ---------------------------------------------

FIELDS = ("a", "b", "c", "d", "e")
VALUES = (0, 1, 2)


@dataclass(frozen=True)
class Five:
    a: int = 0
    b: int = 0
    c: int = 0
    d: int = 0
    e: int = 0


def table(reads: tuple[str, ...], outcomes: Callable[[], Any]) -> Callable[[Five], Any]:
    """Return a random pure function of the fields in ``reads``."""
    rows = {key: outcomes() for key in itertools.product(VALUES, repeat=len(reads))}
    return lambda s: rows[tuple(getattr(s, n) for n in reads)]


def random_model(rng: random.Random) -> tuple[Model[Five], Footprints]:
    """Build a random model whose actions and invariants do what their footprints say.

    Fields are drawn from a few groups, so some models split and some are one component.
    """
    groups = rng.choice(
        [[("a",), ("b",), ("c",), ("d", "e")], [("a", "b"), ("c", "d")], [("a", "b", "c")], [FIELDS]]
    )

    def some_fields(most: int) -> tuple[str, ...]:
        group = rng.choice(groups)
        return tuple(rng.sample(group, rng.randint(0, min(most, len(group)))))

    actions: list[Action[Five]] = []
    action_footprints: dict[str, Footprint] = {}
    for i in range(rng.randint(2, 6)):
        reads = some_fields(2)
        pool = [g for g in groups if set(reads) <= set(g)] if reads else groups
        writes = tuple(rng.sample(group := rng.choice(pool), rng.randint(1, min(2, len(group)))))
        guard = table(reads, lambda: rng.random() < 0.5)
        values = table(reads, lambda w=writes: {n: rng.choice(VALUES) for n in w})
        name = f"act{i}"
        actions.append(Action(name, guard, lambda s, values=values: replace(s, **values(s))))
        action_footprints[name] = Footprint(reads=reads, writes=writes)

    invariants: dict[str, Callable[[Five], bool]] = {}
    invariant_footprints: dict[str, tuple[str, ...]] = {}
    for i in range(rng.choice([0, 0, 1, 2])):
        reads = some_fields(2)
        invariants[f"inv{i}"] = table(reads, lambda: rng.random() < 0.9)
        invariant_footprints[f"inv{i}"] = reads

    terminal_reads: tuple[str, ...] | None = None
    kind = rng.choice(["default", "declared", "undeclared", "always"])
    if kind == "default":
        model = Model(init=Five(), actions=actions, invariants=invariants)
    elif kind == "always":
        model = Model(init=Five(), actions=actions, invariants=invariants, terminal=lambda s: True)
        terminal_reads = ()
    else:
        reads = tuple(rng.sample(FIELDS, rng.randint(0, 3)))
        terminal = table(reads, lambda: rng.random() < 0.6)
        model = Model(init=Five(), actions=actions, invariants=invariants, terminal=terminal)
        terminal_reads = reads if kind == "declared" else None

    if rng.random() < 0.3:  # several initial states: every combination of two fields
        first, second = rng.sample(FIELDS, 2)
        model.init = [
            replace(Five(), **{first: x, second: y})
            for x in rng.sample(VALUES, 2)
            for y in rng.sample(VALUES, 2)
        ]
    return model, Footprints(
        actions=action_footprints, invariants=invariant_footprints, terminal=terminal_reads
    )


def test_random_models_agree_with_plain_check() -> None:
    rng = random.Random(47)
    split_runs = violations = deadlocks = passes = 0
    for _ in range(600):
        model, footprints = random_model(rng)
        plain = check(model)
        depth, shortest = shortest_violations(model)
        split = decompose(model, footprints, perturbations=2)
        result = split.result

        assert result.ok == plain.ok == (depth == -1)
        if split.fallback is not None:
            assert result == plain
            continue
        split_runs += 1
        assert split.product_states == len(_reachable(model))
        if result.ok:
            passes += 1
            continue
        assert len(result.trace) == len(plain.trace) == depth + 1
        assert (result.kind, result.invariant) in shortest
        assert (plain.kind, plain.invariant) in shortest
        if len(shortest) == 1:
            assert (result.kind, result.invariant) == (plain.kind, plain.invariant)
        assert_real_run(model, result)
        violations += result.kind == "invariant"
        deadlocks += result.kind == "deadlock"
    # the generator must exercise the split path and both kinds of violation
    assert split_runs > 300 and passes > 150 and violations > 30 and deadlocks > 30


def _reachable(model: Model[Five]) -> set[Five]:
    actions = tuple(model.actions)
    seen = set(model.initial_states())
    queue = list(seen)
    while queue:
        state = queue.pop()
        for action in actions:
            if action.enabled(state) and (nxt := action.apply(state)) not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen
