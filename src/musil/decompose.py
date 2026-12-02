"""Check a model of independent parts one part at a time (#47).

Declare the state fields each action reads and writes, and the fields each invariant reads.
``check_decomposed`` splits the fields into components that share no action and no invariant,
explores each component alone, and returns the ``Result`` that ``check`` returns on the whole model.
Three independent settings of three values cost 3 + 3 + 3 states, not 27.

The declarations are not trusted. Every explored step is compared with them, and a counterexample is
replayed on the whole model before it is returned. A wrong declaration raises ``FootprintError``.

A model that cannot be split is checked by plain ``check``, and ``Decomposition.fallback`` says why.
The conditions and the proof are in ``docs/decompose.md``.

A ``Footprint`` here is a set of field names. It is not ``Model.footprint``, which is the cache key
of ``actions_fn``.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Collection, Hashable, Iterator, Mapping
from dataclasses import dataclass, field, fields, is_dataclass, replace
from typing import Any, cast

from musil.core import Action, Model, Result, Step, check

__all__ = [
    "Component",
    "Decomposition",
    "Footprint",
    "FootprintError",
    "Footprints",
    "check_decomposed",
    "decompose",
]

_DEFAULT_TERMINAL = next(f.default for f in fields(Model) if f.name == "terminal")


class FootprintError(ValueError):
    """A declared footprint does not match what the model does."""


@dataclass(frozen=True, slots=True)
class Footprint:
    """The state fields one action uses.

    ``reads`` are the fields that ``enabled`` and ``apply`` look at. ``writes`` are the fields that
    ``apply`` may change. A field that is incremented is in both. Each takes one field name or a
    collection of names.
    """

    reads: Collection[str] = frozenset()
    writes: Collection[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "reads", _names(self.reads))
        object.__setattr__(self, "writes", _names(self.writes))


@dataclass(frozen=True, slots=True)
class Footprints:
    """The declared footprints of a model: one per action name and one per invariant name.

    ``invariants`` maps an invariant name to the fields it reads. ``terminal`` is the set of fields
    that ``Model.terminal`` reads. Leave it ``None`` when unknown: ``terminal`` is then evaluated
    on every combination of dead ends, which is slower and never wrong.

    An action or invariant of the model with no entry here is undeclared, and ``decompose`` then
    runs plain ``check``.
    """

    actions: Mapping[str, Footprint]
    invariants: Mapping[str, Collection[str]] = field(default_factory=dict[str, Collection[str]])
    terminal: Collection[str] | None = None


@dataclass(frozen=True, slots=True)
class Component:
    """One independent part of a model: its fields, and the actions and invariants that use them.

    ``states`` is the number of states explored for this part. ``truncated`` is True when the
    exploration of this part stopped at ``max_states``.
    """

    fields: tuple[str, ...]
    actions: tuple[str, ...]
    invariants: tuple[str, ...]
    states: int
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class Decomposition[S: Hashable]:
    """The verdict of ``decompose`` and the components it was computed on.

    ``fallback`` is ``None`` when each component was explored alone. Otherwise it is the reason
    plain ``check`` ran. ``components`` is then empty, or holds the single component when the
    footprints join every field.
    """

    result: Result[S]
    components: tuple[Component, ...]
    fallback: str | None = None

    @property
    def product_states(self) -> int:
        """Return the product of the component sizes.

        This is the number of reachable states of the whole model when no component is truncated
        and ``fallback`` is ``None``.
        """
        return math.prod(c.states for c in self.components)

    def __str__(self) -> str:
        if self.fallback is not None:
            head = f"plain check ({self.fallback})"
        else:
            total = sum(c.states for c in self.components)
            head = (
                f"{len(self.components)} components, {total} states explored "
                f"(the whole model has {self.product_states})"
            )
        lines = [head]
        for c in self.components:
            cut = " (truncated)" if c.truncated else ""
            lines.append(
                f"  {c.states} states{cut}: fields {', '.join(c.fields)}; "
                f"{len(c.actions)} actions; invariants {', '.join(c.invariants) or '-'}"
            )
        return "\n".join(lines)


def check_decomposed[S: Hashable](
    model: Model[S],
    footprints: Footprints | None = None,
    *,
    max_states: int = 1_000_000,
    canonicalize: Callable[[S], S] | None = None,
    perturbations: int = 1,
) -> Result[S]:
    """Return the ``Result`` of ``decompose``: the verdict of ``check`` from the components alone.

    ``ok`` is the ``ok`` of ``check(model)``. A counterexample has the length of the one ``check``
    returns and is a run of the whole model. When two violations have traces of the same length,
    this may report the other one. ``states_explored`` is the sum over the components.

    A component that stops at ``max_states`` with no violation anywhere gives ``ok=False``,
    ``kind="truncated"`` (#47).

    Raises:
        FootprintError: A step of the model does not match its declared footprint.
        ValueError: ``footprints`` names an action, invariant or field the model does not have.
    """
    return decompose(
        model,
        footprints,
        max_states=max_states,
        canonicalize=canonicalize,
        perturbations=perturbations,
    ).result


def decompose[S: Hashable](
    model: Model[S],
    footprints: Footprints | None = None,
    *,
    max_states: int = 1_000_000,
    canonicalize: Callable[[S], S] | None = None,
    perturbations: int = 1,
) -> Decomposition[S]:
    """Split ``model`` by its declared footprints, check each component, and return both.

    Two fields are in one component when an action reads or writes both, or an invariant reads
    both. An action or invariant that names no field goes to the first component.

    Plain ``check`` runs, and ``fallback`` says why, when: ``footprints`` is ``None`` or misses an
    action or an invariant; the model has ``actions_fn`` or edge invariants; ``canonicalize`` is
    given; the states are not dataclass instances of one class; the initial states are not every
    combination of their per-component parts; or the footprints join every field.

    Args:
        max_states: The cap on each component, and on the number of dead-end combinations given
            to ``terminal``.
        canonicalize: Passed to plain ``check``. Decomposition does not use it.
        perturbations: The least number of times each explored (state, action) and (state,
            invariant) pair is evaluated again with one field outside ``reads`` set to another
            value seen in the run. More are done on a small component, so that every such
            (field, value) is tried at least once per action and per invariant. 0 turns this
            off. The comparison of every step with ``writes`` stays on.

    Raises:
        FootprintError: A step of the model does not match its declared footprint.
        ValueError: ``footprints`` names an action, invariant or field the model does not have.
    """
    inits = tuple(dict.fromkeys(model.initial_states()))
    actions = tuple(model.actions)
    # ``init`` and ``actions`` may be one-shot iterables: keep what was read for the plain check.
    pinned = replace(model, init=inits, actions=actions)

    def plain(reason: str) -> Decomposition[S]:
        result = check(pinned, max_states=max_states, canonicalize=canonicalize)
        return Decomposition(result=result, components=(), fallback=reason)

    if canonicalize is not None:
        return plain("canonicalize is given")
    if model.actions_fn is not None:
        return plain("the model has actions_fn")
    if model.edge_invariants:
        return plain("the model has edge invariants")
    if footprints is None:
        return plain("no footprints are declared")
    names = _field_names(inits)
    if isinstance(names, str):
        return plain(names)
    _reject_unknown_names(model, actions, footprints, names)
    for action in actions:
        if action.name not in footprints.actions:
            return plain(f"action {action.name!r} has no footprint")
    for name in model.invariants:
        if name not in footprints.invariants:
            return plain(f"invariant {name!r} has no footprint")

    parts = _split(model, actions, footprints, names)
    if len(parts) == 1:
        result = check(pinned, max_states=max_states)
        only = Component(
            fields=parts[0].fields,
            actions=tuple(a.name for a in parts[0].actions),
            invariants=parts[0].invariants,
            states=result.states_explored,
            truncated=result.truncated,
        )
        return Decomposition(
            result=result, components=(only,), fallback="the footprints join every field"
        )
    if math.prod(len({_project(s, p.fields) for s in inits}) for p in parts) != len(inits):
        return plain(
            "the initial states are not every combination of their per-component parts"
        )

    base = inits[0]
    explored = tuple(
        _explore(model, part, footprints, names, inits, base, max_states) for part in parts
    )
    probe = _Probe(explored, perturbations)
    for local in explored:
        _verify(model, local, footprints, names, probe)
    result = _verdict(model, explored, footprints, names, inits, base, max_states, probe)
    components = tuple(
        Component(
            fields=e.part.fields,
            actions=tuple(a.name for a in e.part.actions),
            invariants=e.part.invariants,
            states=len(e.parent),
            truncated=e.truncated,
        )
        for e in explored
    )
    return Decomposition(result=result, components=components)


@dataclass(frozen=True, slots=True)
class _Part[S: Hashable]:
    """A component before it is explored."""

    fields: tuple[str, ...]
    actions: tuple[Action[S], ...]
    invariants: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Broken[S: Hashable]:
    """The first state of a component that breaks one of its invariants."""

    state: S
    invariant: str
    reason: str | None


@dataclass(frozen=True, slots=True)
class _Explored[S: Hashable]:
    """The reachable states of one component, with the other fields held at ``base``.

    ``moves`` has one row per expanded state, aligned with ``part.actions``: the successor, or
    ``None`` when the action is disabled. ``sinks`` are the expanded states with no enabled action,
    in breadth-first order.
    """

    part: _Part[S]
    parent: dict[S, tuple[S, Action[S]] | None]
    depth: dict[S, int]
    moves: dict[S, tuple[S | None, ...]]
    sinks: tuple[S, ...]
    broken: _Broken[S] | None
    truncated: bool


def _names(value: Collection[str]) -> frozenset[str]:
    """Return the field names in ``value``. A single ``str`` is one name, not its characters."""
    return frozenset((value,)) if isinstance(value, str) else frozenset(value)


def _get(state: object, name: str) -> object:
    return getattr(state, name)


def _with[S](state: S, values: Mapping[str, object]) -> S:
    """Return ``state`` with the given fields replaced."""
    return cast(S, replace(cast(Any, state), **values))


def _project(state: object, names: tuple[str, ...]) -> tuple[object, ...]:
    return tuple(_get(state, n) for n in names)


def _violation(verdict: bool | str | None) -> tuple[bool, str | None]:
    """Return (violated, reason) for an invariant's return value, with the rules of ``check``."""
    if isinstance(verdict, str):
        return True, verdict or None
    return not verdict, None


def _field_names(inits: tuple[object, ...]) -> tuple[str, ...] | str:
    """Return the field names of the state class, or the reason the states cannot be split."""
    if not inits:
        return "the model has no initial state"
    first = inits[0]
    if not is_dataclass(first) or isinstance(first, type):
        return "the states are not dataclass instances"
    if any(type(s) is not type(first) for s in inits):
        return "the initial states are not of one class"
    declared = fields(first)
    if not declared:
        return "the state has no fields"
    if any(not f.init or not f.compare for f in declared):
        return "the state has a field with init=False or compare=False"
    return tuple(f.name for f in declared)


def _reject_unknown_names[S: Hashable](
    model: Model[S],
    actions: tuple[Action[S], ...],
    footprints: Footprints,
    names: tuple[str, ...],
) -> None:
    """Raise ``ValueError`` for a declared name the model does not have. It is likely a typo."""
    known = set(names)

    def fields_of(owner: str, declared: Collection[str]) -> None:
        unknown = sorted(_names(declared) - known)
        if unknown:
            raise ValueError(
                f"decompose: {owner} declares {unknown[0]!r}, which is not a field of the state "
                f"(fields: {', '.join(names)})"
            )

    action_names = {a.name for a in actions}
    for name, fp in footprints.actions.items():
        if name not in action_names:
            raise ValueError(f"decompose: footprints name action {name!r}, not in the model")
        fields_of(f"action {name!r}", fp.reads)
        fields_of(f"action {name!r}", fp.writes)
    for name, reads in footprints.invariants.items():
        if name not in model.invariants:
            raise ValueError(f"decompose: footprints name invariant {name!r}, not in the model")
        fields_of(f"invariant {name!r}", reads)
    if footprints.terminal is not None:
        fields_of("terminal", footprints.terminal)


def _split[S: Hashable](
    model: Model[S],
    actions: tuple[Action[S], ...],
    footprints: Footprints,
    names: tuple[str, ...],
) -> tuple[_Part[S], ...]:
    """Return the connected components of the fields, in field order, with their actions."""
    root = {n: n for n in names}

    def find(n: str) -> str:
        while root[n] != n:
            root[n] = root[root[n]]
            n = root[n]
        return n

    def join(group: frozenset[str]) -> None:
        members = sorted(group, key=names.index)
        for other in members[1:]:
            root[find(other)] = find(members[0])

    action_fields = {
        a.name: _names(footprints.actions[a.name].reads) | _names(footprints.actions[a.name].writes)
        for a in actions
    }
    invariant_fields = {n: _names(footprints.invariants[n]) for n in model.invariants}
    for group in (*action_fields.values(), *invariant_fields.values()):
        join(group)

    order = list(dict.fromkeys(find(n) for n in names))

    def home(group: frozenset[str]) -> str:
        return find(next(iter(group))) if group else order[0]

    return tuple(
        _Part(
            fields=tuple(n for n in names if find(n) == r),
            actions=tuple(a for a in actions if home(action_fields[a.name]) == r),
            invariants=tuple(n for n in model.invariants if home(invariant_fields[n]) == r),
        )
        for r in order
    )


def _explore[S: Hashable](
    model: Model[S],
    part: _Part[S],
    footprints: Footprints,
    names: tuple[str, ...],
    inits: tuple[S, ...],
    base: S,
    max_states: int,
) -> _Explored[S]:
    """Explore one component breadth first, with the other fields held at ``base``.

    Every step is compared with the action's ``writes``, so the states stay inside the component.
    The sweep goes on after the first broken invariant: the dead ends are needed for the deadlock
    verdict. It stops at ``max_states`` at the point ``check`` does.
    """
    starts = tuple(
        dict.fromkeys(_with(base, {n: _get(s, n) for n in part.fields}) for s in inits)
    )
    parent: dict[S, tuple[S, Action[S]] | None] = {s: None for s in starts}
    depth = {s: 0 for s in starts}
    queue = list(starts)
    moves: dict[S, tuple[S | None, ...]] = {}
    sinks: list[S] = []
    broken: _Broken[S] | None = None
    writes = [_names(footprints.actions[a.name].writes) for a in part.actions]
    truncated = False
    head = 0
    while head < len(queue) and not truncated:
        state = queue[head]
        head += 1
        if broken is None:
            for name in part.invariants:
                violated, reason = _violation(model.invariants[name](state))
                if violated:
                    broken = _Broken(state, name, reason)
                    break
        row: list[S | None] = []
        for action, allowed in zip(part.actions, writes, strict=True):
            if not action.enabled(state):
                row.append(None)
                continue
            nxt = action.apply(state)
            _check_writes(action, allowed, state, nxt, names)
            row.append(nxt)
            if nxt not in parent:
                parent[nxt] = (state, action)
                depth[nxt] = depth[state] + 1
                queue.append(nxt)
                if len(parent) >= max_states:
                    truncated = True
                    break
        if truncated:
            break
        moves[state] = tuple(row)
        if all(nxt is None for nxt in row):
            sinks.append(state)
    return _Explored(part, parent, depth, moves, tuple(sinks), broken, truncated)


def _check_writes[S: Hashable](
    action: Action[S], writes: frozenset[str], before: S, after: S, names: tuple[str, ...]
) -> None:
    """Raise ``FootprintError`` when ``after`` differs from ``before`` outside ``writes``."""
    if type(after) is not type(before):
        raise FootprintError(
            f"action {action.name!r}: apply returned a {type(after).__name__}, "
            f"not a {type(before).__name__}"
        )
    for n in names:
        if n not in writes and _get(after, n) != _get(before, n):
            raise FootprintError(
                f"action {action.name!r} changes field {n!r}, which is not in its writes. "
                f"Add {n!r} to the writes of {action.name!r}."
            )


class _Cycle[S: Hashable]:
    """Hand out the (field, value) pairs of one action or invariant, a few per state, in a cycle."""

    def __init__(self, pairs: tuple[tuple[str, object], ...], per_state: int) -> None:
        self._pairs = pairs
        self._per_state = per_state
        self._at = 0

    def variants(self, state: S) -> Iterator[tuple[str, S]]:
        """Yield (field, ``state`` with that field set to another value)."""
        for _ in range(self._per_state):
            name, value = self._pairs[self._at % len(self._pairs)]
            self._at += 1
            if _get(state, name) != value:
                yield name, _with(state, {name: value})


class _Probe[S: Hashable]:
    """Plan the single-field changes used to compare an action or invariant with its ``reads``.

    The values of a field are the ones it took in the explored states. A field with one value
    cannot differ between two reachable states, so it is left out.
    """

    def __init__(self, explored: tuple[_Explored[S], ...], count: int) -> None:
        self._count = count
        self._pairs: tuple[tuple[str, object], ...] = tuple(
            (n, value)
            for local in explored
            for n in local.part.fields
            for value in _values(local, n)
        )

    def cycle(self, reads: frozenset[str], states: int) -> _Cycle[S]:
        """Return the changes for one owner whose ``states`` states will be tried.

        Every (field, value) pair outside ``reads`` is tried at least once over the states, and
        each state gets at least ``count`` pairs, or all of them when there are fewer.
        """
        pairs = tuple(p for p in self._pairs if p[0] not in reads)
        if not pairs or self._count <= 0 or states <= 0:
            return _Cycle(pairs, 0)
        return _Cycle(pairs, min(len(pairs), max(self._count, -(-len(pairs) // states))))


def _values[S: Hashable](local: _Explored[S], name: str) -> tuple[object, ...]:
    """Return the values field ``name`` took in ``local``, or nothing when it took only one."""
    values = tuple(dict.fromkeys(_get(s, name) for s in local.parent))
    return values if len(values) > 1 else ()


def _verify[S: Hashable](
    model: Model[S],
    local: _Explored[S],
    footprints: Footprints,
    names: tuple[str, ...],
    probe: _Probe[S],
) -> None:
    """Compare the actions and invariants of one component with their ``reads``.

    For each expanded state, each action and invariant is evaluated on a copy with one field
    outside its ``reads`` changed. ``enabled``, the values written and the invariant's verdict must
    not change, and ``apply`` must still change only ``writes``.
    """
    part = local.part
    count = len(local.moves)
    declared = [
        (_names(fp.reads), _names(fp.writes), probe.cycle(_names(fp.reads), count))
        for fp in (footprints.actions[a.name] for a in part.actions)
    ]
    invariant_reads = [
        (n, probe.cycle(_names(footprints.invariants[n]), count)) for n in part.invariants
    ]
    for state, row in local.moves.items():
        for action, (_reads, writes, cycle), nxt in zip(part.actions, declared, row, strict=True):
            for changed, other in cycle.variants(state):
                if action.enabled(other) != (nxt is not None):
                    raise FootprintError(
                        f"action {action.name!r}: enabled changes with field {changed!r}, which "
                        f"is not in its reads. Add {changed!r} to the reads of {action.name!r}."
                    )
                if nxt is None:
                    continue
                other_next = action.apply(other)
                _check_writes(action, writes, other, other_next, names)
                for n in writes:
                    if _get(other_next, n) != _get(nxt, n):
                        raise FootprintError(
                            f"action {action.name!r}: the value written to {n!r} changes with "
                            f"field {changed!r}, which is not in its reads. "
                            f"Add {changed!r} to the reads of {action.name!r}."
                        )
        for name, cycle in invariant_reads:
            violated, _ = _violation(model.invariants[name](state))
            for changed, other in cycle.variants(state):
                if _violation(model.invariants[name](other))[0] != violated:
                    raise FootprintError(
                        f"invariant {name!r}: the verdict changes with field {changed!r}, which "
                        f"is not in its reads. Add {changed!r} to the reads of {name!r}."
                    )


def _path[S: Hashable](local: _Explored[S], target: S) -> tuple[S, list[tuple[Action[S], S]]]:
    """Return the start state and the (action, state) steps of the shortest path to ``target``."""
    steps: list[tuple[Action[S], S]] = []
    cur = target
    while (entry := local.parent[cur]) is not None:
        prev, action = entry
        steps.append((action, cur))
        cur = prev
    steps.reverse()
    return cur, steps


def _replay[S: Hashable](
    inits: tuple[S, ...],
    start: S,
    legs: list[tuple[tuple[str, ...], list[tuple[Action[S], S]]]],
) -> tuple[Step[S], ...]:
    """Run the component paths one after the other on the whole model and return the trace.

    Each leg is the fields of a component and its local path. Each step must be enabled and must
    give the component the fields the local path has.
    """
    wrong = "the footprints are wrong, or an action is not a pure function of the state"
    if start not in inits:
        raise FootprintError(f"the counterexample does not start at an initial state: {wrong}")
    state = start
    trace = [Step(action="<init>", state=start)]
    for names, steps in legs:
        for action, local_state in steps:
            expected = _with(state, {n: _get(local_state, n) for n in names})
            if not action.enabled(state) or action.apply(state) != expected:
                raise FootprintError(
                    f"the counterexample does not replay on the model at action "
                    f"{action.name!r}: {wrong}"
                )
            state = expected
            trace.append(Step(action=action.name, state=state))
    return tuple(trace)


def _dead_end[S: Hashable](
    model: Model[S],
    explored: tuple[_Explored[S], ...],
    footprints: Footprints,
    names: tuple[str, ...],
    base: S,
    max_states: int,
    probe: _Probe[S],
) -> tuple[tuple[S, ...] | None, bool]:
    """Return one dead end per component whose combination is a deadlock, and a capped flag.

    A state of the whole model has no enabled action exactly when every component is at a dead
    end. The combination with the shortest trace that ``terminal`` rejects is returned, or ``None``.
    ``terminal`` is evaluated on the combinations of the components whose fields it reads. The
    flag is True when there were more than ``max_states`` of them and none of those seen is a
    deadlock.
    """
    if any(not e.sinks for e in explored):
        return None, False
    chosen = [e.sinks[0] for e in explored]
    if model.terminal is _DEFAULT_TERMINAL:
        return tuple(chosen), False
    reads = frozenset(names) if footprints.terminal is None else _names(footprints.terminal)
    touched = [i for i, e in enumerate(explored) if reads.intersection(e.part.fields)]
    best: tuple[S, ...] | None = None
    best_depth = 0
    combinations = min(max_states, math.prod(len(explored[i].sinks) for i in touched))
    cycle = probe.cycle(reads, combinations)
    for seen, combo in enumerate(itertools.product(*(explored[i].sinks for i in touched))):
        if seen >= max_states:
            return best, best is None
        for i, sink in zip(touched, combo, strict=True):
            chosen[i] = sink
        dead = _with(
            base,
            {n: _get(s, n) for e, s in zip(explored, chosen, strict=True) for n in e.part.fields},
        )
        is_terminal = bool(model.terminal(dead))
        for changed, other in cycle.variants(dead):
            if bool(model.terminal(other)) != is_terminal:
                raise FootprintError(
                    f"terminal: the verdict changes with field {changed!r}, which is not in "
                    f"the terminal reads. Add {changed!r} to Footprints.terminal."
                )
        total = sum(e.depth[s] for e, s in zip(explored, chosen, strict=True))
        if not is_terminal and (best is None or total < best_depth):
            best, best_depth = tuple(chosen), total
    return best, False


def _verdict[S: Hashable](
    model: Model[S],
    explored: tuple[_Explored[S], ...],
    footprints: Footprints,
    names: tuple[str, ...],
    inits: tuple[S, ...],
    base: S,
    max_states: int,
    probe: _Probe[S],
) -> Result[S]:
    """Return the ``Result`` of the whole model from the explored components.

    The violation with the shortest trace wins. At equal length a broken invariant comes before a
    deadlock, and an earlier component before a later one. The trace is replayed on the model and
    the violation is checked on its last state.
    """
    total = sum(len(e.parent) for e in explored)
    sinks, capped = _dead_end(model, explored, footprints, names, base, max_states, probe)

    best: tuple[int, _Explored[S]] | None = None
    for local in explored:
        if local.broken is not None:
            d = local.depth[local.broken.state]
            if best is None or d < best[0]:
                best = (d, local)
    dead_depth = (
        None if sinks is None else sum(e.depth[s] for e, s in zip(explored, sinks, strict=True))
    )

    if best is not None and (dead_depth is None or best[0] <= dead_depth):
        local = best[1]
        broken = cast(_Broken[S], local.broken)
        start, steps = _path(local, broken.state)
        trace = _replay(inits, start, [(local.part.fields, steps)])
        if not _violation(model.invariants[broken.invariant](trace[-1].state))[0]:
            raise FootprintError(
                f"invariant {broken.invariant!r} is not a pure function of the state: it gave "
                "two verdicts for one state"
            )
        return Result(
            ok=False,
            states_explored=total,
            kind="invariant",
            invariant=broken.invariant,
            reason=broken.reason,
            trace=trace,
        )
    if sinks is not None:
        paths = [_path(e, s) for e, s in zip(explored, sinks, strict=True)]
        start = _with(
            base,
            {n: _get(p[0], n) for e, p in zip(explored, paths, strict=True) for n in e.part.fields},
        )
        legs = [(e.part.fields, p[1]) for e, p in zip(explored, paths, strict=True)]
        trace = _replay(inits, start, legs)
        last = trace[-1].state
        for local in explored:
            for action in local.part.actions:
                if action.enabled(last):
                    raise FootprintError(
                        f"action {action.name!r} is enabled at the dead end the components give: "
                        "its footprint is wrong"
                    )
        if model.terminal(last):
            raise FootprintError("terminal accepts the dead end the components give")
        return Result(ok=False, states_explored=total, kind="deadlock", trace=trace)
    if capped or any(e.truncated for e in explored):
        return Result(ok=False, states_explored=total, kind="truncated", truncated=True)
    return Result(ok=True, states_explored=total)
