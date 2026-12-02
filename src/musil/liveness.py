"""Liveness: does the system *eventually* reach a goal, or can it loop forever short of it?

``check_liveness(model, goal=P)`` proves the temporal property "eventually P" (<>P): on every run
from an initial state, P holds at some point. It fails in exactly two ways, and we report whichever
we find with a lasso counterexample (a stem into a recurring set, plus the loop):

  - **P unreachable** — a reachable state from which P can never be reached (a dead end or a trap
    SCC with no exit to P). No scheduling fixes this.
  - **fair cycle** — a reachable cycle of ¬P states that the system can follow forever. Whether
    this counts depends on FAIRNESS: under *weak fairness* of an action set, an action that is
    *continuously enabled* along the cycle must eventually be taken — so a cycle that starves a
    continuously-enabled fair action is not a real counterexample (the fair scheduler would break
    it). Pass ``fair=[...]`` to rule those out; with ``fair=()`` you get strict (no-fairness)
    liveness.

Method: explore the reachable graph, restrict to ¬P states reachable through ¬P from a ¬P initial
state, then (1) flag any from which P is unreachable, (2) Tarjan-SCC the rest and report the first
non-trivial SCC that hosts a fair cycle. *Strong* fairness (``fair_strong=[...]``: an action enabled
*infinitely often* must be taken) is checked with sub-SCC refinement — a strongly-fair action enabled
somewhere in an SCC but never taken need not fire on a cycle that avoids the states enabling it, so
those states are removed and the remainder re-decomposed to a fixpoint (Emerson-Lei). Without that,
a fair cycle confined to a sub-SCC is missed and the property is wrongly reported to hold.
Dependency-free; for finite (bounded) models."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from musil.core import Action, Graph, Model, Step, actions_source, explore, format_trace, reaches
from musil.symmetry import Canonicalizer

__all__ = [
    "LivenessResult",
    "check_liveness",
    "check_liveness_of",
]


@dataclass(frozen=True, slots=True)
class LivenessResult[S: Hashable]:
    """Outcome of an "eventually P" check. ``ok`` True means every run reaches P. Otherwise ``kind``
    is ``"p-unreachable"`` or ``"fair-cycle"``; ``stem`` is the shortest path from an initial state
    to the offending state, and ``cycle`` is the recurring loop (empty for a P-unreachable sink).

    An exploration that stops at ``max_states`` with no violation found is not ok (#47): ``ok`` is
    False, ``kind`` is ``"truncated"``, ``truncated`` is True, and ``stem`` and ``cycle`` are empty.

    For ``"fair-cycle"``, ``cycle`` is built to be fair on its own, so it is not always the shortest
    loop through the offending state (#43). It takes each strongly-fair action enabled at a state it
    visits, and for each weakly-fair action it takes the action or visits a state that disables it.
    When no fair action forces a detour, ``cycle`` is the shortest loop through the offending state.
    """

    ok: bool
    states_explored: int
    goal: str = "goal"
    kind: str | None = None
    stem: tuple[Step[S], ...] = ()
    cycle: tuple[Step[S], ...] = ()
    truncated: bool = False

    @property
    def action_names(self) -> tuple[str, ...]:
        """The action names along the counterexample: the ``stem`` into the offending state, then the
        ``cycle`` it loops on. The synthetic ``<init>`` step is left out. Empty on success."""
        return tuple(step.action for step in (*self.stem, *self.cycle) if step.action != "<init>")

    @property
    def witness(self) -> S | None:
        """The offending state — the last state of the ``stem`` (the P-unreachable trap, or the entry of the
        fair cycle) — or None on success / an empty stem."""
        return self.stem[-1].state if self.stem else None

    def __bool__(self) -> bool:
        return self.ok

    def __str__(self) -> str:
        # ``ok and truncated`` is the shape before #47 (a hand-built or unpickled result): same answer.
        if self.kind == "truncated" or (self.ok and self.truncated):
            return (
                f"INCONCLUSIVE: stopped at max_states ({self.states_explored} states explored, "
                f"no run among them that misses '{self.goal}')"
            )
        if self.ok:
            return f"OK — eventually '{self.goal}' on every run ({self.states_explored} states)"
        if self.kind == "p-unreachable":
            return (
                f"LIVENESS VIOLATED: '{self.goal}' is unreachable from a reachable state\n"
                f"{format_trace(self.stem)}\n({self.states_explored} states explored)"
            )
        loop = "\n".join(f"  ↺ {s.action}: {s.state}" for s in self.cycle)
        return (
            f"LIVENESS VIOLATED: a fair cycle never reaches '{self.goal}'\n"
            f"{format_trace(self.stem)}\n  --- loops forever ---\n{loop}\n"
            f"({self.states_explored} states explored)"
        )


def _verdict_without_violation(states_explored: int, goal_name: str, truncated: bool) -> LivenessResult[Any]:
    """Return the result of a liveness check that found no violation.

    ok when the exploration was complete. Cut at ``max_states``, it is ``ok=False`` with
    ``kind="truncated"`` (#47): the states not reached may hold a violation."""
    if truncated:
        return LivenessResult(
            ok=False, states_explored=states_explored, goal=goal_name, kind="truncated", truncated=True
        )
    return LivenessResult(ok=True, states_explored=states_explored, goal=goal_name)


def _cut_states[S: Hashable](g: Graph[S]) -> frozenset[S]:
    """The states of ``g`` whose edges are not known in full (#48).

    ``g.frontier`` for a graph from ``explore``. A truncated graph with no ``frontier`` (built by hand,
    or pickled before #48) does not say where the cut is, so every state counts as cut. Empty on a
    complete graph."""
    if g.truncated and not g.frontier:
        return frozenset(g.states)
    return g.frontier


def check_liveness[S: Hashable](
    model: Model[S],
    *,
    goal: Callable[[S], bool],
    fair: Iterable[str] | None = None,
    fair_strong: Iterable[str] | None = None,
    everywhere: bool = False,
    leadsto_from: Callable[[S], bool] | None = None,
    goal_name: str = "goal",
    max_states: int = 1_000_000,
    canonicalize: Callable[[S], S] | None = None,
) -> LivenessResult[S]:
    """Prove a liveness property and return a lasso counterexample if it fails.

    Default (``everywhere=False``) checks ``<>P`` — *eventually* P on every run from an initial
    state. ``everywhere=True`` checks ``[]<>P`` — on every run, *always eventually* P: past any
    point of any run, P must actually be reached again. This is NOT reachability: a reachable
    cycle that forever declines to move toward P is a violation even when P stays reachable from
    every state on it — declare the exit in ``fair=[...]`` if a fair scheduler would eventually
    take it. For the weaker "P merely remains reachable from every state" (AG EF, no state is ever
    *trapped*), use ``reaches``: ``reaches(g, goal) == set(g.states)`` with ``g = explore(model)``.
    Use ``everywhere=True`` for convergence/recurrence properties whose model may start already
    satisfying P.

    ``leadsto_from=Q`` checks the **response** property ``[](Q -> <>P)`` — *whenever Q holds, P
    eventually follows*. This is the untimed "no resource gets stuck" property: e.g. every service
    that enters ``placed`` eventually reaches ``running`` or ``failed``. It is weaker than
    ``everywhere=True`` — only states triggered by Q must reach P, so a ¬P cycle that no Q-state can
    reach is not a violation. (Implemented by seeding the same analysis from every reachable Q∧¬P
    state; ``everywhere`` is ignored when ``leadsto_from`` is given.)

    A run does not stop while an action is enabled, even when no action is fair: fairness only removes
    cycles. To model something that may stop forever (a hung handler), add an action that leads to a
    state with no way out.

    Fairness prunes cycles a fair scheduler would break. ``fair`` = weak fairness (an action
    *continuously* enabled along a cycle must eventually be taken). ``fair_strong`` = strong fairness
    (an action enabled *infinitely often* — i.e. in any state of the cycle — must be taken); strong
    is the stronger assumption and rules out more cycles, so it can force a "flickering" action that
    weak fairness cannot.

    Each of ``fair`` / ``fair_strong`` is a tuple of action NAMES, OR left as ``None`` (the default) to
    DERIVE the set from the actions' own ``fair="weak"`` / ``fair="strong"`` tags — so the fair-ours /
    unfair-faults split lives on the actions, not in a parallel list kept in sync by hand. An explicit tuple
    is validated: a name matching no action raises ``ValueError`` (a silent no-match fails in the unsound
    direction). Tags and validation apply to a static ``actions`` list; with ``actions_fn`` pass names
    explicitly (they are then used unchecked).

    ``canonicalize`` turns on symmetry reduction, as in ``check`` (#44). With fair actions it must be a
    ``musil.symmetry.Canonicalizer``: ``canonical_by_sorting``, ``canonical_by_fields`` and
    ``canonical_by_permutations`` return one. The verdict equals the verdict without ``canonicalize``
    when three things hold (the argument is in ``docs/liveness-symmetry.md``):

    1. ``canonicalize`` is a real symmetry of the model: it returns the same state for every state of
       a symmetry class, and the symmetry maps initial states to initial states and actions to
       actions (a swap of nodes 0 and 1 turns ``Repair0`` into ``Repair1``).
    2. ``goal`` and ``leadsto_from`` give the same answer for a state and for its canonical form.
    3. ``fair`` and ``fair_strong`` hold every action of a symmetric family or none of it: all of
       ``Repair0`` .. ``Repair3``, never ``Repair0`` alone. Fairness stays per action.

    Condition 3 is checked in full when condition 1 holds. Conditions 1 and 2 are the caller's
    obligation, as in ``check``. They are checked on the states the run sees, which catches a goal that
    names a node, but it is not a proof. Compare with a run without ``canonicalize`` on a small instance
    first.

    A counterexample is a run of the model itself, not a run up to symmetry: ``stem`` and ``cycle`` are
    built by applying the model's actions without ``canonicalize``.

    Cost: reachability and the search for loops use the reduced graph. Each loop (SCC) of non-goal
    states of the reduced graph is then explored once more without the reduction, because fairness per
    action cannot be read from the reduced graph. ``states_explored`` counts the reduced graph plus the
    non-canonical states of those loops. A loop that grows past ``max_states`` is skipped and the result
    is ``truncated``.

    An exploration that stops at ``max_states`` with no violation found returns ``ok=False`` with
    ``kind="truncated"`` (#47).

    A violation reported on an exploration that stopped at ``max_states`` is a violation of the whole
    model (#48). The states at the cut (``Graph.frontier``) have missing edges, so:

    - ``"p-unreachable"`` is reported for a state only when it reaches no goal state and no state at
      the cut. Every state it reaches is then fully explored, so the set is the same without the cap.
    - ``"fair-cycle"`` is reported only for a loop of fully explored states. Fairness reads which
      actions each state of the loop enables, and for those states the edges are complete.

    Anything else found on a capped exploration is ``kind="truncated"``. With ``canonicalize`` the same
    two rules apply to the reduced graph.

    Raises:
        ValueError: a fair name matches no action. With ``canonicalize``, also when: there are fair
            actions and ``canonicalize`` is not a ``Canonicalizer``; ``goal`` or ``leadsto_from`` differs
            between a state and its canonical form; a symmetry maps a fair action to an action that is
            not fair in the same way; two actions that do the same differ in fairness, so the image of
            a fair action cannot be told; or a state and a symmetric variant do not have the same moves.
    """
    weak, strong = _resolve_fairness(model, fair, fair_strong)
    if canonicalize is not None:
        return _check_liveness_reduced(
            model,
            canonicalize,
            goal=goal,
            weak=weak,
            strong=strong,
            everywhere=everywhere,
            leadsto_from=leadsto_from,
            goal_name=goal_name,
            max_states=max_states,
        )
    return check_liveness_of(
        explore(model, max_states=max_states),
        goal=goal,
        fair=weak,
        fair_strong=strong,
        everywhere=everywhere,
        leadsto_from=leadsto_from,
        goal_name=goal_name,
    )


def _resolve_fairness[S: Hashable](
    model: Model[S], fair: Iterable[str] | None, fair_strong: Iterable[str] | None
) -> tuple[frozenset[str], frozenset[str]]:
    """Resolve the weak / strong fair action-name sets for ``check_liveness``. ``None`` DERIVES a set from
    the actions' ``fair`` tags; an explicit iterable is used as given but VALIDATED — a name matching no
    action raises, since a fairness name that silently matches nothing fails in the UNSOUND direction (an
    action that should be fair is treated as unfair, or a filter accidentally grants fairness). Tags and
    validation apply to a STATIC action list only; with ``actions_fn`` the names cannot be enumerated
    statically, so an explicit set is used unchecked and ``None`` yields the empty set."""
    if model.actions_fn is not None:
        return frozenset(fair or ()), frozenset(fair_strong or ())
    actions = list(model.actions)
    names = {a.name for a in actions}
    weak = frozenset(fair) if fair is not None else frozenset(a.name for a in actions if a.fair == "weak")
    strong = (
        frozenset(fair_strong) if fair_strong is not None else frozenset(a.name for a in actions if a.fair == "strong")
    )
    if fair is not None and (unknown := weak - names):
        raise ValueError(f"check_liveness: fair names {sorted(unknown)} match no action (known: {sorted(names)})")
    if fair_strong is not None and (unknown := strong - names):
        raise ValueError(
            f"check_liveness: fair_strong names {sorted(unknown)} match no action (known: {sorted(names)})"
        )
    return weak, strong


def check_liveness_of[S: Hashable](
    graph: Graph[S],
    *,
    goal: Callable[[S], bool],
    fair: Iterable[str] = (),
    fair_strong: Iterable[str] = (),
    everywhere: bool = False,
    leadsto_from: Callable[[S], bool] | None = None,
    goal_name: str = "goal",
) -> LivenessResult[S]:
    """Run the liveness analysis over an ALREADY-explored ``graph`` instead of re-exploring — the graph-first
    counterpart to ``check_liveness`` (as ``coverage_of`` is to ``coverage``), so several analyses can share
    one ``explore``. Same properties, verdict, and lasso counterexample; see ``check_liveness`` for the full
    semantics of ``goal`` / ``everywhere`` / ``leadsto_from`` and the fairness assumptions. ``check_liveness``
    is exactly ``check_liveness_of(explore(model, max_states=max_states), ...)``.

    On a truncated ``graph`` a violation is reported only when it does not depend on the states in
    ``graph.frontier`` (#48, the two rules are in ``check_liveness``). A truncated graph with an empty
    ``frontier`` does not say where the cut is: the result is then always ``kind="truncated"``.

    Raises:
        ValueError: when ``graph`` was built with ``canonicalize`` and a fair action is given. Fairness
            per action cannot be read from a reduced graph (#44): use
            ``check_liveness(model, canonicalize=...)``. Without fair actions a reduced graph is
            accepted. The verdict is then right for a symmetric ``goal``, and the counterexample is a
            run up to symmetry.
    """
    g = graph
    strongset = frozenset(fair_strong)
    # Strong fairness implies weak fairness, so an action in both lists counts as strong (#46).
    fairset = frozenset(fair) - strongset
    if g.canonicalized and (fairset or strongset):
        raise ValueError(
            "check_liveness_of: the graph was explored with canonicalize, and fairness per action cannot "
            "be read from a reduced graph. Call check_liveness(model, canonicalize=...) instead."
        )

    region = _bad_region(g, goal, everywhere, leadsto_from)
    if region is None:
        return _verdict_without_violation(len(g.states), goal_name, g.truncated)
    parent, order, reachable_bad = region

    bad_succ: dict[S, list[tuple[str, S]]] = {
        s: [(a, t) for (a, t) in g.edges[s] if t in reachable_bad] for s in reachable_bad
    }
    # A state at the cut may lead to P through edges that were not explored, so it counts as P here (#48).
    cut = _cut_states(g)
    can_reach_goal = reaches(g, lambda s: s in cut or goal(s))

    # (1) a reachable ¬P state from which P can never be reached — unconditional violation.
    for s in order:  # BFS order → shortest stem
        if s not in can_reach_goal:
            return LivenessResult(
                ok=False, states_explored=len(g.states), goal=goal_name,
                kind="p-unreachable", stem=_stem(parent, s),
            )

    # (2) a fair recurring cycle of ¬P states (strong fairness refines into sub-SCCs, see _find_fair_scc).
    # Only among fully expanded states: fairness reads the edges of each state of the loop (#48).
    fair_scc = _find_fair_scc(reachable_bad - cut, bad_succ, g.edges, fairset, strongset)
    if fair_scc is not None:
        entry = next(s for s in order if s in fair_scc)  # shortest-stem entry
        return LivenessResult(
            ok=False, states_explored=len(g.states), goal=goal_name, kind="fair-cycle",
            stem=_stem(parent, entry),
            cycle=_fair_cycle(fair_scc, entry, bad_succ, g.edges, fairset, strongset),
        )

    return _verdict_without_violation(len(g.states), goal_name, g.truncated)


@dataclass(frozen=True, slots=True)
class _Reduction[S: Hashable]:
    """The model's moves with and without ``canonicalize``, plus the checks that refuse a ``goal`` or a
    fair set that the symmetry does not preserve (#44)."""

    source: Callable[[S], Iterable[Action[S]]]
    canonicalize: Callable[[S], S]
    goal: Callable[[S], bool]
    leadsto_from: Callable[[S], bool] | None
    weak: frozenset[str]
    strong: frozenset[str]
    def canon(self, state: S) -> S:
        """The canonical form of ``state``, after checking that both look the same to the property."""
        rep = self.canonicalize(state)
        if rep is state or rep == state:
            return rep
        is_goal = self.goal(rep)
        if self.goal(state) != is_goal:
            raise ValueError(
                f"check_liveness: goal is not symmetric. It is {not is_goal} for {state!r} and {is_goal} "
                f"for its canonical form {rep!r}. Use a goal that does not name a node, or drop canonicalize."
            )
        if self.leadsto_from is not None and self.leadsto_from(state) != self.leadsto_from(rep):
            raise ValueError(
                f"check_liveness: leadsto_from is not symmetric. It differs between {state!r} and its "
                f"canonical form {rep!r}. Use a predicate that does not name a node, or drop canonicalize."
            )
        return rep

    def check_variants(self, swaps: Callable[[S], Iterable[S]], graph: Graph[S]) -> None:
        """Refuse when a symmetric variant of a state of ``graph`` has another canonical form, goal or
        ``leadsto_from`` than the state."""
        for state in graph.states:
            for variant in swaps(state):
                if self.canon(variant) != state:
                    raise ValueError(
                        f"check_liveness: canonicalize does not return one state per symmetry class. {state!r} "
                        f"and its variant {variant!r} have different canonical forms."
                    )

    def check_fair_sets(self, swaps: Callable[[S], Iterable[S]], graph: Graph[S]) -> None:
        """Refuse when a symmetry maps a fair action to an action that is not fair in the same way.

        Follows each action name through the symmetries of ``swaps``, starting from the actions that
        ``graph`` enables. So every action of a symmetric family is reached from one member, also the
        members that no state of ``graph`` enables.
        """
        witness: dict[str, S] = {}
        for state in graph.states:
            for name, _nxt in graph.edges[state]:
                witness.setdefault(name, state)
        todo = list(witness.items())
        while todo:
            name, state = todo.pop()
            fairness = self._fairness(name)
            for k, state2 in enumerate(swaps(state)):
                images = self._images(name, state, k, swaps, graph)
                if not images:
                    raise ValueError(
                        f"check_liveness: canonicalize is not a symmetry of the model. No action does from "
                        f"{state2!r} what {name} does from its variant {state!r}. Check canonicalize with "
                        "symmetry_reduction_sound."
                    )
                odd = sorted(n for n in images if self._fairness(n) != fairness)
                if len(odd) == len(images):
                    raise ValueError(
                        f"check_liveness: the fair actions are not symmetric. {name} and {odd[0]} are the same "
                        "action on different nodes, and only one of them is fair, or they are fair in "
                        "different ways. List every action of a symmetric family in fair / fair_strong (all "
                        "of Repair0..RepairN, not one), or drop canonicalize."
                    )
                if odd:
                    same = sorted(set(images) - set(odd))
                    raise ValueError(
                        f"check_liveness: cannot tell which action is {name} on another node. {same} and {odd} "
                        "do the same in every state checked, and they differ in fairness. Give them the same "
                        "fairness, or drop canonicalize."
                    )
                for image in images:
                    if image not in witness:
                        witness[image] = state2
                        todo.append((image, state2))

    def _fairness(self, name: str) -> tuple[bool, bool]:
        return name in self.weak, name in self.strong

    def _images(
        self, name: str, state: S, k: int, swaps: Callable[[S], Iterable[S]], graph: Graph[S]
    ) -> list[str]:
        """The actions that can be ``name`` under symmetry number ``k`` of ``swaps``.

        The image does, from the variant of a state, what ``name`` does from the state, and is enabled in
        the variant exactly when ``name`` is enabled in the state. ``state`` enables ``name`` and is tried
        first. The states of ``graph`` are tried only while the candidates differ in fairness.
        """
        fairness = self._fairness(name)
        images: list[str] | None = None
        for at in (state, *graph.states):
            if images is not None and all(self._fairness(n) == fairness for n in images):
                break
            action = next((a for a in self.source(at) if a.name == name and a.enabled(at)), None)
            at2 = tuple(swaps(at))[k]
            nxt2 = None if action is None else tuple(swaps(action.apply(at)))[k]
            fits = {a.name for a in self.source(at2) if a.enabled(at2) and (nxt2 is None or a.apply(at2) == nxt2)}
            if images is None:
                images = sorted(fits)
            elif action is None:
                images = [n for n in images if n not in fits]
            else:
                images = [n for n in images if n in fits]
        return images or []

    def moves(self, state: S) -> tuple[tuple[str, S], ...]:
        """The enabled ``(action_name, next_state)`` pairs of ``state``, not canonicalized."""
        return tuple((a.name, a.apply(state)) for a in self.source(state) if a.enabled(state))

    def unfold(
        self, start: S, component: set[S], graph: Graph[S], max_states: int
    ) -> tuple[dict[S, list[tuple[str, S]]], dict[S, tuple[tuple[str, S], ...]]] | None:
        """The states of the model, not reduced, that ``start`` reaches without leaving ``component``.

        ``component`` is one loop (SCC) of the reduced graph. Returns ``(succ, edges)``: ``edges[s]`` is
        every move of ``s`` and ``succ[s]`` the moves that stay inside. Returns None past ``max_states``.
        """
        succ: dict[S, list[tuple[str, S]]] = {}
        edges: dict[S, tuple[tuple[str, S], ...]] = {}
        seen = {start}
        frontier = [start]
        while frontier:
            state = frontier.pop()
            out = self.moves(state)
            classes: Counter[tuple[bool, bool, S]] = Counter()
            inside: list[tuple[str, S]] = []
            for name, nxt in out:
                rep = self.canon(nxt)
                classes[(name in self.weak, name in self.strong, rep)] += 1
                if rep in component:
                    inside.append((name, nxt))
                    if nxt not in seen:
                        seen.add(nxt)
                        frontier.append(nxt)
            if len(seen) > max_states:
                return None
            edges[state] = out
            succ[state] = inside
            self._same_moves(state, classes, graph)
        return succ, edges

    def _same_moves(self, state: S, classes: Counter[tuple[bool, bool, S]], graph: Graph[S]) -> None:
        """Refuse when ``state`` and its canonical form do not have the same moves up to symmetry."""
        rep = self.canonicalize(state)
        if graph.truncated or rep == state:
            return
        expected = Counter((name in self.weak, name in self.strong, nxt) for name, nxt in graph.edges[rep])
        if classes != expected:
            raise ValueError(
                f"check_liveness: canonicalize is not a symmetry of the model. {state!r} and its canonical "
                f"form {rep!r} do not have the same moves: the same number of weakly-fair, strongly-fair and "
                "other actions into each symmetry class. Check canonicalize with symmetry_reduction_sound."
            )

    def lift(self, starts: Iterable[S], path: Sequence[Step[S]]) -> tuple[Step[S], ...]:
        """A run of the model, not reduced, that follows ``path``, a path of the reduced graph.

        Starts at the state of ``starts`` whose canonical form is the first state of ``path``. Each step
        keeps the action name of ``path`` when that action leads to the right symmetry class, and takes
        another action that does otherwise (the same action under the symmetry).
        """
        first = path[0].state
        cur = next((s for s in starts if self.canonicalize(s) == first), None)
        if cur is None:
            raise ValueError(f"check_liveness: no initial state has the canonical form {first!r}.")
        run = [Step(action="<init>", state=cur)]
        for step in path[1:]:
            options = [(name, nxt) for name, nxt in self.moves(cur) if self.canon(nxt) == step.state]
            if not options:
                raise ValueError(
                    f"check_liveness: canonicalize is not a symmetry of the model. {cur!r} has no move into "
                    f"the symmetry class of {step.state!r}, and its canonical form has one ({step.action}). "
                    "Check canonicalize with symmetry_reduction_sound."
                )
            name, cur = next((o for o in options if o[0] == step.action), options[0])
            run.append(Step(action=name, state=cur))
        return tuple(run)


def _check_liveness_reduced[S: Hashable](
    model: Model[S],
    canonicalize: Callable[[S], S],
    *,
    goal: Callable[[S], bool],
    weak: frozenset[str],
    strong: frozenset[str],
    everywhere: bool,
    leadsto_from: Callable[[S], bool] | None,
    goal_name: str,
    max_states: int,
) -> LivenessResult[S]:
    """``check_liveness`` with symmetry reduction (#44); the argument is in ``docs/liveness-symmetry.md``.

    Reachability, the trap search and the SCC decomposition run on the reduced graph. Fairness per
    action is decided on one SCC of the model itself per SCC of the reduced graph, found by ``unfold``.
    The other SCCs over the same symmetry classes are its images under the symmetry, so they give the
    same answer when the fair sets are symmetric. A counterexample is rebuilt by ``lift`` and a second
    ``unfold`` from the end of the stem, so every step in it is a move of the model.
    """
    plain: Callable[[S], S] = canonicalize
    swaps = cast("Canonicalizer[S]", canonicalize).swaps if isinstance(canonicalize, Canonicalizer) else None
    if (weak or strong) and swaps is None:
        raise ValueError(
            "check_liveness: with fair actions, canonicalize must be a musil.symmetry.Canonicalizer, so that "
            "the fair sets can be checked against the symmetry. canonical_by_sorting, canonical_by_fields "
            "and canonical_by_permutations return one. Wrap your own function with "
            "Canonicalizer(canonical=..., swaps=...)."
        )
    red = _Reduction(actions_source(model), plain, goal, leadsto_from, weak, strong)
    g = explore(model, max_states=max_states, canonicalize=red.canon)
    if swaps is not None:
        red.check_variants(swaps, g)
        red.check_fair_sets(swaps, g)
    explored = len(g.states)
    region = _bad_region(g, goal, everywhere, leadsto_from)
    if region is None:
        return _verdict_without_violation(explored, goal_name, g.truncated)
    parent, order, reachable_bad = region
    inits = model.initial_states()

    def real_stem(state: S) -> tuple[Step[S], ...]:
        stem = _stem(parent, state)
        if leadsto_from is None:
            return red.lift(inits, stem)
        # The stem of a response property starts at a trigger. Lift it from an initial state, so the
        # trigger is a state the model reaches, then cut the part before the trigger as without reduction.
        to_trigger = _stem(_bfs(g.initial, lambda s: g.edges[s])[0], stem[0].state)
        run = red.lift(inits, (*to_trigger, *stem[1:]))[len(to_trigger) - 1 :]
        return (Step(action="<init>", state=run[0].state), *run[1:])

    bad_succ: dict[S, list[tuple[str, S]]] = {
        s: [(a, t) for (a, t) in g.edges[s] if t in reachable_bad] for s in reachable_bad
    }
    # The two rules of #48, on the reduced graph: a state at the cut counts as a goal state for the trap
    # search, and loops are searched among fully expanded states only.
    cut = _cut_states(g)
    can_reach_goal = reaches(g, lambda s: s in cut or goal(s))
    for s in order:
        if s not in can_reach_goal:
            return LivenessResult(
                ok=False, states_explored=explored, goal=goal_name, kind="p-unreachable", stem=real_stem(s)
            )

    rank = {s: i for i, s in enumerate(order)}
    truncated = g.truncated
    for component in tarjan(reachable_bad - cut, bad_succ):
        if not has_internal_edge(component, bad_succ):
            continue
        rep = min(component, key=rank.__getitem__)  # shortest stem into the component
        if weak or strong:
            unfolded = red.unfold(rep, component, g, max_states)
            if unfolded is None:
                truncated = True
                continue
            succ, edges = unfolded
            explored += sum(1 for s in succ if s not in g.edges)
            if _find_fair_scc(set(succ), succ, edges, weak, strong) is None:
                continue
        stem = real_stem(rep)
        start = stem[-1].state
        unfolded = red.unfold(start, component, g, max_states)
        if unfolded is None:
            truncated = True
            continue
        succ, edges = unfolded
        fair_scc = _find_fair_scc(set(succ), succ, edges, weak, strong)
        if fair_scc is None:
            raise ValueError(
                "check_liveness: canonicalize is not a symmetry of the model. A loop is fair from "
                f"{rep!r} and not from the symmetric state {start!r}. Check canonicalize with "
                "symmetry_reduction_sound."
            )
        to_entry = _path_to(set(succ), start, succ, fair_scc.__contains__)
        entry = to_entry[-1].state if to_entry else start
        return LivenessResult(
            ok=False, states_explored=explored, goal=goal_name, kind="fair-cycle",
            stem=(*stem, *to_entry),
            cycle=_fair_cycle(fair_scc, entry, succ, edges, weak, strong),
        )
    return _verdict_without_violation(explored, goal_name, truncated)


def _bad_region[S: Hashable](
    g: Graph[S],
    goal: Callable[[S], bool],
    everywhere: bool,
    leadsto_from: Callable[[S], bool] | None,
) -> tuple[dict[S, tuple[S, str] | None], list[S], set[S]] | None:
    """The non-goal states a violating run can stay in, or None when there is none.

    Returns ``(parent, order, region)``: ``order`` lists the region by increasing stem length and
    ``parent`` rebuilds the stem of each state in it.
    """
    bad = {s for s in g.states if not goal(s)}
    if not bad:
        return None
    if leadsto_from is not None:
        # [](Q -> <>P): a violating run holds Q at some point, then stays ¬P forever. Every such run
        # has a witnessing reachable Q∧¬P state; seed from all of them and stay within ¬P (once P is
        # hit the obligation is discharged). Same ¬P-subgraph analysis as <>P, different seed.
        triggers = [s for s in g.states if s in bad and leadsto_from(s)]
        if not triggers:
            return None
        parent, order = _bfs(triggers, lambda s: [(a, t) for (a, t) in g.edges[s] if t in bad])
        return parent, order, set(order)
    if everywhere:
        # []<>P: a violating run may start anywhere, so seed from EVERY reachable ¬P state and take
        # stems over the full graph (the prefix may pass through P states before entering a stale cycle).
        parent, order_all = _bfs(g.initial, lambda s: g.edges[s])
        return parent, [s for s in order_all if s in bad], bad
    # <>P: a violating run is ¬P throughout, so seed from ¬P inits and stay within ¬P.
    bad_inits = [s for s in g.initial if s in bad]
    if not bad_inits:
        return None
    parent, order = _bfs(bad_inits, lambda s: [(a, t) for (a, t) in g.edges[s] if t in bad])
    return parent, order, set(order)


def has_internal_edge[S: Hashable](scc: set[S], succ: Mapping[S, list[tuple[str, S]]]) -> bool:
    """A non-trivial recurring set: >1 node, or a single node with a self-loop."""
    if len(scc) > 1:
        return True
    (only,) = tuple(scc)
    return any(t == only for _a, t in succ[only])


def _taken_inside[S: Hashable](a: str, scc: set[S], edges: Mapping[S, tuple[tuple[str, S], ...]]) -> bool:
    """Whether action ``a`` labels an edge that stays inside ``scc`` (a fair action taken on the cycle)."""
    return any(name == a and t in scc for s in scc for name, t in edges[s])


def _enables[S: Hashable](a: str, s: S, edges: Mapping[S, tuple[tuple[str, S], ...]]) -> bool:
    """Whether action ``a`` is enabled at ``s`` (it labels some outgoing edge in the full graph)."""
    return any(name == a for name, _t in edges[s])


def _find_fair_scc[S: Hashable](
    states: set[S],
    bad_succ: Mapping[S, list[tuple[str, S]]],
    edges: Mapping[S, tuple[tuple[str, S], ...]],
    weak: frozenset[str],
    strong: frozenset[str],
) -> set[S] | None:
    """A non-trivial SCC within ``states`` (over the ¬P subgraph ``bad_succ``) that hosts a cycle satisfying
    the fairness assumptions, or None — the search for a fair counterexample cycle.

    A cycle is ruled out when a fair action *must* fire on it:

    - **Weak fairness**: an action enabled in EVERY state of the SCC but never taken inside must eventually
      fire. No cycle in the SCC (nor in any subset, which keeps it enabled everywhere) is fair, so the SCC
      is skipped outright.
    - **Strong fairness**: an action enabled in ANY state of the SCC but never taken inside must fire *if it
      stays enabled infinitely often* — but a cycle that AVOIDS the states where it is enabled never enables
      it, so it carries no obligation. So instead of rejecting the whole SCC (the old bug: a fair cycle
      confined to a sub-SCC was missed, wrongly reporting the property holds), remove the states that enable
      the action and re-decompose the remainder, recursing to a fixpoint (Emerson-Lei fair-cycle detection).

    Only when no fair action forces itself does the SCC host a fair cycle."""
    for scc in tarjan(states, bad_succ):
        if not has_internal_edge(scc, bad_succ):
            continue
        if any(
            not _taken_inside(a, scc, edges) and all(_enables(a, s, edges) for s in scc) for a in weak
        ):
            continue  # a weakly-fair action is enabled throughout and never taken: no fair cycle here
        forced = next(
            (a for a in strong if not _taken_inside(a, scc, edges) and any(_enables(a, s, edges) for s in scc)),
            None,
        )
        if forced is None:
            return scc  # no fair action forces itself: this SCC hosts a fair cycle
        # A strongly-fair action is enabled somewhere but never taken. Any fair cycle must avoid the states
        # that enable it (it is never taken here), so drop them and look for a fair cycle in the remainder.
        sub = _find_fair_scc(
            {s for s in scc if not _enables(forced, s, edges)}, bad_succ, edges, weak, strong
        )
        if sub is not None:
            return sub
    return None


def tarjan[S: Hashable](nodes: set[S], succ: Mapping[S, list[tuple[str, S]]]) -> list[set[S]]:
    """Iterative Tarjan SCC over the subgraph induced by ``nodes`` (successors outside ``nodes`` are
    ignored). Iterative to avoid Python recursion limits on deep graphs."""
    index: dict[S, int] = {}
    low: dict[S, int] = {}
    on_stack: set[S] = set()
    stack: list[S] = []
    sccs: list[set[S]] = []
    counter = 0

    for root in nodes:
        if root in index:
            continue
        # work stack of (node, successor-iterator)
        work: list[tuple[S, int]] = [(root, 0)]
        succ_list: dict[S, list[S]] = {}
        while work:
            v, i = work[-1]
            if i == 0:
                index[v] = low[v] = counter
                counter += 1
                stack.append(v)
                on_stack.add(v)
                succ_list[v] = [t for _a, t in succ[v] if t in nodes]
            if i < len(succ_list[v]):
                work[-1] = (v, i + 1)
                w = succ_list[v][i]
                if w not in index:
                    work.append((w, 0))
                elif w in on_stack:
                    low[v] = min(low[v], index[w])
            else:
                if low[v] == index[v]:
                    comp: set[S] = set()
                    while True:
                        w = stack.pop()
                        on_stack.discard(w)
                        comp.add(w)
                        if w == v:
                            break
                    sccs.append(comp)
                work.pop()
                if work:
                    parent_v = work[-1][0]
                    low[parent_v] = min(low[parent_v], low[v])
    return sccs


def _bfs[S: Hashable](
    starts: Iterable[S], succ: Callable[[S], Iterable[tuple[str, S]]]
) -> tuple[dict[S, tuple[S, str] | None], list[S]]:
    """BFS from ``starts`` over ``succ``; returns (parent map for trace reconstruction, visit order
    — which is by increasing distance, so it yields shortest stems)."""
    parent: dict[S, tuple[S, str] | None] = {}
    order: list[S] = []
    for s in starts:
        if s not in parent:
            parent[s] = None
            order.append(s)
    head = 0
    while head < len(order):
        s = order[head]
        head += 1
        for a, t in succ(s):
            if t not in parent:
                parent[t] = (s, a)
                order.append(t)
    return parent, order


def _stem[S: Hashable](parent: Mapping[S, tuple[S, str] | None], state: S) -> tuple[Step[S], ...]:
    chain: list[Step[S]] = []
    cur: S | None = state
    while cur is not None:
        entry = parent.get(cur)
        if entry is None:
            chain.append(Step(action="<init>", state=cur))
            break
        prev, action = entry
        chain.append(Step(action=action, state=cur))
        cur = prev
    chain.reverse()
    return tuple(chain)


def _fair_cycle[S: Hashable](
    scc: set[S],
    entry: S,
    succ: Mapping[S, list[tuple[str, S]]],
    edges: Mapping[S, tuple[tuple[str, S], ...]],
    weak: frozenset[str],
    strong: frozenset[str],
) -> tuple[Step[S], ...]:
    """A closed walk from ``entry`` inside ``scc`` that is itself fair, so the printed loop is the real
    counterexample (#43).

    The shortest loop through ``entry`` can be unfair when ``scc`` is only fair as a whole: a self-loop at a
    state where a weakly-fair action stays enabled. The walk grows by detours until no obligation is left: a
    weak action enabled at every visited state needs a step that takes it or a visit to a state that
    disables it, and a strong action enabled at any visited state needs a step that takes it. When
    ``entry`` owes nothing, the walk starts as the shortest loop through it, and the states of that loop
    are checked the same way.

    Ends because each round takes one owed action or visits a state that disables it, and no action is
    owed twice. Returns ``()`` only when ``scc`` has no loop through ``entry``.
    """
    walk: list[Step[S]] = []
    cur = entry
    visited = {entry}
    taken: set[str] = set()

    def has_edge(a: str, s: S) -> bool:
        return any(name == a and t in scc for name, t in succ[s])

    def go(goal: Callable[[S], bool]) -> None:
        nonlocal cur
        path = _path_to(scc, cur, succ, goal)
        walk.extend(path)
        taken.update(step.action for step in path)
        visited.update(step.state for step in path)
        if path:
            cur = path[-1].state

    def take(a: str) -> None:
        nonlocal cur
        go(lambda s: has_edge(a, s) or (a in weak and not _enables(a, s, edges)))
        if _enables(a, cur, edges) or a in strong:
            t = next(t for name, t in succ[cur] if name == a and t in scc)
            walk.append(Step(action=a, state=t))
            taken.add(a)
            visited.add(t)
            cur = t

    while True:
        owed = [a for a in sorted(weak - taken) if all(_enables(a, s, edges) for s in visited)]
        owed += [a for a in sorted(strong - taken) if any(_enables(a, s, edges) for s in visited)]
        if owed:
            take(owed[0])
        elif cur != entry:
            go(lambda s: s == entry)
        elif walk:
            return tuple(walk)
        else:
            # Nothing is owed at ``entry`` alone. Start from the shortest loop and check again: the
            # states it visits can enable a strongly-fair action.
            loop = _simple_cycle(scc, entry, succ)
            if not loop:
                return ()
            walk.extend(loop)
            taken.update(step.action for step in loop)
            visited.update(step.state for step in loop)


def _path_to[S: Hashable](
    scc: set[S], start: S, succ: Mapping[S, list[tuple[str, S]]], goal: Callable[[S], bool]
) -> list[Step[S]]:
    """Shortest walk from ``start`` to a state with ``goal`` true, over edges inside ``scc`` (empty when
    ``start`` already satisfies it)."""
    parent: dict[S, tuple[S, str]] = {}
    frontier = [start]
    seen = {start}
    head = 0
    found: S | None = start if goal(start) else None
    while found is None and head < len(frontier):
        s = frontier[head]
        head += 1
        for a, t in succ[s]:
            if t in scc and t not in seen:
                seen.add(t)
                parent[t] = (s, a)
                frontier.append(t)
                if goal(t):
                    found = t
                    break
    if found is None:
        return []
    steps: list[Step[S]] = []
    cur = found
    while cur != start:
        pv, pa = parent[cur]
        steps.append(Step(action=pa, state=cur))
        cur = pv
    steps.reverse()
    return steps


def _simple_cycle[S: Hashable](
    scc: set[S], entry: S, succ: Mapping[S, list[tuple[str, S]]]
) -> tuple[Step[S], ...]:
    """Shortest loop from ``entry`` back to ``entry`` within the SCC (BFS over internal edges)."""
    parent: dict[S, tuple[S, str]] = {}
    frontier: list[S] = []
    for a, t in succ[entry]:
        if t in scc and t not in parent:
            parent[t] = (entry, a)
            frontier.append(t)
            if t == entry:  # a self-loop
                return (Step(action=a, state=entry),)
    head = 0
    while head < len(frontier):
        s = frontier[head]
        head += 1
        for a, t in succ[s]:
            if t not in scc:
                continue
            if t == entry:
                steps = [Step(action=a, state=entry)]
                cur = s
                while cur != entry:
                    pv, pa = parent[cur]
                    steps.append(Step(action=pa, state=cur))
                    cur = pv
                steps.reverse()
                return tuple(steps)
            if t not in parent:
                parent[t] = (s, a)
                frontier.append(t)
    return ()
