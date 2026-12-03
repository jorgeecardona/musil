"""A sweep that stops at ``max_states`` does not return a partial answer as a whole one (#49).

``solution_cardinality`` raises. ``reachable_violations`` and ``generate_traces`` raise unless the
caller passes ``truncated="ok"``. ``portfolio_coverage`` sets ``truncated`` and ``assert_covers``
fails. ``to_dot`` says the graph is truncated. A complete sweep behaves as before.
"""

from __future__ import annotations

from itertools import pairwise

import pytest

from musil import Action, Model, explore
from musil.conformance import generate_traces
from musil.core import reachable_violations
from musil.graph import to_dot
from musil.metrics import assert_covers, portfolio_coverage, solution_cardinality

CAP = 20
BOUND = 5


def _counter(bound: int | None) -> Model[int]:
    """Count up from 0, to ``bound`` or without end. The invariant breaks at every multiple of 7."""
    return Model(
        init=0,
        actions=[Action("inc", lambda s: bound is None or s < bound, lambda s: s + 1)],
        invariants={"not-multiple-of-7": lambda s: s == 0 or s % 7 != 0},
    )


def _parity(s: int) -> str:
    return "even" if s % 2 == 0 else "odd"


DECLARED = {"even": ["odd"], "odd": ["even"]}


# --- solution_cardinality


def test_solution_cardinality_raises_on_a_capped_sweep() -> None:
    with pytest.raises(ValueError, match="solution_cardinality: exploration truncated at max_states"):
        solution_cardinality(_counter(None), lambda s: s % 2 == 0, max_states=CAP)


def test_solution_cardinality_counts_on_a_complete_sweep() -> None:
    assert solution_cardinality(_counter(BOUND), lambda s: s % 2 == 0) == 3  # 0, 2, 4
    # A cap the sweep does not reach changes nothing.
    assert solution_cardinality(_counter(BOUND), lambda s: s % 2 == 0, max_states=BOUND + 2) == 3


# --- reachable_violations


def test_reachable_violations_raises_on_a_capped_sweep() -> None:
    with pytest.raises(ValueError, match=r"reachable_violations: .*2 violation\(s\) found so far"):
        reachable_violations(_counter(None), max_states=CAP)


def test_reachable_violations_raises_on_a_capped_sweep_with_no_violation() -> None:
    # The case that misled: an empty list from a cut sweep read as "no violation".
    with pytest.raises(ValueError, match=r"0 violation\(s\) found so far"):
        reachable_violations(_counter(None), max_states=5)


def test_reachable_violations_returns_the_partial_list_when_asked() -> None:
    found = reachable_violations(_counter(None), max_states=CAP, truncated="ok")
    assert [v.state for v in found] == [7, 14]


def test_reachable_violations_is_complete_on_a_complete_sweep() -> None:
    assert reachable_violations(_counter(BOUND)) == []
    assert [v.state for v in reachable_violations(_counter(15))] == [7, 14]
    assert [v.state for v in reachable_violations(_counter(15), truncated="ok")] == [7, 14]


# --- generate_traces


@pytest.mark.parametrize("cover", ["edges", "states"])
def test_generate_traces_raises_on_a_capped_sweep(cover: str) -> None:
    with pytest.raises(ValueError, match="generate_traces: exploration truncated at max_states"):
        generate_traces(_counter(None), cover=cover, max_states=CAP)


def test_generate_traces_returns_real_traces_of_the_explored_part_when_asked() -> None:
    model = _counter(None)
    traces = generate_traces(model, max_states=CAP, truncated="ok")
    graph = explore(model, max_states=CAP)
    assert traces
    for trace in traces:
        assert trace[0].action == "<init>" and trace[0].state == 0
        for prev, step in pairwise(trace):
            assert step.action == "inc" and step.state == prev.state + 1
    # Every recorded edge is covered. A frontier state has moves that are left out.
    covered = {(t[-2].state, t[-1].state) for t in traces}
    assert covered == {(s, edge[1]) for s in graph.states for edge in graph.edges[s]}
    assert graph.frontier
    assert any((s, s + 1) not in covered for s in graph.frontier)


def test_generate_traces_covers_every_transition_on_a_complete_sweep() -> None:
    traces = generate_traces(_counter(BOUND))
    assert {(t[-2].state, t[-1].state) for t in traces} == {(i, i + 1) for i in range(BOUND)}
    assert generate_traces(_counter(BOUND), truncated="ok") == traces
    assert len(generate_traces(_counter(BOUND), cover="states")) == BOUND + 1


# --- portfolio_coverage / assert_covers


def test_portfolio_coverage_flags_a_capped_exploration() -> None:
    assert portfolio_coverage([_counter(None)], get=_parity, declared=DECLARED, max_states=CAP).truncated
    assert portfolio_coverage(
        [explore(_counter(None), max_states=CAP)], get=_parity, declared=DECLARED
    ).truncated
    assert not portfolio_coverage([_counter(BOUND)], get=_parity, declared=DECLARED).truncated


def test_assert_covers_fails_on_a_capped_exploration() -> None:
    with pytest.raises(AssertionError, match="stopped at max_states"):
        assert_covers([_counter(None)], DECLARED, get=_parity, max_states=CAP)


def test_assert_covers_reports_an_undeclared_edge_found_before_the_cap() -> None:
    with pytest.raises(AssertionError, match="not in the declared table"):
        assert_covers([_counter(None)], {"even": ["odd"]}, get=_parity, max_states=CAP)


def test_assert_covers_passes_on_a_complete_exploration() -> None:
    report = assert_covers([_counter(BOUND)], DECLARED, get=_parity)
    assert report.ratio == 1 and not report.truncated


# --- to_dot


def test_to_dot_says_a_capped_graph_is_truncated() -> None:
    dot = to_dot(_counter(None), max_states=CAP)
    assert "TRUNCATED at max_states" in dot
    assert "style=dashed" in dot


def test_to_dot_of_a_complete_graph_has_no_truncation_mark() -> None:
    dot = to_dot(_counter(BOUND))
    assert "TRUNCATED" not in dot and "dashed" not in dot


def test_to_dot_highlight_on_a_frontier_state_keeps_both_styles() -> None:
    graph = explore(_counter(None), max_states=CAP)
    dot = to_dot(graph, highlight=graph.frontier)
    assert 'style="filled,dashed"' in dot
