import asyncio
import sqlite3
from collections.abc import Callable

import pytest

from musil import Action, Model
from musil.conformance import areplay_store, replay_store
from musil.machine import MemoryStore, Store


def _model() -> Model[str]:
    def move(name: str, source: str, target: str) -> Action[str]:
        return Action(name, lambda s: s == source, lambda _s: target)

    return Model(
        init="requested",
        actions=[
            move("grant", "requested", "granted"),
            move("deny", "requested", "denied"),
            move("revoke", "granted", "revoked"),
        ],
    )


class _Sqlite:
    """A real store. ``where`` is the condition that makes the write atomic."""

    def __init__(self, where: str = "status=?") -> None:
        self.where = where
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE TABLE grants(status TEXT)")
        self.db.execute("INSERT INTO grants VALUES ('requested')")

    def load(self) -> str:
        return str(self.db.execute("SELECT status FROM grants").fetchone()[0])

    def compare_and_set(self, expected: str, new: str) -> bool:
        sql = f"UPDATE grants SET status=? WHERE {self.where}"
        args = (new, expected) if "?" in self.where else (new,)
        return self.db.execute(sql, args).rowcount == 1


def test_a_correct_store_passes_every_allowed_and_refused_action():
    result = replay_store(_model(), _Sqlite)
    assert result.ok
    assert result.traces_run == 4 * 3  # four states, three action names


def test_a_write_that_ignores_the_expected_state_is_found():
    result = replay_store(_model(), lambda: _Sqlite(where="1"))
    assert result.divergence is not None
    assert result.divergence.action == "<stale write>"


class _Lossy(MemoryStore[str]):
    """Reads ``denied`` back as ``requested``."""

    def load(self) -> str:
        state = super().load()
        return "requested" if state == "denied" else state


class _NoWrite(MemoryStore[str]):
    """Reports success and writes nothing."""

    def compare_and_set(self, expected: str, new: str) -> bool:
        return True


@pytest.mark.parametrize(("make", "action"), [(_Lossy, "deny"), (_NoWrite, "grant")])
def test_the_first_differing_step_is_named(make: Callable[[str], Store[str]], action: str):
    result = replay_store(_model(), lambda: make("requested"))
    assert result.divergence is not None
    assert (result.divergence.step_index, result.divergence.action) == (1, action)


def test_a_factory_that_reuses_the_store_is_found():
    store = MemoryStore("requested")
    result = replay_store(_model(), lambda: store)
    assert result.divergence is not None
    assert result.divergence.action == "<init>"


def test_actions_from_a_function_are_covered():
    model = Model(
        init=0,
        actions_fn=lambda s: (
            [Action(f"to-{s + 1}", lambda _: True, lambda x: x + 1)] if s < 2 else []
        ),
    )
    result = replay_store(model, lambda: MemoryStore(0))
    assert result.ok
    assert result.traces_run == 3 * 2  # three states, two action names


def test_too_many_states_or_several_initial_states_raise():
    with pytest.raises(ValueError, match="max_states"):
        replay_store(_model(), _Sqlite, max_states=2)
    with pytest.raises(ValueError, match="one initial state"):
        replay_store(Model(init=["a", "b"]), lambda: MemoryStore("a"))


class _Async:
    def __init__(self, inner: Store[str]) -> None:
        self.inner = inner

    async def load(self) -> str:
        await asyncio.sleep(0)
        return self.inner.load()

    async def compare_and_set(self, expected: str, new: str) -> bool:
        await asyncio.sleep(0)
        return self.inner.compare_and_set(expected, new)


def test_the_async_variant_finds_the_same_differences():
    async def run() -> None:
        assert (await areplay_store(_model(), lambda: _Async(_Sqlite()))).ok
        assert not (await areplay_store(_model(), lambda: _Async(_Sqlite(where="1")))).ok

    asyncio.run(run())
