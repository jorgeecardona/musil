"""Open-system verification: check a system against adversarial external environments.

Real distributed systems do not operate in isolation. A service runs on Linux, inside K8s, talking
to AWS -- components that can crash, evict, throttle, or return wrong answers at any moment. musil's
closed-system ``check`` assumes the entire state space is under the model's control. ``check_open``
lifts that restriction: each external component is an ``EnvironmentSpec`` -- a contract consisting of
the non-deterministic *behaviors* it can exhibit, the *guarantees* it commits to, and the
*assumptions* those guarantees rest on (following seL4's two-layer assurance model: Klein et al.,
SOSP 2009).

``check_open`` composes by merging: env behaviors become additional actions (the BFS explores
*every* thing the environment can do), env guarantees become additional invariants. This is
Interface Automata composition (de Alfaro & Henzinger, ESEC/FSE 2001) -- the environment acts
adversarially within its contract; the system must handle all of it.

Assumptions are first-class: they are printed in the result, never silently swallowed. A guarantee
that rests on an unverified assumption is weaker than one that rests on a verified proof -- the
caller knows exactly what the verification is worth."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from musil.core import Action, Invariant, Model, Result, check
from musil.liveness import LivenessResult, check_liveness

__all__ = [
    "Assumption",
    "EnvironmentSpec",
    "OpenLivenessResult",
    "OpenResult",
    "check_liveness_open",
    "check_open",
]


@dataclass(frozen=True, slots=True)
class Assumption:
    """A named proof obligation taken on faith or verified elsewhere.

    ``status`` tracks where the assumption stands:
    - ``"axiom"``      — taken as a foundation; not expected to be proved (e.g., hardware correctness)
    - ``"verified"``   — machine-checked or formally proved (e.g., seL4 kernel proof)
    - ``"unverified"`` — stated but not yet validated (the default; should be addressed)

    ``source`` cites where the assumption comes from (paper, spec, URL).
    ``predicate`` is an optional machine-checkable version of the assumption; ``None`` for
    assumptions that cannot be expressed as a state predicate (e.g., "network eventually delivers").
    """

    name: str
    description: str
    status: Literal["axiom", "verified", "unverified"] = "unverified"
    source: str = ""
    predicate: Callable[[Any], bool] | None = None


@dataclass(slots=True)
class EnvironmentSpec[S: Hashable]:
    """A contract for one external component: what it can do, what it promises, and what it assumes.

    ``behaviors`` — the non-deterministic actions the environment can take. Each is an ``Action[S]``
    that fires from the *same* global state the system uses. The BFS in ``check_open`` explores
    every possible environment action from every state, so the system is checked against the worst
    possible environment (within the contract). Model each distinct failure mode -- crash, evict,
    wrong-answer, timeout -- as a separate behavior.

    ``guarantees`` — invariants the environment commits to hold in every reachable state. If the
    environment breaks one, ``check_open`` reports it as ``"<env.name>:<guarantee_name>"``.

    ``assumptions`` — named ``Assumption`` objects the guarantees rest on. Unverified assumptions
    are surfaced in ``OpenResult.unverified_assumptions``; they are never silently dropped.
    """

    name: str
    behaviors: list[Action[S]]
    guarantees: Mapping[str, Invariant[S]] = field(default_factory=dict[str, Invariant[S]])
    assumptions: Mapping[str, Assumption] = field(default_factory=dict[str, Assumption])


@dataclass(frozen=True, slots=True)
class OpenResult[S: Hashable]:
    """The outcome of ``check_open``. Wraps the underlying ``Result`` and surfaces every
    ``Assumption`` that is not yet ``"verified"`` -- these are the residual proof obligations
    the caller must discharge for the verification to be unconditional.

    ``bool(open_result)`` delegates to ``result.ok`` so it works in assertions. ``kind`` and
    ``truncated`` delegate too, so ``assert_ok`` and ``assert_violates`` see a check that stopped at
    ``max_states`` (``ok`` False, ``kind`` ``"truncated"``, #47)."""

    result: Result[S]
    unverified_assumptions: tuple[Assumption, ...]

    @property
    def ok(self) -> bool:
        return self.result.ok

    @property
    def kind(self) -> str | None:
        """The ``kind`` of the underlying ``Result``."""
        return self.result.kind

    @property
    def truncated(self) -> bool:
        """Whether the underlying check stopped at ``max_states``."""
        return self.result.truncated

    def __bool__(self) -> bool:
        return self.ok

    def __str__(self) -> str:
        lines = [str(self.result)]
        if self.unverified_assumptions:
            lines.append("Unverified assumptions (residual proof obligations):")
            for a in self.unverified_assumptions:
                src = f"  [{a.source}]" if a.source else ""
                lines.append(f"  [{a.status}] {a.name}: {a.description}{src}")
        return "\n".join(lines)


def check_open[S: Hashable](
    system: Model[S],
    *envs: EnvironmentSpec[S],
    max_states: int = 1_000_000,
) -> OpenResult[S]:
    """Check ``system`` against adversarial external environments.

    Composes the system and every environment by merging:
    - all ``env.behaviors`` into the system's actions (the BFS explores every env action)
    - all ``env.guarantees`` into the system's invariants (qualified as ``"<env.name>:<k>"``)

    Then calls the standard ``check`` on the composed model.

    ``check_open(system)`` with no environments is identical to ``check(system)``.

    Unverified assumptions from all environments are collected and returned in
    ``OpenResult.unverified_assumptions`` -- they are the residual proof obligations.
    """
    all_actions = list(system.actions)
    for env in envs:
        all_actions.extend(env.behaviors)

    all_invariants: dict[str, Invariant[S]] = dict(system.invariants)
    for env in envs:
        for k, inv in env.guarantees.items():
            all_invariants[f"{env.name}:{k}"] = inv

    composed = Model(
        init=system.init,
        actions=all_actions,
        invariants=all_invariants,
        terminal=system.terminal,
    )
    result = check(composed, max_states=max_states)

    unverified: list[Assumption] = []
    for env in envs:
        for assumption in env.assumptions.values():
            if assumption.status != "verified":
                unverified.append(assumption)

    return OpenResult(result=result, unverified_assumptions=tuple(unverified))


@dataclass(frozen=True, slots=True)
class OpenLivenessResult[S: Hashable]:
    """The outcome of ``check_liveness_open``: the underlying ``LivenessResult`` plus every ``Assumption``
    from the environments that is not yet ``"verified"`` (the residual proof obligations). ``bool`` and
    ``ok`` delegate to the liveness verdict, so it works in assertions. ``kind`` and ``truncated``
    delegate too, so ``assert_ok`` and ``assert_violates`` see a check that stopped at ``max_states``
    (``ok`` False, ``kind`` ``"truncated"``, #47)."""

    result: LivenessResult[S]
    unverified_assumptions: tuple[Assumption, ...]

    @property
    def ok(self) -> bool:
        return self.result.ok

    @property
    def kind(self) -> str | None:
        """The ``kind`` of the underlying ``LivenessResult``."""
        return self.result.kind

    @property
    def truncated(self) -> bool:
        """Whether the underlying check stopped at ``max_states``."""
        return self.result.truncated

    def __bool__(self) -> bool:
        return self.ok

    def __str__(self) -> str:
        lines = [str(self.result)]
        if self.unverified_assumptions:
            lines.append("Unverified assumptions (residual proof obligations):")
            for a in self.unverified_assumptions:
                src = f"  [{a.source}]" if a.source else ""
                lines.append(f"  [{a.status}] {a.name}: {a.description}{src}")
        return "\n".join(lines)


def check_liveness_open[S: Hashable](
    system: Model[S],
    *envs: EnvironmentSpec[S],
    goal: Callable[[S], bool],
    goal_name: str = "goal",
    everywhere: bool = False,
    leadsto_from: Callable[[S], bool] | None = None,
    fair: Iterable[str] | None = None,
    fair_strong: Iterable[str] = (),
    max_states: int = 1_000_000,
    canonicalize: Callable[[S], S] | None = None,
) -> OpenLivenessResult[S]:
    """Check a LIVENESS property of ``system`` under adversarial environments — the liveness counterpart
    of ``check_open``, so the same ``EnvironmentSpec`` faults are not written twice (once as env behaviors
    for the safety ``check_open``, once as hand-rolled unfair actions for ``check_liveness``).

    Composition: every ``env.behaviors`` action is merged into the model (the BFS explores every env
    action), and by default ``fair`` is the SYSTEM's own action names only — so environment behaviors are
    UNFAIR, i.e. an adversarial environment is never assumed to eventually 'help' reach the goal. Pass
    ``fair`` explicitly to override (e.g. add an env behavior whose ``EnvironmentSpec`` guarantees it is
    fairly scheduled, like "the network eventually delivers"); ``fair=()`` is strict no-fairness.

    ``goal`` / ``goal_name`` / ``everywhere`` / ``leadsto_from`` / ``fair_strong`` pass straight through to
    ``check_liveness`` (see there for ``<>P`` vs ``[]<>P`` vs the response form). Environment SAFETY
    guarantees are not re-checked here — they are safety, verified by ``check_open`` on the same envs; this
    form verifies the liveness goal under the env's faults. Unverified assumptions from all environments are
    surfaced in ``OpenLivenessResult.unverified_assumptions``.

    ``canonicalize`` turns on symmetry reduction and passes to ``check_liveness``, with the same
    conditions and the same refusals (#44). The symmetry must also map the environment behaviors to
    each other.

    ``check_liveness_open(system, goal=...)`` with no environments matches ``check_liveness(system, goal=...)``
    with ``fair`` defaulting to the system's own moves."""
    all_actions = list(system.actions)
    for env in envs:
        all_actions.extend(env.behaviors)
    composed = Model(
        init=system.init,
        actions=all_actions,
        invariants=system.invariants,
        terminal=system.terminal,
    )
    fairset: Iterable[str] = tuple(a.name for a in system.actions) if fair is None else fair
    result = check_liveness(
        composed,
        goal=goal,
        goal_name=goal_name,
        everywhere=everywhere,
        leadsto_from=leadsto_from,
        fair=fairset,
        fair_strong=fair_strong,
        max_states=max_states,
        canonicalize=canonicalize,
    )
    unverified = tuple(
        assumption
        for env in envs
        for assumption in env.assumptions.values()
        if assumption.status != "verified"
    )
    return OpenLivenessResult(result=result, unverified_assumptions=unverified)
