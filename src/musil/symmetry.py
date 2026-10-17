"""Building the ``canonicalize`` that ``check``/``explore`` take -- symmetry reduction you can derive
rather than hand-write.

``check(model, canonicalize=...)`` has always accepted a symmetry reduction, and
``symmetry_reduction_sound`` has always been able to *grade* one. What was missing is the step
between: turning "these N components are interchangeable" into the function. Hand-writing it is
where the mistakes live, and an unsound canonicalizer silently drops reachable states -- a checker
returning green for a question nobody asked.

Two constructions, and which one is correct depends on one question: **does anything else in the
state name a component?**

- ``canonical_by_sorting`` -- the components are anonymous. Their slices are sorted into a canonical
  order. O(N log N), so it is the one that scales, and the one to reach for by default. Sound only
  while no *other* field refers to a component by position or id: sorting the slices destroys that
  correspondence, and the state that said "worker 2 holds the lock" now says something else.
- ``canonical_by_permutations`` -- something does name a component (a leader, an owner, a route id in
  a message). The whole state is relabelled under each permutation of the identities and the smallest
  result wins, so every reference moves with the component it names. Correct where sorting is not, and
  factorial: usable for a handful of identities, not for 24.

Both pick one member of each equivalence class, so both need an ordering -- and it has to order the
state's VALUE, not the object holding it. ``stable_key`` is that ordering and the default for both;
``repr`` and a bare ``<`` are not, once a ``frozenset`` is anywhere in the state. See ``stable_key``
for why, and for what it costs when it goes unnoticed.

Both still have to pass ``symmetry_reduction_sound`` on a small instance before being trusted on a
large one -- that gate is the point, and neither construction removes the obligation. The sorting
case is exactly where it earns its keep: a model that grows a ``leader`` field next year makes a
previously-sound sort unsound, and nothing about the sort itself changes to say so."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import fields, is_dataclass
from itertools import permutations
from math import factorial
from typing import Any, cast

# A stable total order for picking an orbit's representative. Any fixed one is canonical, as long as
# it orders the state's VALUE: model states are arbitrary hashable values and need not be comparable
# with <, so the default is `stable_key` rather than `<` or `repr`.
type Order[S] = Callable[[S], Any]


def stable_key(value: object) -> Any:
    """A sort key that is a function of a state's VALUE -- what picking a representative needs, and
    what ``repr`` and ``<`` are not once a ``frozenset`` is in the state.

    Both constructions here choose one member of an equivalence class: ``canonical_by_permutations``
    takes the smallest state in the orbit, ``canonical_by_sorting`` puts the slices in order. Either is
    canonical only if the ordering depends on nothing but the value. Two ways that fails, and both
    occur in this repo's own models:

    - ``repr`` of a ``frozenset`` renders in the set's internal iteration order, which follows the
      object's construction history rather than its contents. Two EQUAL frozensets built by different
      routes -- ``s.votes | {b}`` versus ``frozenset(...)`` -- print their elements in different
      orders, so ``repr`` gives one value two names and ``min`` picks a different representative
      depending on which member of the orbit it started from.
    - ``<`` on ``frozenset`` is SUBSET, a PARTIAL order. ``sorted`` is stable, so incomparable slices
      keep their input order and the "sorted" tuple still depends on the permutation it came from.

    Either way ``canonicalize`` stops being idempotent, one class gets several representatives, and the
    reduced sweep DROPS reachable states -- missed bugs, the failure this module exists to prevent.
    Measured on the ballots-in-a-frozenset model of ``examples/leader_election.py`` with ``order=repr``:
    at N=3, MAX_TERM=3 the reduced run visited 1822 of the 1870 classes, and the soundness gate passed
    at MAX_TERM=2 first, which is the shape of the mistake -- validated small, wrong large.

    Sets and mappings are ordered by their sorted contents, sequences and dataclass fields elementwise,
    and anything else falls back to ``repr`` -- so a custom container holding a set inside is still the
    caller's problem, and remains a reason to pass an explicit ``order``/``key``."""
    if isinstance(value, str):
        return (1, value)
    if isinstance(value, bytes):
        return (2, value)
    if isinstance(value, (int, float)):  # bool included: it compares as the int it is
        return (3, value)
    if isinstance(value, (frozenset, set)):
        return (4, sorted(stable_key(v) for v in cast("Iterable[object]", value)))
    if isinstance(value, Mapping):
        pairs = cast("Mapping[object, object]", value)
        return (5, sorted((stable_key(k), stable_key(v)) for k, v in pairs.items()))
    if isinstance(value, (tuple, list)):
        return (6, [stable_key(v) for v in cast("Iterable[object]", value)])
    if is_dataclass(value) and not isinstance(value, type):
        return (
            7,
            type(value).__qualname__,
            [stable_key(getattr(value, f.name)) for f in fields(value)],
        )
    return (8, type(value).__qualname__, repr(value))


def canonical_by_sorting[S: Hashable, T](
    *,
    get: Callable[[S], Sequence[T]],
    put: Callable[[S, tuple[T, ...]], S],
    key: Callable[[T], Any] = stable_key,
) -> Callable[[S], S]:
    """Canonicalize by sorting the interchangeable components' slices into a fixed order.

    ``get(state)`` reads the per-component slices (one entry per component, in component order) and
    ``put(state, slices)`` writes a reordered tuple back -- the same accessor pair the channel kit
    uses. ``key`` orders the slices; the default ``stable_key`` orders any hashable slice by its value,
    including a frozen dataclass or a frozenset per component, both of which sorting directly gets
    wrong (see ``stable_key``: ``<`` on sets is subset, a partial order, and a stable sort then leaves
    incomparable slices in the order they arrived, so the result is not canonical).

    Collapses the N! orderings of N anonymous components into one representative, so a space that was
    ``V ** N`` becomes the multisets of size N over V. For 5 components over 3 values: 243 states
    down to 21.

    SOUND ONLY IF nothing outside these slices names a component. A ``leader: int`` field indexing
    into them, an id inside a message, a per-component key elsewhere in the state -- any of those and
    sorting breaks the reference while leaving the state well-formed, which is the quiet kind of
    wrong. Use ``canonical_by_permutations`` there, and either way run ``symmetry_reduction_sound``
    on a small instance first."""

    def canonicalize(state: S) -> S:
        return put(state, tuple(sorted(get(state), key=key)))

    return canonicalize


def canonical_by_permutations[S: Hashable, I](
    identities: Sequence[I],
    relabel: Callable[[S, Mapping[I, I]], S],
    *,
    order: Order[S] = stable_key,
    max_permutations: int = 5_040,
) -> Callable[[S], S]:
    """Canonicalize by taking the smallest state in its orbit under every permutation of
    ``identities`` -- the general construction, for when the identities are referenced.

    ``relabel(state, mapping)`` applies one permutation to the WHOLE state: every place an identity
    appears must be rewritten, not just the per-component slices. Missing one is precisely the bug
    this construction exists to avoid, and it shows up as ``symmetry_reduction_sound`` returning
    False rather than as a wrong answer.

    ``order`` is the total order the minimum is taken under. It yields a canonical representative only
    if it is a function of the state's VALUE, which is why the default is ``stable_key`` and not
    ``repr``: ``repr`` of a state holding a ``frozenset`` renders that set in its object's iteration
    order, so two EQUAL states can print differently, ``min`` picks a different member depending on
    where in the orbit it started, and the reduced sweep drops reachable states. Pass your own only if
    it orders values, not objects.

    The orbit has ``len(identities)!`` elements and all of them are built for every state, so this is
    for a handful of identities. ``max_permutations`` (5040 = 7!) makes that a loud error instead of a
    hang; raising it is a decision, not a default. For many anonymous components, ``canonical_by_sorting``
    is the construction that scales."""
    n = len(identities)
    if factorial(n) > max_permutations:
        raise ValueError(
            f"{n} identities means {factorial(n)} permutations per state, over the "
            f"max_permutations={max_permutations} cap. Sorting the per-component slices with "
            "canonical_by_sorting is the construction that scales; raise the cap only if the "
            "identities really are referenced elsewhere and N is small."
        )
    perms = tuple(dict(zip(identities, p, strict=True)) for p in permutations(identities))

    def canonicalize(state: S) -> S:
        return min((relabel(state, p) for p in perms), key=order)

    return canonicalize
