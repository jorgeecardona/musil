import asyncio
from dataclasses import dataclass, replace

import pytest

from musil import Action, Model, check
from musil.machine import AsyncMachine, Conflict, Machine, MemoryStore, Refused


@dataclass(frozen=True)
class Quota:
    used: int = 0


def _model(limit: int = 1) -> Model[Quota]:
    return Model(
        init=Quota(),
        actions=[
            Action("create", lambda s: s.used < limit, lambda s: replace(s, used=s.used + 1)),
        ],
        invariants={"under-limit": lambda s: s.used <= 1},
        terminal=lambda s: s.used >= limit,
    )


def test_the_checked_actions_run_the_application_state():
    model = _model()
    assert check(model).ok
    machine = Machine(model, MemoryStore(Quota()))
    assert machine.apply("create") == Quota(1)
    assert machine.state == Quota(1)


def test_a_false_guard_or_unknown_action_is_refused_and_writes_nothing():
    machine = Machine(_model(), MemoryStore(Quota(1)))
    for name in ("create", "delete"):
        with pytest.raises(Refused):
            machine.apply(name)
    assert machine.state == Quota(1)


def test_a_result_that_breaks_an_invariant_is_not_written():
    machine = Machine(_model(limit=2), MemoryStore(Quota(1)))
    with pytest.raises(Refused, match="under-limit"):
        machine.apply("create")
    assert machine.state == Quota(1)


class _OtherWriterStore(MemoryStore[Quota]):
    """Another writer acts between ``load`` and ``compare_and_set``."""

    def load(self) -> Quota:
        before = super().load()
        super().compare_and_set(before, Quota(before.used + 1))
        return before


def test_a_write_on_a_stale_state_is_a_conflict():
    store = _OtherWriterStore(Quota())
    with pytest.raises(Conflict):
        Machine(_model(), store).apply("create")


class _AsyncStore:
    def __init__(self) -> None:
        self.memory = MemoryStore(Quota())

    async def load(self) -> Quota:
        return self.memory.load()

    async def compare_and_set(self, expected: Quota, new: Quota) -> bool:
        return self.memory.compare_and_set(expected, new)


def test_async_machine_runs_and_refuses_like_machine():
    async def run() -> None:
        machine = AsyncMachine(_model(), _AsyncStore())
        assert await machine.apply("create") == Quota(1)
        with pytest.raises(Refused):
            await machine.apply("create")
        assert await machine.state() == Quota(1)

    asyncio.run(run())
