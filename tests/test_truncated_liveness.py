"""A liveness violation reported on a capped exploration is a violation of the whole model (#48).

``explore`` leaves the states at the cut (``Graph.frontier``) with missing edges. A verdict that
depends on them is ``kind="truncated"``. A violation made only of fully explored states is reported.
"""

from __future__ import annotations

import pickle
import random
from collections.abc import Callable

import pytest

from musil import Action, Model, Result, check_liveness, explore
from musil.core import Graph
from musil.diffing import diff
from musil.env import check_liveness_open
from musil.fsm import assert_covers_table
from musil.liveness import LivenessResult, check_liveness_of
from musil.ltl import LTL, Atom, Until, check_ltl
from musil.por import Ample, explore_por
from musil.refine import RefinementMonitor
from musil.symmetry import Canonicalizer

FAR = 1_000_000


def _same(s: int) -> int:
    return s


def _no_swaps(_s: int) -> tuple[int, ...]:
    return ()


# A symmetry group with one element: the reduced path runs, and the graph is the same.
IDENTITY: Canonicalizer[int] = Canonicalizer(canonical=_same, swaps=_no_swaps)


def _true(_s: int) -> bool:
    return True


def _finally(goal: Callable[[int], bool]) -> LTL[int]:
    """``true U goal``: the same property as ``F goal``, checked by the general engine."""
    return Until(Atom("true", _true), Atom("goal", goal))


def _counter() -> Model[int]:
    """The model of the issue: it counts to 50 and stops. Every run reaches 50."""
    return Model(init=0, actions=[Action[int]("inc", lambda s: s < 50, lambda s: s + 1)])


def _spinner() -> Model[int]:
    """State 0 can loop on itself forever or start an unbounded count. The loop at 0 is real."""
    return Model(
        init=0,
        actions=[
            Action[int]("spin", lambda s: s == 0, lambda s: s),
            Action[int]("grow", lambda s: s >= 0, lambda s: s + 1),
        ],
    )


def _trapped() -> Model[int]:
    """State 0 can step to -1, a dead end, or start an unbounded count. The dead end is real."""
    return Model(
        init=0,
        actions=[
            Action[int]("trap", lambda s: s == 0, lambda s: -1),
            Action[int]("grow", lambda s: s >= 0, lambda s: s + 1),
        ],
    )


def _cut_mid_state() -> Model[int]:
    """0 -> 1 -> 2, then state 2 has ``spin`` (to itself), ``new`` (to 3) and ``exit`` (to the goal 99).

    With ``max_states=4`` the cap hits while state 2 is expanded: ``spin`` and ``new`` are recorded and
    ``exit`` is not. With ``exit`` weakly fair, every fair run reaches 99.
    """
    return Model(
        init=0,
        actions=[
            Action[int]("step", lambda s: s < 2, lambda s: s + 1),
            Action[int]("spin", lambda s: s == 2, lambda s: s),
            Action[int]("new", lambda s: s == 2, lambda s: 3),
            Action[int]("exit", lambda s: s in (2, 3), lambda s: 99),
        ],
    )


def _is_truncated(result: Result[int] | LivenessResult[int]) -> bool:
    return not result.ok and result.kind == "truncated" and result.truncated


# --- Graph.frontier ------------------------------------------------------------------------------


def test_frontier_is_empty_on_a_complete_graph() -> None:
    graph = explore(_counter())
    assert not graph.truncated and graph.frontier == frozenset()


def test_frontier_holds_the_states_not_expanded() -> None:
    graph = explore(_counter(), max_states=10)
    assert graph.truncated
    # 8 was being expanded when 9 hit the cap. 9 was never expanded.
    assert graph.frontier == frozenset({8, 9})
    assert graph.edges[9] == ()


def test_frontier_holds_the_state_the_cap_interrupted() -> None:
    graph = explore(_cut_mid_state(), max_states=4)
    assert graph.frontier == frozenset({2, 3})
    assert [name for name, _t in graph.edges[2]] == ["spin", "new"]  # ``exit`` is missing


def test_frontier_of_explore_por_and_pickle() -> None:
    everything: Ample[int] = lambda _state, enabled: enabled  # noqa: E731
    graph = explore_por(_counter(), ample=everything, max_states=10)
    assert graph.frontier == frozenset({8, 9})
    assert explore_por(_counter(), ample=everything).frontier == frozenset()
    assert pickle.loads(pickle.dumps(graph.frontier)) == graph.frontier


# --- the goal is beyond the cap: inconclusive ----------------------------------------------------


def test_the_reproduction_of_the_issue_is_truncated() -> None:
    result = check_liveness(_counter(), goal=lambda s: s == 50, max_states=10)
    assert _is_truncated(result)
    assert result.stem == () and result.cycle == ()
    assert check_liveness(_counter(), goal=lambda s: s == 50).ok


@pytest.mark.parametrize("everywhere", [False, True])
def test_goal_beyond_the_cap_is_truncated_in_every_form(everywhere: bool) -> None:
    def goal(s: int) -> bool:
        return s == 50

    model = _counter()
    assert _is_truncated(check_liveness(model, goal=goal, everywhere=everywhere, max_states=10))
    assert _is_truncated(check_liveness(model, goal=goal, fair=["inc"], everywhere=everywhere, max_states=10))
    assert _is_truncated(check_liveness(model, goal=goal, leadsto_from=lambda s: s == 3, max_states=10))
    assert _is_truncated(check_liveness_of(explore(model, max_states=10), goal=goal, everywhere=everywhere))
    assert _is_truncated(check_liveness_open(model, goal=goal, everywhere=everywhere, max_states=10).result)
    assert _is_truncated(check_liveness(model, goal=goal, everywhere=everywhere, max_states=10, canonicalize=IDENTITY))
    assert _is_truncated(
        check_liveness(model, goal=goal, fair=["inc"], everywhere=everywhere, max_states=10, canonicalize=IDENTITY)
    )


# --- a violation inside the explored part is still reported --------------------------------------


@pytest.mark.parametrize("canonicalize", [None, IDENTITY])
def test_a_loop_of_expanded_states_is_reported_under_a_small_cap(canonicalize: Canonicalizer[int] | None) -> None:
    result = check_liveness(_spinner(), goal=lambda s: s == FAR, max_states=6, canonicalize=canonicalize)
    assert not result.ok and result.kind == "fair-cycle"
    assert [step.state for step in result.stem] == [0]
    assert [(step.action, step.state) for step in result.cycle] == [("spin", 0)]


@pytest.mark.parametrize("canonicalize", [None, IDENTITY])
def test_a_fair_action_removes_the_loop_and_the_result_is_truncated(canonicalize: Canonicalizer[int] | None) -> None:
    # With ``grow`` weakly fair the loop at 0 is not a fair run, and the goal is beyond the cap.
    result = check_liveness(
        _spinner(), goal=lambda s: s == FAR, fair=["grow"], max_states=6, canonicalize=canonicalize
    )
    assert _is_truncated(result)


@pytest.mark.parametrize("canonicalize", [None, IDENTITY])
def test_a_dead_end_that_was_expanded_is_reported_under_a_small_cap(canonicalize: Canonicalizer[int] | None) -> None:
    # -1 is expanded before the cap hits and has no move: the cut is elsewhere.
    result = check_liveness(_trapped(), goal=lambda s: s == FAR, max_states=6, canonicalize=canonicalize)
    assert not result.ok and result.kind == "p-unreachable"
    assert [step.state for step in result.stem] == [0, -1]
    assert result.cycle == ()


def test_a_trap_loop_that_reaches_no_cut_state_is_p_unreachable() -> None:
    # 0 -> -1 -> -2 -> -1: a closed set of expanded states with no goal.
    model = Model(
        init=0,
        actions=[
            Action[int]("trap", lambda s: s == 0, lambda s: -1),
            Action[int]("down", lambda s: s == -1, lambda s: -2),
            Action[int]("up", lambda s: s == -2, lambda s: -1),
            Action[int]("grow", lambda s: s >= 0, lambda s: s + 1),
        ],
    )
    result = check_liveness(model, goal=lambda s: s == FAR, fair=["grow"], max_states=8)
    assert not result.ok and result.kind == "p-unreachable"
    assert result.witness == -1


# --- fairness reads the edges of the loop: a cut state is not trusted ----------------------------


@pytest.mark.parametrize("canonicalize", [None, IDENTITY])
def test_a_loop_through_a_state_with_partial_edges_is_truncated(canonicalize: Canonicalizer[int] | None) -> None:
    def goal(s: int) -> bool:
        return s == 99

    model = _cut_mid_state()
    assert check_liveness(model, goal=goal, fair=["exit"], canonicalize=canonicalize).ok
    # The recorded edges of state 2 lack ``exit``, so its ``spin`` loop looks fair. It is not.
    assert _is_truncated(check_liveness(model, goal=goal, fair=["exit"], max_states=4, canonicalize=canonicalize))
    assert _is_truncated(
        check_liveness(model, goal=goal, fair_strong=["exit"], max_states=4, canonicalize=canonicalize)
    )


def test_check_liveness_of_reads_the_frontier_of_the_graph() -> None:
    def goal(s: int) -> bool:
        return s == 99

    edges = {2: (("spin", 2), ("new", 3)), 3: ()}
    cut = Graph(initial=(2,), states=(2, 3), edges=edges, truncated=True, frontier=frozenset({2, 3}))
    assert _is_truncated(check_liveness_of(cut, goal=goal, fair=["exit"]))
    # The same edges with state 2 declared expanded: its loop is then a real fair cycle.
    expanded = Graph(initial=(2,), states=(2, 3), edges=edges, truncated=True, frontier=frozenset({3}))
    assert check_liveness_of(expanded, goal=goal, fair=["exit"]).kind == "fair-cycle"
    # A truncated graph that does not say where the cut is: nothing on it is trusted.
    unknown = Graph(initial=(2,), states=(2, 3), edges=edges, truncated=True)
    assert _is_truncated(check_liveness_of(unknown, goal=goal))
    # Not truncated: state 3 is a real dead end.
    complete = Graph(initial=(2,), states=(2, 3), edges=edges)
    assert check_liveness_of(complete, goal=goal).kind == "p-unreachable"


# --- check_ltl -----------------------------------------------------------------------------------


@pytest.mark.parametrize("fair", [None, ["inc"]])
def test_ltl_goal_beyond_the_cap_is_truncated(fair: list[str] | None) -> None:
    formula = _finally(lambda s: s == 50)
    assert check_ltl(_counter(), formula, fair=fair).ok
    # Before #48 the general engine added a stutter loop at the cut and reported it.
    assert _is_truncated(check_ltl(_counter(), formula, fair=fair, max_states=10))


def test_ltl_loop_of_real_moves_is_reported_under_a_small_cap() -> None:
    result = check_ltl(_spinner(), _finally(lambda s: s == FAR), max_states=6)
    assert isinstance(result, Result)
    assert not result.ok and result.kind == "ltl" and result.truncated
    assert {step.state for step in result.trace} == {0}


def test_ltl_stutter_at_a_real_dead_end_is_reported_under_a_small_cap() -> None:
    for fair in (None, ["grow"]):
        result = check_ltl(_trapped(), _finally(lambda s: s == FAR), fair=fair, max_states=6)
        assert isinstance(result, Result)
        assert not result.ok and result.kind == "ltl"
        assert result.trace[-1].state == -1 and result.trace[-1].action == "<stutter>"


def test_ltl_fair_run_is_not_invented_at_the_cut() -> None:
    # With ``grow`` fair the loop at 0 is not a fair run. The only other runs go past the cap.
    assert _is_truncated(check_ltl(_spinner(), _finally(lambda s: s == FAR), fair=["grow"], max_states=6))


# --- differential: a capped violation is a violation without the cap -----------------------------

_NAMES = ("a", "b", "c")


def _random_model(rng: random.Random) -> tuple[Model[int], frozenset[int]]:
    """A random model over 3..7 integer states with up to three actions, and a random goal set."""
    size = rng.randint(3, 7)
    actions: list[Action[int]] = []
    for name in _NAMES[: rng.randint(1, 3)]:
        moves = {s: rng.randrange(size) for s in range(size) if rng.random() < 0.55}
        actions.append(Action[int](name, lambda s, m=moves: s in m, lambda s, m=moves: m[s]))
    goal = frozenset(s for s in range(size) if rng.random() < 0.25)
    return Model(init=0, actions=actions), goal


def test_differential_a_capped_violation_is_a_violation_of_the_full_model() -> None:
    rng = random.Random(48)
    violations = truncated = 0
    for _ in range(300):
        model, goal_set = _random_model(rng)
        names = [a.name for a in model.actions]
        weak = [n for n in names if rng.random() < 0.4]
        strong = [n for n in names if n not in weak and rng.random() < 0.3]
        everywhere = rng.random() < 0.4
        trigger = frozenset(s for s in range(7) if rng.random() < 0.3) if rng.random() < 0.3 else None
        leadsto: Callable[[int], bool] | None = None if trigger is None else trigger.__contains__
        general = _finally(goal_set.__contains__)
        ltl_fair = weak[:1] or None

        def live(cap: int, canonicalize: Canonicalizer[int] | None) -> LivenessResult[int]:
            return check_liveness(
                model, goal=goal_set.__contains__, fair=weak, fair_strong=strong, everywhere=everywhere,  # noqa: B023
                leadsto_from=leadsto, max_states=cap, canonicalize=canonicalize,  # noqa: B023
            )

        full = [
            live(FAR, None),
            live(FAR, IDENTITY),
            check_ltl(model, general),
            check_ltl(model, general, fair=ltl_fair),
        ]
        assert full[0].ok == full[1].ok
        assert all(r.kind != "truncated" for r in full)
        for cap in (1, 2, 3, 4, 5, 6):
            capped = [
                live(cap, None),
                live(cap, IDENTITY),
                check_ltl(model, general, max_states=cap),
                check_ltl(model, general, fair=ltl_fair, max_states=cap),
            ]
            for whole, cut in zip(full, capped, strict=True):
                if cut.kind == "truncated":
                    truncated += 1
                    continue
                # A verdict on the capped graph, ok or not, is the verdict of the whole model.
                assert cut.ok == whole.ok, (cap, model, goal_set, weak, strong, everywhere, trigger, str(cut))
                violations += not cut.ok
    # The sample has both outcomes many times, so the comparison is not empty.
    assert violations > 200 and truncated > 200


# --- the other functions that explore with max_states --------------------------------------------


def test_refinement_monitor_refuses_a_truncated_model() -> None:
    with pytest.raises(ValueError, match="truncated at max_states"):
        RefinementMonitor(_counter(), _same, max_states=10)
    assert RefinementMonitor(_counter(), _same).observe(0) is None


def test_assert_covers_table_fails_on_a_truncated_exploration() -> None:
    def status(s: int) -> str:
        return "low" if s < 25 else "high"

    table = {"low": frozenset({"high"})}
    assert_covers_table(_counter(), table, get=status)
    with pytest.raises(AssertionError, match="stopped at max_states"):
        assert_covers_table(_counter(), table, get=status, max_states=10)


def test_diff_refuses_a_truncated_exploration() -> None:
    assert diff(_counter(), _counter()).equivalent
    with pytest.raises(ValueError, match="truncated at max_states"):
        diff(_counter(), _counter(), max_states=10)
