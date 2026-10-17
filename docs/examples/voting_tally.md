# Vote tallying — the integrity a checker can prove, and the secrecy it can't

**What this teaches:** where model checking helps with "secure voting" and where it fundamentally doesn't. The boundary is worth knowing before choosing a tool.

## Two kinds of property

"Secure voting" bundles two different things:

- **Integrity** — every eligible voter votes at most once, every cast ballot is counted exactly once, the announced tally equals the ballots cast. This is a *state machine*, and a careless concurrent tally can drop or double-count a vote. musil checks this.
- **Secrecy** — no one can tell how you voted; no one can coerce you. This is about what an *observer can infer*, which needs cryptography, not state enumeration. musil cannot check this — it has no notion of secrecy, and the example states that limitation explicitly.

## 1. A racy tally loses a vote

Count each ballot as read-then-write — read the running total, then write total + 1 — and two concurrent counts that both read the same total before either writes lose a vote (the classic lost update):

```
VOTE LOST — invariant 'tally-matches-counted' violated (a counted ballot vanished):
  → read:0   (reads total 0)
  → read:1   (reads total 0)
  → write:0  (total = 1)
  → write:1  (total = 1)   ← two ballots counted, total says 1
```

## 2. An atomic tally is correct

Count each ballot in one indivisible step and the invariants hold over the whole state space: only eligible voters vote, each at most once, the total always equals the ballots counted, and the final tally equals the ballots cast.

```
eligible-only, tally matches, no overcount: OK (27 states)
```

## Summary

The countable parts of election integrity (at-most-once, exactly-once, tally-equals-ballots) are a clean model-checking target, and the bug — a dropped vote under concurrent counting — is the same lost-update race that affects shared counters everywhere. Ballot secrecy is a different kind of property; reaching for a model checker there is a category error. Knowing which kind of property you are dealing with tells you whether a model checker applies.

Run it: `python examples/voting_tally.py`
