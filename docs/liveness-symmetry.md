# Symmetry reduction for liveness

Pass `canonicalize=` to `check_liveness` when the model has interchangeable nodes and the full state
space is too large. The verdict is the verdict of the full check, on fewer states.

Build `canonicalize` with `canonical_by_sorting`, `canonical_by_fields` or
`canonical_by_permutations` from `musil.symmetry`.

## Example

Four nodes hold one block. A crash loses the node's copy. `Repair0` .. `Repair3` are one action
per node, each weakly fair. The property: the store always returns to full replication.

```python
from dataclasses import dataclass, replace

from musil import Action, Model, check_liveness
from musil.symmetry import canonical_by_fields

N = 4


@dataclass(frozen=True, order=True)
class Node:
    up: bool = True
    has_block: bool = True
    seen: bool = False


@dataclass(frozen=True)
class Store:
    nodes: tuple[Node, ...]
    crashes_left: int


def change(s: Store, i: int, **fields: bool) -> tuple[Node, ...]:
    return (*s.nodes[:i], replace(s.nodes[i], **fields), *s.nodes[i + 1 :])


def node_actions(i: int) -> list[Action[Store]]:
    return [
        Action(
            f"Crash{i}",
            lambda s: s.nodes[i].up and s.crashes_left > 0,
            lambda s: Store(change(s, i, up=False, has_block=False), s.crashes_left - 1),
        ),
        Action(
            f"Restart{i}",
            lambda s: not s.nodes[i].up,
            lambda s: replace(s, nodes=change(s, i, up=True)),
            fair="weak",
        ),
        Action(
            f"Repair{i}",
            lambda s: s.nodes[i].up
            and not s.nodes[i].has_block
            and any(n.up and n.has_block for n in s.nodes),
            lambda s: replace(s, nodes=change(s, i, has_block=True)),
            fair="weak",
        ),
        Action(
            f"Gossip{i}",
            lambda s: s.nodes[i].up,
            lambda s: replace(s, nodes=change(s, i, seen=not s.nodes[i].seen)),
        ),
    ]


model = Model(
    init=Store(tuple(Node() for _ in range(N)), crashes_left=3),
    actions=[a for i in range(N) for a in node_actions(i)],
)


def full_replication(s: Store) -> bool:
    return all(n.up and n.has_block for n in s.nodes)


by_node = canonical_by_fields("nodes")

full = check_liveness(model, goal=full_replication, everywhere=True)
reduced = check_liveness(model, goal=full_replication, everywhere=True, canonicalize=by_node)
print(full.ok, full.states_explored)
print(reduced.ok, reduced.states_explored)
```

```text
True 1728
True 256
```

Without fair repairs the property fails. The counterexample is a run of the model: every step is
an action of the model applied to the state before it.

```python
restarts = [f"Restart{i}" for i in range(N)]
broken = check_liveness(
    model, goal=full_replication, everywhere=True, fair=restarts, canonicalize=by_node
)
print(broken.kind, broken.action_names)
```

```text
fair-cycle ('Crash0', 'Restart0', 'Crash0', 'Restart0', 'Crash0', 'Restart0', 'Gossip0', 'Gossip0')
```

A fair set with one node of a family is refused:

```python
check_liveness(
    model,
    goal=full_replication,
    everywhere=True,
    fair=[*restarts, "Repair0"],
    canonicalize=by_node,
)
```

```text
ValueError: check_liveness: the fair actions are not symmetric. Repair1 and Repair0 are the same
action on different nodes, and only one of them is fair, or they are fair in different ways. List
every action of a symmetric family in fair / fair_strong (all of Repair0..RepairN, not one), or
drop canonicalize.
```

## The three conditions

The verdict with `canonicalize` equals the verdict without it when all three hold.

1. Symmetry of the model: `canonicalize` returns the same state for every state of a symmetry
   class. Each symmetry maps initial states to initial states and actions to actions: a swap of
   nodes 0 and 1 turns `Repair0` into `Repair1`, and `Repair1` does from the swapped state what
   `Repair0` does from the state.
2. Symmetric property: `goal` and `leadsto_from` give the same answer for a state and for its
   canonical form. "Every node has the block" is symmetric. "Node 0 has the block" is not.
3. Symmetric fair sets: `fair` and `fair_strong` hold every action of a symmetric family or
   none of it. All of `Repair0` .. `Repair3` is symmetric. `Repair0` alone is not.

Fairness keeps its meaning: each action is fair on its own. `Repair0` .. `Repair3` in `fair` means
four fairness assumptions, as without `canonicalize`.

## What is refused

`check_liveness` raises `ValueError` in these cases.

- `goal` or `leadsto_from` differs between a state and its canonical form, or between a state of
  the reduced graph and one of its variants in `swaps`.
- A symmetry maps a fair action to an action that is not fair in the same way.
- Two actions do the same in every state checked and differ in fairness. The check cannot tell
  which one is the image of a fair action, so it cannot show condition 3. Give them the same
  fairness.
- There are fair actions and `canonicalize` is a plain function. Condition 3 needs the symmetries
  as functions on states. Wrap the function:
  `Canonicalizer(canonical=my_function, swaps=my_swaps)`. `my_swaps(state)` returns the state with
  nodes 0 and 1 swapped, then with nodes 1 and 2 swapped, and so on.
- A state and its variant do not have the same moves, or `canonicalize` gives two variants of a
  state different canonical forms.
- `check_liveness_of` gets a graph built with `canonicalize` and a fair action. Fairness per action
  cannot be read from a reduced graph.

## What is not checked

Condition 3 is checked in full when condition 1 holds: the check follows every action through the
symmetries in `swaps`, also the actions that no state of the reduced graph enables.

Conditions 1 and 2 are the caller's obligation, as for `check`. They are checked on the states
the run sees. That catches a goal that names a node in the cases tried. It is not a proof.

Before you trust a large instance, run the check with and without `canonicalize` on a small one,
as the example does, and compare `ok` and `kind`.

A failed verdict needs less trust than a passed one. The `stem` and the `cycle` of a `fair-cycle`
result are a run of the model and the loop is fair, whatever `canonicalize` does. You can replay
them. A `p-unreachable` result has a real `stem`, and the claim that the goal is unreachable from
its last state rests on conditions 1 and 2.

## Cost

Reachability and the search for loops run on the reduced graph. Each loop (strongly connected
component) of non-goal states of the reduced graph is then explored once more without the
reduction. `states_explored` counts both.

The gain is large when the loops of non-goal states are small: a model where faults are bounded
and each repair is a step forward. The gain is small when one loop of non-goal states covers most
of the state space in every node order. Then the second exploration visits most of the full graph.

A loop that grows past `max_states` is skipped. If no violation is found, the result is then not ok:
`ok` is `False`, `kind` is `"truncated"` and `truncated` is `True`.

## A violation under `max_states` is real

A violation reported by a run that stopped at `max_states` is a violation of the whole model, with
or without `canonicalize` (#48). Raise `max_states` only when the result is `kind="truncated"`.

`explore` records the states at the cut in `Graph.frontier`. Their edges are missing or partial.
Every edge that is recorded is a move of the model, so every stem is a run of the model. Two rules
keep the rest out of the verdict:

- `"p-unreachable"` is reported for a state only when it reaches no goal state and no frontier
  state. All the states it reaches are then fully explored, so it reaches the same states without
  the cap, and none is a goal state.
- `"fair-cycle"` is reported only for a loop of fully explored states. Fairness asks which actions
  each state of the loop enables and which are taken inside the loop. Both are read from the edges
  of the states of the loop, and those edges are complete.

With `canonicalize`, both rules apply to the reduced graph. The second exploration of a loop reads
the moves from the model, not from the graph.

`check_ltl` uses the same rules for the forms it passes to `check_liveness`. Its general engine
adds a stutter step only to a fully explored state with no move. A state at the cut gets none, so
each step of a counterexample is a move of the model or the stutter of a real dead end. With
fairness, the general engine reads the guards of the actions, which are exact at every state.

## Why the verdict is the same

Names: the model has states, named actions and a group G of symmetries. Each symmetry `p` maps
states to states and action names to action names, with `p(a(s)) = (p·a)(p(s))`, and `a` is
enabled at `s` exactly when `p·a` is enabled at `p(s)` (condition 1). The reduced graph has one
state per symmetry class. Its edge from `r` under action `a` goes to `canonicalize(a(r))`.

Reachability. `canonicalize` maps each run of the model to a path of the reduced graph, step
by step. Each path of the reduced graph is the image of a run from any state of the first class
(apply `p·a` where the path applies `a`). `goal` and `leadsto_from` are constant on a class
(condition 2). So the set of non-goal states a violating run can stay in, and the set of states
that cannot reach the goal, are unions of classes, and the reduced graph has exactly their
classes. This settles `p-unreachable`, and all of it when there is no fair action.

Loops. Take a strongly connected component `C` of non-goal states of the reduced graph, and
the set `Ĉ` of all model states whose canonical form is in `C`.

- Every loop of non-goal states of the model maps to a closed path of the reduced graph. So it
  lies inside `Ĉ` for one `C`.
- Inside `Ĉ`, if `s` reaches `t` then `t` reaches `s`. Proof: `C` is strongly connected, so `t`
  reaches some `p(s)` in the class of `s`. Apply `p` to that path again and again:
  `s → p(s) → p²(s) → …`. G is finite, so some power of `p` is the identity and the path returns
  to `s`.
- So `Ĉ` splits into strongly connected components of the model with no edge between them. Take
  the one that holds a state `r` of `C` and call it `D`. For any other state `p(r)` of the class,
  its component is `p(D)`. Every component of `Ĉ` holds a state of the class of `r`, so every
  component is `p(D)` for some `p`.

Fairness. `p` maps a loop of `D` to a loop of `p(D)`, and action `a` on the first to `p·a` on
the second. `a` is taken, enabled or disabled along the first loop exactly when `p·a` is along the
second. `fair` and `fair_strong` are closed under `p` (condition 3). So the first loop is fair
exactly when the second is: `D` holds a fair loop exactly when `p(D)` does.

The algorithm. For each `C`, `check_liveness` builds `D` from the model itself: it starts at a
state of `C` and applies the actions without `canonicalize`, keeping the states whose canonical
form is in `C`. It runs the usual fair-loop search on `D`, with the real action names and the real
enabled sets. By the three steps above, the model has a fair loop of non-goal states exactly when
some `D` has one. Weak and strong fairness need no separate argument, because the search on `D`
is the one used without `canonicalize`.

The three forms. `<>P`, `[]<>P` (`everywhere=True`) and `[](Q -> <>P)` (`leadsto_from=Q`)
differ only in the set of non-goal states a violating run can stay in. Each set is a union of
classes, so the argument is the same.

The counterexample. The path of the reduced graph to `C` is replayed on the model from an
initial state: at each step the check takes an action that leads into the next class, the same
name when that works. The replay ends at a state `p(r)`. The check then builds `p(D)` from that
state and takes the fair loop there. So `stem` and `cycle` are a run of the model. With
`leadsto_from`, `stem` starts at a trigger state that the model reaches, as without `canonicalize`.

## Why the reduced graph alone is not enough

A loop of the reduced graph can swap two nodes. Two workers pass a token. `Work0` needs the token
at worker 0 and `Work1` needs it at worker 1. In the model the token alternates, so neither action
is enabled all the time, and weak fairness forces neither. In the reduced graph both states are
one state, where "the work action" is always enabled and never taken. The reduced graph says the
property holds. It does not. `tests/test_liveness_symmetry.py` has this model.

## The design, and what was rejected

Chosen: reduce reachability and the component search, and decide fairness on one real component
per reduced component. It needs no change to the meaning of `fair`, and a failed verdict comes with
a run of the model.

Rejected:

- Run the fair-loop search on the reduced graph. Wrong verdicts, as in the token example.
- Fairness over a group of actions (`fair=["Repair*"]` meaning "some repair is eventually
  taken"). It is exact on the reduced graph, but it is a different assumption. With faults that
  repeat, the scheduler can repair node 1 forever and starve node 0, and the property fails where
  per-action fairness proves it. Weak fairness of a group and of each member do not imply each
  other.
- Track the permutation on every edge of the reduced graph (Emerson and Sistla, 1997). Exact
  and smaller in the worst case, but the model would have to state its symmetry group as explicit
  permutations of states and action names. `canonical_by_sorting` has no such group in hand.
- Trust the caller for condition 3. A fair set with one node of a family gives a wrong
  "holds", and on a small instance no state of the reduced graph enables the other nodes' action,
  so a check on the states seen does not find it. That is why fair actions need a `Canonicalizer`
  with `swaps`.

`key=` of `check` is not taken: `check_liveness` builds a graph keyed by the states, so states
must be hashable.
