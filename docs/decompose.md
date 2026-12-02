# Decompose a model of independent parts

Use `check_decomposed` when the state is a set of parts that do not interact, and `check` runs out
of states. Three steps:

1. Declare the state fields each action reads and writes, and the fields each invariant reads.
2. Call `check_decomposed(model, footprints)` where you called `check(model)`.
3. Print `decompose(model, footprints)` to see the parts and their sizes.

The verdict is the verdict of `check`. The cost is the sum of the parts, not their product: three
independent settings of three values are 3 + 3 + 3 states, not 27.

## Example

A board has a fan, a lamp and a pump. Each has two settings of three values. Each action sets one
setting. Each invariant reads the two settings of one device.

```python
from dataclasses import dataclass, replace

from musil import Action, Model, check
from musil.decompose import Footprint, FootprintError, Footprints, check_decomposed, decompose


@dataclass(frozen=True)
class Board:
    fan_speed: int = 0
    fan_mode: int = 0
    lamp_level: int = 0
    lamp_colour: int = 0
    pump_rate: int = 0
    pump_mode: int = 0


SETTINGS = ["fan_speed", "fan_mode", "lamp_level", "lamp_colour", "pump_rate", "pump_mode"]

actions: list[Action[Board]] = []
action_footprints: dict[str, Footprint] = {}
for name in SETTINGS:
    for value in range(3):
        actions.append(
            Action(
                f"{name}={value}",
                lambda s, name=name, value=value: getattr(s, name) != value,
                lambda s, name=name, value=value: replace(s, **{name: value}),
            )
        )
        action_footprints[f"{name}={value}"] = Footprint(reads=name, writes=name)

invariants = {
    "fan": lambda s: s.fan_speed + s.fan_mode <= 4,
    "lamp": lambda s: s.lamp_level + s.lamp_colour <= 4,
    "pump": lambda s: s.pump_rate + s.pump_mode <= 4,
}
model = Model(init=Board(), actions=actions, invariants=invariants)

footprints = Footprints(
    actions=action_footprints,
    invariants={
        "fan": ["fan_speed", "fan_mode"],
        "lamp": ["lamp_level", "lamp_colour"],
        "pump": ["pump_rate", "pump_mode"],
    },
)

print(check(model))
print(check_decomposed(model, footprints))
```

```text
OK — 729 states, no violations
OK — 27 states, no violations
```

`decompose` returns the same result in `.result`, with the components:

```python
print(decompose(model, footprints))
```

```text
3 components, 27 states explored (the whole model has 729)
  9 states: fields fan_speed, fan_mode; 6 actions; invariants fan
  9 states: fields lamp_level, lamp_colour; 6 actions; invariants lamp
  9 states: fields pump_rate, pump_mode; 6 actions; invariants pump
```

A broken invariant comes with a run of the whole model. The other devices stay at their initial
values:

```python
invariants["pump"] = lambda s: s.pump_rate + s.pump_mode < 4
print(check_decomposed(model, footprints))
```

```text
INVARIANT VIOLATED: pump
  Init: Board(fan_speed=0, fan_mode=0, lamp_level=0, lamp_colour=0, pump_rate=0, pump_mode=0)
  → pump_rate=2: Board(fan_speed=0, fan_mode=0, lamp_level=0, lamp_colour=0, pump_rate=2, pump_mode=0)
  → pump_mode=2: Board(fan_speed=0, fan_mode=0, lamp_level=0, lamp_colour=0, pump_rate=2, pump_mode=2)
(27 states explored)
```

A footprint that leaves out a field is refused:

```python
wrong = Footprints(
    actions=action_footprints, invariants={**footprints.invariants, "pump": "pump_rate"}
)
check_decomposed(model, wrong)
```

```text
FootprintError: invariant 'pump': the verdict changes with field 'pump_mode', which is not in its
reads. Add 'pump_mode' to the reads of 'pump'.
```

## Declare the footprints

`Footprints` has three parts.

- `actions`: one `Footprint(reads=..., writes=...)` per action name. `reads` are the fields that
  `enabled` and `apply` look at. `writes` are the fields that `apply` may change. A field that is
  incremented is in both.
- `invariants`: the fields each invariant reads, per invariant name.
- `terminal`: the fields `Model.terminal` reads. Optional. See [Deadlock](#deadlock-and-terminal).

A field is a top-level field of the state dataclass. `reads` and `writes` take one name or a
collection of names.

A `Footprint` here is not `Model.footprint`. That one is the cache key of `actions_fn`.

## How the model is split

Two fields are in one component when an action reads or writes both, or an invariant reads both.
The components are the groups that this rule joins. An action belongs to the component of its
fields, and so does an invariant. A field that nothing uses is a component of one state.

Each component is explored alone with `check`'s breadth-first sweep. The fields of the other
components stay at their initial values.

## When it saves nothing

The saving is the product of the component sizes against their sum. There is none when:

- One invariant reads a field of every part ("the total over all devices is at most 12"). All
  fields are then one component. The report says so:

    ```text
    plain check (the footprints join every field)
      729 states: fields fan_speed, fan_mode, lamp_level, lamp_colour, pump_rate, pump_mode; 18 actions; invariants fan, lamp, pump, total
    ```

- One action reads or writes a field of every part (a reset of the whole board, a global clock).
- The parts are the items of one tuple field (`devices: tuple[Device, ...]`). A footprint names
  top-level fields, so that state is one field. Give each part its own fields.
- The parts interact. Then the interleavings matter and `check` is the right tool. For
  interchangeable parts, see [symmetry reduction](liveness-symmetry.md).

## The conditions

The verdict equals the verdict of `check(model)` when all of these hold.

1. The actions are the static list `Model.actions`, with no `actions_fn`, no `canonicalize` and no
   edge invariants.
2. Each action is a pure function of its `reads`: for two states equal on `reads`, `enabled` gives
   the same answer and `apply` writes the same values.
3. Each `apply` changes only the fields in `writes`.
4. Each invariant is a pure function of its `reads`. `terminal` is a pure function of the declared
   `terminal` fields.
5. The initial states are every combination of their per-component parts. One initial state always
   is. `[Pair(0, 0), Pair(1, 1)]` with `x` and `y` in two components is not.

Condition 1 and condition 5 are checked in full. When one fails, plain `check` runs.

## What is checked at run time

Conditions 2 to 4 are checked on the states the run explores. A mismatch raises `FootprintError`
with the action or invariant and the field.

- Condition 3: every step of every component is compared field by field with `writes`.
- Conditions 2 and 4: each action and invariant is evaluated again on a copy of an explored state
  with one field outside its `reads` set to another value that field took in the run. `enabled`,
  the values written and the invariant's verdict must not change. Every such (field, value) pair
  is tried at least once per action and per invariant, and every explored state at least
  `perturbations` times (default 1).
- A counterexample is replayed on the whole model from an initial state. Each step must be
  enabled and give the recorded state. The broken invariant is evaluated on the last state. For a
  deadlock, every action of the model must be disabled there and `terminal` must reject it.

So a reported violation is a violation of the model, whatever the footprints say.

## What is not checked

A passed check rests on conditions 2 and 4, and the run does not prove them. It misses a field
that an action reads when the effect shows:

- only at a state and value that were not tried together, or
- only when two fields change together.

Raise `perturbations` to try more pairs per state. With `perturbations` at or above the number of
field values in the model, every explored state is tried with every single-field change.
`perturbations=0` turns the comparison of `reads` off and trusts them.

Before you trust a large model, run `check` and `check_decomposed` on a small instance of it and
compare `ok` and `kind`.

## Deadlock and terminal

A state of the whole model has no enabled action exactly when every component is at a dead end: a
state where none of the component's actions is enabled. So:

- When one component has no dead end, the model has no deadlock.
- With no `terminal`, any combination of dead ends is a deadlock.
- With `terminal`, it is evaluated on the combinations of dead ends, and only on those. Declare
  `Footprints(terminal=[...])` to combine only the components `terminal` reads. Without it, every
  combination of dead ends of all components is evaluated. That is slower and never wrong. It is
  still far fewer states than the whole model, because only dead ends are combined.

The deadlock trace runs each component to its dead end, one component after the other.

## Which violation is reported

`ok` is the `ok` of `check`. When there is a violation, the trace has the length of the trace
`check` returns: the shortest of all. When two violations are at the same distance, `check`
reports the one its sweep meets first, and `check_decomposed` may report the other. At equal
length it prefers a broken invariant to a deadlock.

## Cost and `max_states`

Each component is explored once, in full. `states_explored` is the sum over the components. The
comparison with `reads` evaluates each action and invariant at least `1 + perturbations` times
per state. The states of every component are kept in memory until the verdict.

`max_states` caps each component, and the number of dead-end combinations given to `terminal`. A
component that stops at the cap with no violation found anywhere gives `ok=False`,
`kind="truncated"` and `truncated=True`, as `check` does. A violation found in a run that hit the
cap is reported: it is replayed on the model, so it is real.

## When plain `check` runs

`decompose` runs `check` and gives the reason in `.fallback` when:

- no footprints are given, or an action or an invariant of the model has none;
- the model has `actions_fn` or edge invariants, or `canonicalize` is passed;
- the states are not instances of one dataclass, or a field has `init=False` or `compare=False`;
- the initial states are not every combination of their per-component parts;
- the footprints join every field into one component.

A name in `Footprints` that the model does not have (an action, an invariant, a field) raises
`ValueError`. It is likely a typo.

## Why the verdict is the same

Names: the components are `C1 .. Ck`. `s|Ci` is the state `s` restricted to the fields of `Ci`.
`Mi` is the model with the fields of `Ci`, the actions of `Ci` and the initial values `s0|Ci`.

Steps. Take an action `a` of `Ci`. Its `reads` and `writes` are inside `Ci`, because the split
puts all fields of one action in one component. By conditions 2 and 3, `a` is enabled at `s`
exactly when it is enabled at `s|Ci` in `Mi`, and `a(s)` is `s` with the fields of `Ci` replaced by
`a(s|Ci)`.

Reachable states. A state `s` is reachable in the model exactly when every `s|Ci` is reachable in
`Mi`.

- From the model to the parts: a run of the model, restricted to `Ci`, is a run of `Mi` with
  the steps of other components removed. Those steps do not change `s|Ci`.
- From the parts to the model: take one run of each `Mi`, from initial values that are an
  initial state together (condition 5). Play the run of `M1`, then the run of `M2`, and so on.
  Each step is enabled, because its guard reads only its own component, which has the values of
  its own run.

Invariants. An invariant with `reads` inside `Ci` gives the same verdict for `s` and for any state
with the same `s|Ci` (condition 4). So it is broken at a reachable state of the model exactly when
it is broken at a reachable state of `Mi`.

Deadlock. By the step rule, no action is enabled at `s` exactly when no action of `Ci` is enabled
at `s|Ci`, for every `i`. The reachable states with no enabled action are the combinations of
reachable dead ends. The model deadlocks when `terminal` rejects one of them.

Trace length. A run to a state that breaks an invariant of `Ci`, restricted to `Ci`, is a run of
`Mi` that is not longer. So the shortest counterexample of `Mi` is the shortest of the model. A run
to a dead end `s` has at least as many steps of `Ci` as the distance of `s|Ci` in `Mi`, for every
`i`, so the shortest is the sum of the distances.

## The design, and what was rejected

Chosen: split the state by declared footprints, compare the declarations with the explored steps,
and replay every counterexample.

Rejected:

- Partial-order reduction inside `check`, with ample sets computed from
  `musil.por.independent(a, b, state)` (the first request of #47). That function tests one state.
  An ample set is sound only when the two actions are independent at every state a run can reach
  before one of them fires, and finding those states is the exploration the reduction was to
  avoid. And partial-order reduction removes orders of the same steps, not states: three
  independent settings of three values have 27 reachable states in any order. See
  `src/musil/REDUCTION_NOTES.md`.
- Trust the footprints. A missing read gives a wrong "holds" and nothing shows it. The test
  suite has a model where `perturbations=0` passes a broken invariant.
- Find the footprints by recording the fields that `enabled` and `apply` access. It needs a proxy
  state, and a helper that reads a field through `dataclasses.astuple` or `==` reads every field.
- Add `reads` and `writes` to `Action`. Code that builds an `Action` from another one
  (`musil.compose`, `musil.faults`) would drop them without a word, and an invariant is a plain
  function with no place for them. One `Footprints` value holds every declaration.
