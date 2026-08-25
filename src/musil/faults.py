"""Faults that BUILD, and faults that CORRELATE -- the two shapes a fixed schedule cannot state.

Every fault musil could inject until now fires either at a *fixed time* (``sim``'s ``Crash`` and
``Partition`` are ``[start, end)`` windows in virtual time) or at *any* time (an
``EnvironmentSpec`` behavior whose guard is a state predicate the checker fires whenever it holds).
Two whole disturbance classes fall outside that:

**A fault that builds.** A leak that OOMs at age T, a certificate that expires, a disk that fills.
The trigger is not a clock reading, it is a quantity that *accumulates* until it crosses a limit.
Hand-picking a ``start`` time fakes the symptom and drops the cause: the model no longer says *why*
the fault fires, so it cannot answer the design question ("does capping the age keep us alive?").
``accumulator`` supplies the bounded counter and ``Accumulator.fault`` the transition that fires
when it crosses a threshold.

**A fault that correlates.** N actors that share a fate -- born in one roll, holding one lease,
sitting on one rack -- and therefore fail *together, in one step*. Independent per-actor faults
cannot reach that state whenever the model bounds concurrent failure, which real models do
(a PodDisruptionBudget, "at most f of N"): under a one-at-a-time budget, every interleaving of
single failures keeps a survivor, and the check passes. A correlated failure is not a voluntary
disruption and the budget does not apply to it, so it has to be its own primitive.
``cohort_faults`` is one atomic transition per cohort that takes the whole set down (and one heal
edge that brings it back).

Both are ordinary ``Action``s over the caller's own state, so they compose with everything: pass
them to ``Model.actions`` directly, or wrap them in an ``EnvironmentSpec`` when the fault belongs to
the platform rather than the system::

    env = EnvironmentSpec(name="paas", behaviors=list(cohort_faults(...)), assumptions={...})
    check_open(system, env)

Domain-free, like the rest of the kit: the counters and the liveness of each member live in fields
of the caller's own state, read and written through the functions handed to these factories."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Mapping
from dataclasses import dataclass

from musil.core import Action, Graph


@dataclass(frozen=True, slots=True)
class Accumulator[S: Hashable]:
    """A bounded, monotone counter over one field of the caller's state, plus the faults that fire
    when it crosses a threshold. Built by ``accumulator``.

    ``action`` is the growth step, to be added to the model's actions. ``level`` reads the counter
    out of a state, ``at_limit`` says whether a state sits at the bound, ``over`` turns a threshold
    into a guard, and ``fault`` builds the transition that fires past it."""

    name: str
    limit: int
    step: int
    action: Action[S]
    level: Callable[[S], int]
    at_limit: Callable[[S], bool]

    def over(self, threshold: int) -> Callable[[S], bool]:
        """The guard ``level(state) >= threshold`` -- the predicate form of "it crossed". Use it to
        gate any action, not only a fault: a degraded-mode switch, an alarm, a scale-out."""
        return lambda s: self.level(s) >= threshold

    def fault(
        self,
        *,
        name: str,
        threshold: int,
        effect: Callable[[S], S],
        when: Callable[[S], bool] | None = None,
    ) -> Action[S]:
        """The transition that fires once the counter reaches ``threshold``: ``effect`` is applied in
        every state where ``level(state) >= threshold`` (and ``when(state)``, if given, also holds).

        ``threshold`` above ``limit`` raises: the counter can never get there, so the fault would be
        dead by construction and the check would come back green having explored nothing. That is
        the failure this kit exists to prevent, so it is an error at build time rather than a quiet
        pass at check time. ``coverage`` still answers the weaker question -- whether the fault was
        ever *enabled* in the reachable space -- and ``reached`` answers it for the counter."""
        if threshold > self.limit:
            raise ValueError(
                f"threshold {threshold} is above the accumulator's limit {self.limit}: "
                f"{name!r} could never fire"
            )
        if threshold < 0:
            raise ValueError(f"threshold must be >= 0, got {threshold}")
        crossed = self.over(threshold)
        if when is None:
            return Action(name=name, enabled=crossed, apply=effect)
        gate = when
        return Action(name=name, enabled=lambda s: crossed(s) and gate(s), apply=effect)

    def reached(self, graph: Graph[S], threshold: int) -> bool:
        """Did any reachable state have the counter at or above ``threshold``? False means the
        growth never got that far, so anything guarded on it never fired and a green result says
        nothing about it -- raise the growth's reach or lower the threshold before quoting the
        result."""
        return any(self.level(s) >= threshold for s in graph.states)

    def saturated(self, graph: Graph[S]) -> bool:
        """Did the counter hit its ``limit`` anywhere in the reachable space? True means the bound
        was binding, so the model never explored a larger value; whether that matters depends on
        whether anything is guarded above it."""
        return any(self.at_limit(s) for s in graph.states)


def accumulator[S: Hashable](
    *,
    get: Callable[[S], int],
    put: Callable[[S, int], S],
    limit: int,
    step: int = 1,
    name: str = "resource",
    grows: Callable[[S], bool] | None = None,
) -> Accumulator[S]:
    """A growth action over the caller's counter field, bounded at ``limit``.

    ``get(state)`` reads the current level and ``put(state, n)`` returns a state with the level at
    ``n``. The action is named ``f"{name}:grow"``, adds ``step`` per firing, and **clamps** at
    ``limit`` -- so the counter contributes at most ``limit // step + 1`` values to the state space,
    finite by construction rather than by hitting ``max_states``. ``grows`` gates the growth on the
    rest of the state (a process only leaks while it runs, a node only ages while it is up); without
    it, growth is always enabled below the limit.

    The limit is a *modelling* bound, not the fault: clamping means the model stops distinguishing
    levels above it, which is sound exactly when nothing is guarded above ``limit``. Put the fault's
    threshold at or below it -- ``Accumulator.fault`` refuses a higher one.

    Resetting is the caller's job and is ordinary state: a restart writes ``put(s, 0)``, a partial
    reclaim writes ``put(s, get(s) - freed)``. This helper only supplies the growth and the bound.

    ``terminal`` matters, as it does for ``bounded_clock``: at the limit the growth is disabled, so a
    state whose only remaining move was the growth has no enabled action and ``check`` calls it a
    deadlock. That is a false alarm -- the model did not deadlock, the counter stopped -- so mark
    those states terminal (``terminal=acc.at_limit``) when nothing else can happen there."""
    if limit < 0:
        raise ValueError(f"limit must be >= 0, got {limit}")
    if step < 1:
        raise ValueError(f"step must be >= 1, got {step}")

    def at_limit(state: S) -> bool:
        return get(state) >= limit

    def enabled(state: S) -> bool:
        return get(state) < limit and (grows is None or grows(state))

    def apply(state: S) -> S:
        return put(state, min(get(state) + step, limit))

    return Accumulator(
        name=name,
        limit=limit,
        step=step,
        action=Action(name=f"{name}:grow", enabled=enabled, apply=apply),
        level=get,
        at_limit=at_limit,
    )


def in_lockstep[S: Hashable](
    *accumulators: Accumulator[S],
    name: str = "lockstep",
) -> Action[S]:
    """One atomic action that grows **every** accumulator that can grow -- shared time, not
    interleaved growth.

    Handing the checker N separate growth actions says the counters advance *independently*, so BFS
    explores states where one actor aged three steps while its neighbour aged none. For a leak per
    process that is right. For *age* it is wrong physics and it hides the bug: a cohort born
    together ages together, and "they all reach T at the same moment" is exactly the state the
    interleaved model spends its time avoiding.

    Enabled while at least one accumulator can grow; each one that is enabled advances by its own
    ``step``, the rest stand still (a node that is down does not age -- express that through the
    accumulator's ``grows`` guard)."""
    accs = accumulators

    def enabled(state: S) -> bool:
        return any(a.action.enabled(state) for a in accs)

    def apply(state: S) -> S:
        # decide who grows from the state as it was *before* the step: the growth is one atomic
        # move, so a guard that goes false because an earlier member already advanced (an urgency
        # condition, a "nobody is overdue" gate) must not stop the rest of the cohort from moving.
        movers = [a for a in accs if a.action.enabled(state)]
        for a in movers:
            state = a.action.apply(state)
        return state

    return Action(name=f"{name}:grow", enabled=enabled, apply=apply)


def cohort_faults[S: Hashable, M: Hashable](
    *,
    cohorts: Mapping[str, Iterable[M]],
    fail: Callable[[S, M], S],
    failed: Callable[[S, M], bool],
    heal: Callable[[S, M], S] | None = None,
    when: Callable[[S, tuple[M, ...]], bool] | None = None,
    name: str = "cohort",
) -> tuple[Action[S], ...]:
    """Correlated failure as one primitive: for each cohort, a single action that fails **all** its
    members in one step (and, with ``heal``, a single action that brings them all back).

    ``cohorts`` maps a cohort name to its members -- whatever identifies an actor in the caller's
    state (a node name, an index). ``fail(state, member)`` returns the state with that one member
    down and ``failed(state, member)`` says whether it already is; the cohort action folds ``fail``
    over the members that are still up, in the order given, and produces one successor. ``heal``
    folds the same way over the members that are down. ``when(state, members)`` gates the fault on
    the rest of the state -- pass ``Accumulator``-derived predicates here to say "the cohort dies
    once every member has aged past T".

    The actions are named ``f"{name}:{cohort}:fail"`` and ``f"{name}:{cohort}:heal"``.

    **Why this cannot be N independent faults.** Not because BFS could not schedule N single
    failures back to back -- it can. Because a model that bounds concurrent failure (a disruption
    budget, "at most f of N", a guard that only lets one actor be down at a time) makes that
    schedule unreachable, and the budget is *right* about voluntary disruptions and *wrong* about
    shared fate. The atomic cohort transition is the one the budget does not get to constrain. It
    also makes the counterexample legible: one step named for the cohort, instead of N steps the
    reader has to recognise as simultaneous.

    A cohort with no members is an error -- it would build an action that can never fire."""
    actions: list[Action[S]] = []
    for cohort, raw_members in cohorts.items():
        members = tuple(raw_members)
        if not members:
            raise ValueError(f"cohort {cohort!r} has no members")
        actions.append(_cohort_action(f"{name}:{cohort}:fail", members, fail, failed, when, down=True))
        if heal is not None:
            actions.append(
                _cohort_action(f"{name}:{cohort}:heal", members, heal, failed, None, down=False)
            )
    return tuple(actions)


def _cohort_action[S: Hashable, M: Hashable](
    action_name: str,
    members: tuple[M, ...],
    move: Callable[[S, M], S],
    failed: Callable[[S, M], bool],
    when: Callable[[S, tuple[M, ...]], bool] | None,
    *,
    down: bool,
) -> Action[S]:
    """One cohort transition. ``down=True`` acts on the members that are still up (the fault),
    ``down=False`` on the members that are down (the heal); either way it is a single step."""

    def acts_on(state: S, member: M) -> bool:
        return failed(state, member) != down

    def enabled(state: S) -> bool:
        if when is not None and not when(state, members):
            return False
        return any(acts_on(state, m) for m in members)

    def apply(state: S) -> S:
        # who moves is read from the incoming state, not from the half-updated one: the whole point
        # of the primitive is that the members go together, so failing one must not change whether
        # the next one is taken.
        moving = [m for m in members if acts_on(state, m)]
        for m in moving:
            state = move(state, m)
        return state

    return Action(name=action_name, enabled=enabled, apply=apply)
