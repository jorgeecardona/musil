"""A check that stops at ``max_states`` is not ok (#47).

With no violation found, every entry point returns ``ok=False``, ``kind="truncated"``,
``truncated=True``. A violation found before the cap keeps its own kind.
"""

from __future__ import annotations

import pickle
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import pytest

from musil import (
    Action,
    Model,
    Result,
    assert_ok,
    assert_violates,
    check,
    check_all,
    check_liveness,
    explore,
)
from musil import __main__ as cli
from musil.cache import (
    _digest,  # pyright: ignore[reportPrivateUsage]
    check_cached,
)
from musil.core import check_of
from musil.env import check_liveness_open, check_open
from musil.liveness import LivenessResult, check_liveness_of
from musil.ltl import Always, And, Atom, Eventually, Until, check_ltl
from musil.parallel import parallel_check
from musil.patterns import eventually

CAP = 50


@dataclass(frozen=True)
class N:
    n: int = 0


def _inc(s: N) -> N:
    return N(s.n + 1)


def _always_enabled(_s: N) -> bool:
    return True


def _below_three(s: N) -> bool:
    return s.n < 3


def _non_negative(s: N) -> bool:
    return s.n >= 0


def _past_three(s: N) -> bool:
    return s.n >= 3


def _unbounded(*, broken: bool = False) -> Model[N]:
    """An unbounded counter. With ``broken``, the invariant fails at n=3, well before the cap."""
    return Model(
        init=N(0),
        actions=[Action("inc", _always_enabled, _inc)],
        invariants={"below-three": _below_three} if broken else {},
    )


def _is_truncated(result: Result[N] | LivenessResult[N]) -> bool:
    return not result.ok and not bool(result) and result.kind == "truncated" and result.truncated


# --- check ---------------------------------------------------------------------------------------


def test_check_capped_clean_sweep_is_not_ok() -> None:
    result = check(_unbounded(), max_states=CAP)
    assert _is_truncated(result)
    assert result.states_explored == CAP
    assert result.trace == ()


def test_check_reports_a_violation_found_before_the_cap() -> None:
    result = check(_unbounded(broken=True), max_states=CAP)
    assert not result.ok and result.kind == "invariant" and result.invariant == "below-three"
    assert not result.truncated
    assert result.witness == N(3)


def test_a_complete_sweep_is_still_ok() -> None:
    bounded = Model(init=N(0), actions=[Action("inc", _below_three, _inc)], terminal=_past_three)
    result = check(bounded, max_states=CAP)
    assert result.ok and result.kind is None and not result.truncated


def test_str_says_inconclusive_with_the_states_explored() -> None:
    text = str(check(_unbounded(), max_states=CAP))
    assert text.startswith("INCONCLUSIVE: stopped at max_states")
    assert f"{CAP} states explored" in text
    assert "OK" not in text


def test_str_of_the_old_shape_is_inconclusive_too() -> None:
    old: Result[N] = Result(ok=True, states_explored=7, truncated=True)
    assert str(old).startswith("INCONCLUSIVE: stopped at max_states (7 states explored")


# --- the other safety entry points ---------------------------------------------------------------


def test_check_all_capped_clean_sweep_is_one_truncated_entry() -> None:
    results = check_all(_unbounded(), max_states=CAP)
    assert len(results) == 1
    assert _is_truncated(results[0])


def test_check_all_keeps_the_violations_found_before_the_cap() -> None:
    results = check_all(_unbounded(broken=True), max_states=CAP)
    assert [r.kind for r in results] == ["invariant"]
    assert results[0].truncated and not results[0].ok


def test_check_of_capped_graph_is_not_ok() -> None:
    graph = explore(_unbounded(), max_states=CAP)
    assert graph.truncated
    assert _is_truncated(check_of(graph, _unbounded()))


def test_check_of_reports_a_violation_in_a_capped_graph() -> None:
    model = _unbounded(broken=True)
    result = check_of(explore(model, max_states=CAP), model)
    assert result.kind == "invariant" and result.invariant == "below-three"


def test_parallel_check_capped_clean_sweep_is_not_ok() -> None:
    result = parallel_check(_unbounded(), workers=2, max_states=CAP)
    assert _is_truncated(result)


def test_parallel_check_reports_a_violation_found_before_the_cap() -> None:
    result = parallel_check(_unbounded(broken=True), workers=2, max_states=CAP)
    assert result.kind == "invariant" and result.invariant == "below-three"


# --- liveness ------------------------------------------------------------------------------------


def test_check_liveness_capped_is_not_ok_when_no_bad_state_was_seen() -> None:
    result = check_liveness(_unbounded(), goal=_non_negative, max_states=CAP)
    assert _is_truncated(result)
    assert result.stem == () and result.cycle == ()


def test_check_liveness_capped_is_not_ok_when_every_seen_run_reaches_the_goal() -> None:
    # 0, 1, 2 are non-goal states and each reaches the goal inside the explored part.
    result = check_liveness(_unbounded(), goal=_past_three, max_states=CAP)
    assert _is_truncated(result)


def test_check_liveness_of_capped_graph_is_not_ok() -> None:
    graph = explore(_unbounded(), max_states=CAP)
    assert _is_truncated(check_liveness_of(graph, goal=_past_three))


def test_check_liveness_with_canonicalize_capped_is_not_ok() -> None:
    result = check_liveness(_unbounded(), goal=_past_three, max_states=CAP, canonicalize=lambda s: s)
    assert _is_truncated(result)


def test_liveness_str_says_inconclusive_with_the_states_explored() -> None:
    text = str(check_liveness(_unbounded(), goal=_past_three, goal_name="past-three", max_states=CAP))
    assert text.startswith("INCONCLUSIVE: stopped at max_states")
    assert f"{CAP} states explored" in text
    assert "past-three" in text
    assert "OK" not in text


# --- LTL -----------------------------------------------------------------------------------------

_NON_NEGATIVE = Atom("non-negative", _non_negative)
_BELOW_THREE = Atom("below-three", _below_three)
_PAST_THREE = Atom("past-three", _past_three)


def test_check_ltl_safety_form_capped_is_not_ok() -> None:
    assert _is_truncated(check_ltl(_unbounded(), Always(_NON_NEGATIVE), max_states=CAP))


def test_check_ltl_liveness_form_capped_is_not_ok() -> None:
    result = check_ltl(_unbounded(), Eventually(_PAST_THREE), max_states=CAP)
    assert isinstance(result, LivenessResult)
    assert _is_truncated(result)


def test_check_ltl_general_engine_capped_is_not_ok() -> None:
    formula = Until(_NON_NEGATIVE, _PAST_THREE)
    assert _is_truncated(check_ltl(_unbounded(), formula, max_states=CAP))


def test_check_ltl_general_engine_with_fairness_capped_is_not_ok() -> None:
    formula = Until(_NON_NEGATIVE, _PAST_THREE)
    assert _is_truncated(check_ltl(_unbounded(), formula, fair=["inc"], max_states=CAP))


def test_check_ltl_conjunction_reports_a_violation_after_a_capped_left_side() -> None:
    result = check_ltl(_unbounded(), And(Always(_NON_NEGATIVE), Always(_BELOW_THREE)), max_states=CAP)
    assert not result.ok and result.kind == "invariant"


def test_check_ltl_conjunction_capped_on_both_sides_is_not_ok() -> None:
    result = check_ltl(_unbounded(), And(Always(_NON_NEGATIVE), Always(_NON_NEGATIVE)), max_states=CAP)
    assert _is_truncated(result)


def test_pattern_helper_capped_is_not_ok() -> None:
    assert _is_truncated(eventually(_unbounded(), _past_three, max_states=CAP))


# --- open systems --------------------------------------------------------------------------------


def test_check_open_capped_is_not_ok() -> None:
    result = check_open(_unbounded(), max_states=CAP)
    assert not result.ok and not bool(result)
    assert result.kind == "truncated" and result.truncated
    assert "INCONCLUSIVE: stopped at max_states" in str(result)
    with pytest.raises(AssertionError, match="max_states"):
        assert_ok(result)
    assert_ok(result, truncated="ok")
    with pytest.raises(AssertionError, match="proves nothing"):
        assert_violates(result)


def test_check_open_reports_a_violation_found_before_the_cap() -> None:
    result = check_open(_unbounded(broken=True), max_states=CAP)
    assert result.kind == "invariant" and not result.truncated


def test_check_liveness_open_capped_is_not_ok() -> None:
    result = check_liveness_open(_unbounded(), goal=_past_three, max_states=CAP)
    assert not result.ok and not bool(result)
    assert result.kind == "truncated" and result.truncated
    with pytest.raises(AssertionError, match="max_states"):
        assert_ok(result)
    assert_ok(result, truncated="ok")
    with pytest.raises(AssertionError, match="proves nothing"):
        assert_violates(result)


# --- assert_ok / assert_violates -----------------------------------------------------------------


def test_assert_ok_fails_on_a_truncated_result_by_default() -> None:
    result = check(_unbounded(), max_states=CAP)
    with pytest.raises(AssertionError) as excinfo:
        assert_ok(result)
    text = str(excinfo.value)
    assert "stopped at max_states" in text and "raise max_states or pass truncated='ok'" in text
    with pytest.raises(AssertionError, match=r"^counter\n"):
        assert_ok(result, "counter")


def test_assert_ok_accepts_a_truncated_result_on_request() -> None:
    assert_ok(check(_unbounded(), max_states=CAP), truncated="ok")
    assert_ok(check_liveness(_unbounded(), goal=_past_three, max_states=CAP), truncated="ok")


def test_assert_ok_truncated_ok_still_fails_on_a_violation() -> None:
    with pytest.raises(AssertionError, match="INVARIANT VIOLATED"):
        assert_ok(check(_unbounded(broken=True), max_states=CAP), truncated="ok")
    capped_with_violation = check_all(_unbounded(broken=True), max_states=CAP)[0]
    with pytest.raises(AssertionError, match="INVARIANT VIOLATED"):
        assert_ok(capped_with_violation, truncated="ok")


def test_assert_violates_fails_on_a_truncated_result() -> None:
    for result in (
        check(_unbounded(), max_states=CAP),
        check_liveness(_unbounded(), goal=_past_three, max_states=CAP),
    ):
        with pytest.raises(AssertionError, match="cut at max_states and proves nothing"):
            assert_violates(result)
        with pytest.raises(AssertionError, match="cut at max_states and proves nothing"):
            assert_violates(result, kind="truncated")


def test_assert_violates_accepts_a_violation_found_before_the_cap() -> None:
    assert_violates(check(_unbounded(broken=True), max_states=CAP), kind="invariant", invariant="below-three")


# --- check_cached --------------------------------------------------------------------------------


def test_check_cached_capped_is_not_ok_on_miss_and_on_hit(tmp_path: Path) -> None:
    miss = check_cached(_unbounded(), version="v1", cache_dir=tmp_path, max_states=CAP)
    hit = check_cached(_unbounded(), version="v1", cache_dir=tmp_path, max_states=CAP)
    assert _is_truncated(miss)
    assert hit == miss


def test_check_cached_does_not_serve_an_old_truncated_entry_as_ok(tmp_path: Path) -> None:
    model = _unbounded()
    digest = _digest(model, version="v1", max_states=CAP, canonicalize=None, key=None)
    old: Result[N] = Result(ok=True, states_explored=CAP, truncated=True)  # the shape before #47
    (tmp_path / f"{digest}.pkl").write_bytes(pickle.dumps(old))
    result = check_cached(model, version="v1", cache_dir=tmp_path, max_states=CAP)
    assert _is_truncated(result)
    assert result.states_explored == CAP


# --- CLI -----------------------------------------------------------------------------------------


def test_cli_exits_one_when_the_sweep_stops_at_max_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    model = tmp_path / "runaway.py"
    model.write_text(
        "from dataclasses import dataclass\n"
        "from musil import Action, Model\n"
        "@dataclass(frozen=True)\n"
        "class S:\n    n: int = 0\n"
        "MODEL = Model(init=S(0), actions=[Action('inc', lambda s: True, lambda s: S(s.n + 1))])\n",
        encoding="utf-8",
    )
    # The CLI has no max_states option; lower the cap so the test does not sweep a million states.
    monkeypatch.setattr(cli, "check", partial(check, max_states=CAP))
    assert cli.main([str(model)]) == 1
    assert "INCONCLUSIVE: stopped at max_states" in capsys.readouterr().out
