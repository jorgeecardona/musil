"""Run a checked ``Model`` as the application code.

``check`` explores the ``Action`` objects of a model. A ``Machine`` runs the same objects on the
application's state, so there is no second copy of the transition logic. A state change that does
not go through ``Machine.apply`` is not covered: the store must be the only writer.
"""

from __future__ import annotations

from collections.abc import Hashable
from threading import Lock
from typing import Protocol

from musil.core import Model, actions_source

__all__ = [
    "AsyncMachine",
    "AsyncStore",
    "Conflict",
    "Machine",
    "MemoryStore",
    "Refused",
    "Store",
]


class Refused(Exception):
    """The action is unknown, its guard is false, or its result breaks an invariant."""


class Conflict(Exception):
    """Another writer changed the state between ``load`` and ``compare_and_set``."""


class Store[S: Hashable](Protocol):
    """Where the application keeps the modelled state."""

    def load(self) -> S:
        """Return the current state."""
        ...

    def compare_and_set(self, expected: S, new: S) -> bool:
        """Write ``new`` only if the state still equals ``expected``, in one atomic step.

        Returns False and writes nothing otherwise.
        """
        ...


class AsyncStore[S: Hashable](Protocol):
    """``Store`` for an application that reads and writes with ``await``."""

    async def load(self) -> S:
        """Return the current state."""
        ...

    async def compare_and_set(self, expected: S, new: S) -> bool:
        """Same contract as ``Store.compare_and_set``."""
        ...


class MemoryStore[S: Hashable]:
    """A ``Store`` in process memory, safe to share between threads."""

    def __init__(self, state: S) -> None:
        self._state = state
        self._lock = Lock()

    def load(self) -> S:
        """Return the current state."""
        return self._state

    def compare_and_set(self, expected: S, new: S) -> bool:
        """Write ``new`` if the state still equals ``expected``."""
        with self._lock:
            if self._state != expected:
                return False
            self._state = new
            return True


class _Checked[S: Hashable]:
    """The guard and invariant checks, without any reading or writing."""

    def __init__(self, model: Model[S]) -> None:
        self._model = model
        self._actions = actions_source(model)

    def _next(self, name: str, before: S) -> S:
        for action in self._actions(before):
            if action.name == name and action.enabled(before):
                break
        else:
            raise Refused(f"{name}: not enabled in {before!r}")
        after = action.apply(before)
        for label, invariant in self._model.invariants.items():
            verdict = invariant(after)
            if isinstance(verdict, str) or not verdict:
                raise Refused(f"{name}: breaks invariant {label!r}: {after!r}")
        for label, edge in self._model.edge_invariants.items():
            verdict = edge(before, name, after)
            if isinstance(verdict, str) or not verdict:
                raise Refused(f"{name}: breaks edge invariant {label!r}: {before!r} -> {after!r}")
        return after


class Machine[S: Hashable](_Checked[S]):
    """Changes the state in a store only through the actions of a model."""

    def __init__(self, model: Model[S], store: Store[S]) -> None:
        super().__init__(model)
        self._store = store

    @property
    def state(self) -> S:
        """The current state in the store."""
        return self._store.load()

    def apply(self, name: str) -> S:
        """Run the action ``name`` on the current state and return the new state.

        Raises:
            Refused: nothing is written.
            Conflict: nothing is written. The caller decides whether to try again.
        """
        before = self._store.load()
        after = self._next(name, before)
        if not self._store.compare_and_set(before, after):
            raise Conflict(f"{name}: the state changed while the action ran")
        return after


class AsyncMachine[S: Hashable](_Checked[S]):
    """``Machine`` for an ``AsyncStore``."""

    def __init__(self, model: Model[S], store: AsyncStore[S]) -> None:
        super().__init__(model)
        self._store = store

    async def state(self) -> S:
        """The current state in the store."""
        return await self._store.load()

    async def apply(self, name: str) -> S:
        """Same as ``Machine.apply``, awaiting the store."""
        before = await self._store.load()
        after = self._next(name, before)
        if not await self._store.compare_and_set(before, after):
            raise Conflict(f"{name}: the state changed while the action ran")
        return after
