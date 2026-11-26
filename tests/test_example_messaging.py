"""The messaging pattern examples give the verdicts their docstrings state."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Hashable
from pathlib import Path
from types import ModuleType
from typing import Any

from musil import Model, check, check_liveness, explore

_EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, _EXAMPLES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _reachable[S: Hashable](model: Model[S], predicate: Callable[[S], bool]) -> bool:
    return any(predicate(s) for s in explore(model).states)


def test_req_rep_deadlocks_only_when_the_handler_skips_the_reply() -> None:
    example = _load("messaging_req_rep")
    assert check(example.req_rep_model(may_skip=False)).ok
    result = check(example.req_rep_model())
    assert result.kind == "deadlock"
    assert result.action_names == ("req_send", "rep_recv", "rep_skip")


def test_query_may_end_with_zero_replies() -> None:
    example = _load("messaging_query")

    def final_and_empty(s: Any) -> bool:
        return s.ended == "final" and all(x.received == 0 for x in s.sources)

    assert check(example.query_model()).ok
    assert _reachable(example.query_model(), final_and_empty)
    assert check(example.query_model(queryables=0)).ok


def test_query_needs_the_timeout_for_a_hang_and_for_a_lost_message() -> None:
    example = _load("messaging_query")
    assert example.query_ends(example.query_model())
    assert example.query_ends(example.query_model(timeout=False, hang=False, lossy=False))
    assert not example.query_ends(example.query_model(timeout=False, hang=True, lossy=False))
    assert not example.query_ends(example.query_model(timeout=False, hang=False, lossy=True))


def test_query_final_includes_every_reply_only_on_a_lossless_link() -> None:
    example = _load("messaging_query")
    assert check(example.query_model(lossy=False, expect_all=True)).ok
    lost = check(example.query_model(queryables=1, expect_all=True))
    assert lost.invariant == "final-means-all-received"


def test_dealer_router_needs_a_request_id_and_a_timeout() -> None:
    example = _load("messaging_dealer_router")
    wrong = check(example.dealer_router_model(request_id=False))
    assert wrong.invariant == "reply-matches-request"
    assert check(example.dealer_router_model(request_id=True)).ok
    stuck = check(example.dealer_router_model(request_id=True, timeout=False))
    assert stuck.kind == "deadlock"


def test_pub_sub_loses_messages_for_two_reasons() -> None:
    example = _load("messaging_pub_sub")
    assert check(example.pub_sub_model()).ok
    late = check(example.pub_sub_model(expect_all=True))
    assert late.invariant == "every-message-received"
    full = check(example.pub_sub_model(subscribed=True, expect_all=True))
    assert full.invariant == "every-message-received"
    assert "subscribe" not in full.action_names
    assert _reachable(example.pub_sub_model(subscribed=True), example.has_gap)


def test_push_blocks_when_full_and_a_crash_loses_the_whole_queue() -> None:
    example = _load("messaging_push_pull")
    assert check(example.push_pull_model(crashes=0)).ok
    assert _reachable(example.push_pull_model(crashes=0), example.send_blocked)
    assert check(example.push_pull_model()).invariant == "no-task-lost"
    assert _reachable(example.push_pull_model(), lambda s: len(example.lost_tasks(s)) > 1)


def test_ack_queue_loses_nothing_and_may_run_a_task_twice() -> None:
    example = _load("messaging_push_pull")
    assert check(example.ack_queue_model()).ok
    assert check_liveness(
        example.ack_queue_model(), goal=lambda s: len(s.acked) == example.ACK_TASKS
    ).ok
    twice = check(example.ack_queue_model(crashes=0, exactly_once=True))
    assert twice.invariant == "at-most-once"


def test_zenoh_drop_loses_messages_and_never_disconnects() -> None:
    example = _load("messaging_zenoh_pub_sub")
    assert check(example.zenoh_model("drop")).ok
    lost = check(example.zenoh_model("drop", expect_all=True))
    assert lost.invariant == "connected-get-every-message"
    assert not _reachable(example.zenoh_model("drop"), lambda s: not s.links[0].connected)


def test_zenoh_block_delivers_all_but_a_stalled_subscriber_delays_the_others() -> None:
    example = _load("messaging_zenoh_pub_sub")
    model = example.zenoh_model("block", expect_all=True)
    assert check(model).ok

    def other_waits(s: Any) -> bool:
        waiting = s.published not in s.links[1].queue + s.links[1].received
        return example.blocked(s) and s.cursor == 0 and s.links[0].stalled and waiting

    assert _reachable(model, other_waits)
    assert _reachable(model, lambda s: not s.links[0].connected)
    assert check_liveness(
        model, goal=lambda s: s.published == example.MESSAGES and s.cursor is None
    ).ok
