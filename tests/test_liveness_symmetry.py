"""Symmetry reduction for liveness (#44): ``check_liveness(model, canonicalize=...)`` gives the verdict
of the unreduced check, returns a counterexample that is a run of the model, and refuses a goal or a
fair set that the symmetry does not preserve."""

from __future__ import annotations

import random
from collections.abc import Callable, Hashable
from dataclasses import dataclass, replace

import pytest

from musil import Action, Model, check_liveness, explore
from musil.env import EnvironmentSpec, check_liveness_open
from musil.liveness import LivenessResult, check_liveness_of
from musil.symmetry import Canonicalizer, canonical_by_fields


def assert_real_lasso[S: Hashable](
    model: Model[S],
    result: LivenessResult[S],
    goal: Callable[[S], bool],
    *,
    weak: frozenset[str] = frozenset(),
    strong: frozenset[str] = frozenset(),
    from_init: bool = True,
) -> None:
    """Replay ``result`` on the model without any reduction and check that the loop is fair."""
    actions = {a.name: a for a in model.actions}
    state = result.stem[0].state
    if from_init:
        assert state in model.initial_states()
    for step in (*result.stem[1:], *result.cycle):
        action = actions[step.action]
        assert action.enabled(state), f"{step.action} is not enabled at {state}"
        assert action.apply(state) == step.state
        state = step.state
    if result.kind != "fair-cycle":
        return
    assert result.cycle
    assert state == result.stem[-1].state, "the loop does not close"
    on_loop = [step.state for step in result.cycle]
    assert not any(goal(s) for s in on_loop)
    taken = {step.action for step in result.cycle}
    for name in weak - taken:
        assert not all(actions[name].enabled(s) for s in on_loop), f"{name} is starved"
    for name in strong - taken:
        assert not any(actions[name].enabled(s) for s in on_loop), f"{name} is starved"


# --- a token model: a loop of the reduced graph that swaps two nodes ---------------------------------


@dataclass(frozen=True, order=True)
class Worker:
    need: bool = True
    token: bool = False


@dataclass(frozen=True)
class Ring:
    workers: tuple[Worker, ...]


def token_model(n: int) -> Model[Ring]:
    """A worker finishes its work only while it holds the token. The token moves to any worker that
    still has work."""

    def work(i: int) -> Action[Ring]:
        return Action(
            f"Work{i}",
            lambda s: s.workers[i].need and s.workers[i].token,
            lambda s: Ring((*s.workers[:i], replace(s.workers[i], need=False), *s.workers[i + 1 :])),
        )

    def give(i: int, j: int) -> Action[Ring]:
        def apply(s: Ring) -> Ring:
            workers = list(s.workers)
            workers[i] = replace(workers[i], token=False)
            workers[j] = replace(workers[j], token=True)
            return Ring(tuple(workers))

        return Action(f"Pass{i}{j}", lambda s: s.workers[i].token and s.workers[j].need, apply)

    actions = [work(i) for i in range(n)] + [give(i, j) for i in range(n) for j in range(n) if i != j]
    init = Ring((Worker(token=True), *(Worker() for _ in range(n - 1))))
    return Model(init=init, actions=actions, terminal=lambda _s: True)


def all_done(s: Ring) -> bool:
    return not any(w.need for w in s.workers)


def sort_workers() -> Callable[[Ring], Ring]:
    return canonical_by_fields("workers")


def test_weak_fairness_fails_on_a_loop_that_swaps_nodes() -> None:
    # Pass01, Pass10 loops between two symmetric states. Work0 is enabled in one and Work1 in the other,
    # so neither is enabled all the time: weak fairness does not force them. The reduced graph has one
    # state for both, where "Work" looks always enabled.
    model = token_model(2)
    works = frozenset({"Work0", "Work1"})
    full = check_liveness(model, goal=all_done, fair=works)
    reduced = check_liveness(model, goal=all_done, fair=works, canonicalize=sort_workers())
    assert (full.ok, full.kind) == (False, "fair-cycle")
    assert (reduced.ok, reduced.kind) == (False, "fair-cycle")
    assert_real_lasso(model, reduced, all_done, weak=works)

    # The analysis of the reduced graph alone says the property holds. That is the wrong verdict the
    # refusal in check_liveness_of prevents.
    naive = replace(explore(model, canonicalize=sort_workers()), canonicalized=False)
    assert check_liveness_of(naive, goal=all_done, fair=works).ok


def test_strong_fairness_holds_with_and_without_reduction() -> None:
    for n in (2, 3):
        model = token_model(n)
        works = [f"Work{i}" for i in range(n)]
        passes = [a.name for a in model.actions if a.name.startswith("Pass")]
        strong = [*works, *passes]
        full = check_liveness(model, goal=all_done, fair_strong=strong)
        reduced = check_liveness(model, goal=all_done, fair_strong=strong, canonicalize=sort_workers())
        assert full.ok and reduced.ok
        assert len(explore(model, canonicalize=sort_workers()).states) < len(explore(model).states)


# --- a replicated store, as in #44: every block returns to full replication ---------------------------


@dataclass(frozen=True, order=True)
class Node:
    up: bool = True
    has: bool = True
    seen: bool = False


@dataclass(frozen=True)
class Store:
    nodes: tuple[Node, ...]
    crashes_left: int


def store_model(n: int, crashes: int) -> Model[Store]:
    """``n`` nodes hold one block. A crash loses the node's copy. A node that is up and has no copy
    repairs from a node that is up and has one. ``Gossip`` flips a bit and has no fairness."""

    def put(s: Store, i: int, node: Node) -> tuple[Node, ...]:
        return (*s.nodes[:i], node, *s.nodes[i + 1 :])

    def node_actions(i: int) -> list[Action[Store]]:
        return [
            Action(
                f"Crash{i}",
                lambda s: s.nodes[i].up and s.crashes_left > 0,
                lambda s: Store(put(s, i, replace(s.nodes[i], up=False, has=False)), s.crashes_left - 1),
            ),
            Action(
                f"Restart{i}",
                lambda s: not s.nodes[i].up,
                lambda s: replace(s, nodes=put(s, i, replace(s.nodes[i], up=True))),
                fair="weak",
            ),
            Action(
                f"Repair{i}",
                lambda s: s.nodes[i].up and not s.nodes[i].has and any(m.up and m.has for m in s.nodes),
                lambda s: replace(s, nodes=put(s, i, replace(s.nodes[i], has=True))),
                fair="weak",
            ),
            Action(
                f"Gossip{i}",
                lambda s: s.nodes[i].up,
                lambda s: replace(s, nodes=put(s, i, replace(s.nodes[i], seen=not s.nodes[i].seen))),
            ),
        ]

    actions = [a for i in range(n) for a in node_actions(i)]
    return Model(init=Store(tuple(Node() for _ in range(n)), crashes), actions=actions)


def full_replication(s: Store) -> bool:
    return all(node.up and node.has for node in s.nodes)


def sort_nodes() -> Callable[[Store], Store]:
    return canonical_by_fields("nodes")


def swap_nodes(s: Store) -> list[Store]:
    """``s`` with nodes k and k+1 swapped, for each k: what a hand-written ``swaps`` looks like."""
    return [
        replace(s, nodes=(*s.nodes[:k], s.nodes[k + 1], s.nodes[k], *s.nodes[k + 2 :]))
        for k in range(len(s.nodes) - 1)
    ]


def test_store_returns_to_full_replication_with_fewer_states() -> None:
    model = store_model(4, crashes=2)
    reduced = check_liveness(model, goal=full_replication, everywhere=True, canonicalize=sort_nodes())
    full = check_liveness(model, goal=full_replication, everywhere=True)
    assert full.ok and reduced.ok
    assert reduced.states_explored * 4 < full.states_explored


def test_store_without_fair_repair_fails_with_a_real_lasso() -> None:
    model = store_model(3, crashes=1)
    restarts = frozenset(f"Restart{i}" for i in range(3))
    full = check_liveness(model, goal=full_replication, everywhere=True, fair=restarts)
    reduced = check_liveness(
        model, goal=full_replication, everywhere=True, fair=restarts, canonicalize=sort_nodes()
    )
    assert (full.ok, full.kind) == (False, "fair-cycle")
    assert (reduced.ok, reduced.kind) == (False, "fair-cycle")
    assert_real_lasso(model, reduced, full_replication, weak=restarts)
    assert reduced.states_explored < full.states_explored


def test_store_that_can_lose_every_copy_is_p_unreachable() -> None:
    model = store_model(3, crashes=3)
    full = check_liveness(model, goal=full_replication, everywhere=True)
    reduced = check_liveness(model, goal=full_replication, everywhere=True, canonicalize=sort_nodes())
    assert (full.ok, full.kind) == (False, "p-unreachable")
    assert (reduced.ok, reduced.kind) == (False, "p-unreachable")
    assert_real_lasso(model, reduced, full_replication)
    assert not any(node.has for node in reduced.stem[-1].state.nodes)


def test_response_property_agrees_and_its_stem_starts_at_a_real_trigger() -> None:
    model = store_model(3, crashes=1)

    def degraded(s: Store) -> bool:
        return any(not node.has for node in s.nodes)

    ok = check_liveness(model, goal=full_replication, leadsto_from=degraded, canonicalize=sort_nodes())
    assert ok.ok and check_liveness(model, goal=full_replication, leadsto_from=degraded).ok

    bad = check_liveness(model, goal=full_replication, leadsto_from=degraded, fair=(), canonicalize=sort_nodes())
    assert (bad.ok, bad.kind) == (False, "fair-cycle")
    assert degraded(bad.stem[0].state)
    assert bad.stem[0].state in explore(model).states
    assert_real_lasso(model, bad, full_replication, from_init=False)


# --- refusals ---------------------------------------------------------------------------------------


def test_a_goal_that_names_a_node_is_refused() -> None:
    model = store_model(3, crashes=1)
    with pytest.raises(ValueError, match="goal is not symmetric"):
        check_liveness(model, goal=lambda s: s.nodes[0].has, everywhere=True, canonicalize=sort_nodes())


def test_a_trigger_that_names_a_node_is_refused() -> None:
    model = store_model(3, crashes=1)
    with pytest.raises(ValueError, match="leadsto_from is not symmetric"):
        check_liveness(
            model,
            goal=full_replication,
            leadsto_from=lambda s: not s.nodes[0].has,
            canonicalize=sort_nodes(),
        )


def test_a_fair_set_with_one_node_of_a_family_is_refused() -> None:
    model = store_model(3, crashes=1)
    restarts = [f"Restart{i}" for i in range(3)]
    for fair, strong in (([*restarts, "Repair0"], []), (restarts, ["Repair0"])):
        with pytest.raises(ValueError, match="fair actions are not symmetric"):
            check_liveness(
                model,
                goal=full_replication,
                everywhere=True,
                fair=fair,
                fair_strong=strong,
                canonicalize=sort_nodes(),
            )
    # The refusal is needed: without reduction the property fails, because Repair1 is not fair. No state
    # of the reduced graph enables Repair1, so the reduced graph alone does not show it.
    assert not check_liveness(model, goal=full_replication, everywhere=True, fair=[*restarts, "Repair0"]).ok
    reduced = explore(model, canonicalize=sort_nodes())
    assert not any(name == "Repair1" for s in reduced.states for name, _ in reduced.edges[s])


def test_fair_actions_need_a_canonicalizer_that_lists_variants() -> None:
    model = store_model(3, crashes=1)

    def by_hand(s: Store) -> Store:
        return replace(s, nodes=tuple(sorted(s.nodes)))

    with pytest.raises(ValueError, match=r"musil\.symmetry\.Canonicalizer"):
        check_liveness(model, goal=full_replication, everywhere=True, canonicalize=by_hand)
    # Without fair actions any canonicalize is accepted.
    bare = check_liveness(model, goal=full_replication, everywhere=True, fair=(), canonicalize=by_hand)
    assert (bare.ok, bare.kind) == (False, "fair-cycle")
    assert_real_lasso(model, bare, full_replication)
    # Wrapped with its swaps, the function is accepted with fair actions.
    wrapped = Canonicalizer(canonical=by_hand, swaps=swap_nodes)
    assert check_liveness(model, goal=full_replication, everywhere=True, canonicalize=wrapped).ok


def test_a_model_that_is_not_symmetric_is_refused() -> None:
    # Node 1 has no Gossip action, so swapping nodes 0 and 1 is not a symmetry of the model.
    model = store_model(3, crashes=1)
    lopsided = replace(model, actions=[a for a in model.actions if a.name != "Gossip1"])
    with pytest.raises(ValueError, match="not a symmetry of the model"):
        check_liveness(lopsided, goal=full_replication, everywhere=True, canonicalize=sort_nodes())


def test_two_actions_that_do_the_same_and_differ_in_fairness_are_refused() -> None:
    # Tick and Tock change nothing and are always enabled. The check cannot tell which one is the image
    # of Tick under a swap of nodes, so it cannot show that the fair set is symmetric.
    model = store_model(2, crashes=1)
    noop: list[Action[Store]] = [Action("Tick", lambda _s: True, lambda s: s), Action("Tock", lambda _s: True, lambda s: s)]
    both = replace(model, actions=[*model.actions, *noop])
    fair = [a.name for a in model.actions if a.fair == "weak"]
    with pytest.raises(ValueError, match="cannot tell which action"):
        check_liveness(
            both, goal=full_replication, everywhere=True, fair=[*fair, "Tock"], canonicalize=sort_nodes()
        )
    assert check_liveness(both, goal=full_replication, everywhere=True, fair=fair, canonicalize=sort_nodes()).ok


def test_a_canonicalize_with_two_forms_for_one_class_is_refused() -> None:
    model = store_model(3, crashes=1)
    half_sorted = Canonicalizer[Store](
        canonical=lambda s: replace(s, nodes=(*sorted(s.nodes[:2]), s.nodes[2])), swaps=swap_nodes
    )
    with pytest.raises(ValueError, match="one state per symmetry class"):
        check_liveness(model, goal=full_replication, everywhere=True, canonicalize=half_sorted)


def test_a_reduced_graph_with_fair_actions_is_refused() -> None:
    model = store_model(2, crashes=1)
    graph = explore(model, canonicalize=sort_nodes())
    assert graph.canonicalized and not explore(model).canonicalized
    assert isinstance(sort_nodes(), Canonicalizer)
    with pytest.raises(ValueError, match="canonicalize"):
        check_liveness_of(graph, goal=full_replication, everywhere=True, fair=["Repair0", "Repair1"])
    assert not check_liveness_of(graph, goal=full_replication, everywhere=True).ok


def test_open_liveness_takes_canonicalize() -> None:
    system = store_model(3, crashes=0)
    crash = [
        Action(
            f"EnvCrash{i}",
            (lambda s, i=i: s.nodes[i].up and s.crashes_left == 0 and all(n.has for n in s.nodes)),
            (
                lambda s, i=i: Store(
                    (*s.nodes[:i], replace(s.nodes[i], up=False, has=False), *s.nodes[i + 1 :]), -1
                )
            ),
        )
        for i in range(3)
    ]
    env = EnvironmentSpec(name="faults", behaviors=crash)
    fair = [a.name for a in system.actions if a.fair == "weak"]
    full = check_liveness_open(system, env, goal=full_replication, everywhere=True, fair=fair)
    reduced = check_liveness_open(
        system, env, goal=full_replication, everywhere=True, fair=fair, canonicalize=sort_nodes()
    )
    assert full.ok and reduced.ok
    assert reduced.result.states_explored < full.result.states_explored


# --- differential check on random symmetric models -----------------------------------------------------


@dataclass(frozen=True)
class Procs:
    local: tuple[int, ...]


def random_symmetric_model(rng: random.Random, n: int, k: int) -> tuple[Model[Procs], list[list[str]]]:
    """``n`` identical processes with local states ``0..k-1``. Each rule moves one process from one
    local state to another one, with a guard on how many processes are in some local state. Returns
    the model and the action families: one action per process and rule, and the rules with the same
    move in one family, so that a family is told from another by what it does."""
    families: dict[tuple[int, int], list[str]] = {}
    actions: list[Action[Procs]] = []
    for r in range(rng.randint(3, 6)):
        src, watched = rng.randrange(k), rng.randrange(k)
        dst = rng.choice([v for v in range(k) if v != src])
        at_least = rng.randint(0, 2)
        for i in range(n):
            name = f"r{r}p{i}"
            families.setdefault((src, dst), []).append(name)
            actions.append(
                Action(
                    name,
                    (
                        lambda s, i=i, src=src, watched=watched, at_least=at_least: s.local[i] == src
                        and s.local.count(watched) >= at_least
                    ),
                    (lambda s, i=i, dst=dst: Procs((*s.local[:i], dst, *s.local[i + 1 :]))),
                )
            )
    return Model(init=Procs((0,) * n), actions=actions, terminal=lambda _s: True), list(families.values())


def test_random_symmetric_models_agree_with_the_unreduced_check() -> None:
    rng = random.Random(44)
    canon: Callable[[Procs], Procs] = canonical_by_fields("local")
    seen: set[tuple[bool, str | None]] = set()
    for _ in range(300):
        model, families = random_symmetric_model(rng, n=3, k=3)
        kinds = [rng.choice(["weak", "weak", "strong", "none", "none"]) for _ in families]
        weak = frozenset(name for fam, kind in zip(families, kinds, strict=True) if kind == "weak" for name in fam)
        strong = frozenset(name for fam, kind in zip(families, kinds, strict=True) if kind == "strong" for name in fam)
        target, count = rng.randrange(3), rng.randint(1, 3)
        trigger = rng.randrange(3)

        def goal(s: Procs, target: int = target, count: int = count) -> bool:
            return s.local.count(target) >= count

        def triggered(s: Procs, trigger: int = trigger) -> bool:
            return trigger in s.local

        for everywhere, leadsto in ((False, None), (True, None), (False, triggered)):

            def run(
                canonicalize: Callable[[Procs], Procs] | None,
                model: Model[Procs] = model,
                goal: Callable[[Procs], bool] = goal,
                weak: frozenset[str] = weak,
                strong: frozenset[str] = strong,
                everywhere: bool = everywhere,
                leadsto: Callable[[Procs], bool] | None = leadsto,
            ) -> LivenessResult[Procs]:
                return check_liveness(
                    model,
                    goal=goal,
                    fair=weak,
                    fair_strong=strong,
                    everywhere=everywhere,
                    leadsto_from=leadsto,
                    canonicalize=canonicalize,
                )

            full = run(None)
            reduced = run(canon)
            assert (reduced.ok, reduced.kind) == (full.ok, full.kind)
            seen.add((reduced.ok, reduced.kind))
            if not reduced.ok:
                assert_real_lasso(
                    model, reduced, goal, weak=weak, strong=strong, from_init=leadsto is None
                )
    assert seen == {(True, None), (False, "p-unreachable"), (False, "fair-cycle")}
