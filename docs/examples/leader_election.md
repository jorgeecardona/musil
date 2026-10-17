# Leader election — quorum, split brain, and the split-vote livelock

**What this teaches:** why a *quorum* (majority) prevents two leaders, and why electing a leader is a *liveness* problem that fairness alone can't solve. This is the core mechanism of Raft/Paxos.

## The model

A cluster of nodes (default 3) must agree on one leader. The rules, captured directly in the model:

- a node starts an election by bumping its **term** (an ever-increasing round number) and voting for itself;
- every node grants at most one vote per term;
- a candidate that collects `threshold` votes in its term becomes leader.

`threshold = majority` is a quorum; `threshold = 1` is "self-appoint."

## 1. No quorum → split brain

If one vote (your own) is enough to win, two nodes elected in the same term both become leader:

```
SPLIT BRAIN — invariant 'one-leader-per-term' violated:
  → campaign:0 / win:0   node 0 is leader in term 1 (1 vote)
  → campaign:1 / win:1   node 1 is leader in term 1 (1 vote)  ← two leaders, same term
```

## 2. Quorum → safe

Require a majority and it can't happen: each node votes once per term, so two candidates can't both reach a majority in the same term. `check` is clean — at most one leader per term, the *election-safety* property. (Two leaders in *different* terms is fine: a stale, old-term leader is rejected by followers.)

```
at most one leader per term: OK (681 states)
```

## 3. Liveness — and why it fails

"A leader is *eventually* elected" is false in general:

```
eventually a leader: FAILS — SPLIT-VOTE LIVELOCK: all campaign at once, no majority, repeat
```

Every node can campaign at the same time, split the vote three ways (no one gets a majority), time out, and repeat forever. This is the **split-vote livelock**, and it is why production Raft adds randomized election timeouts: they make it likely that one node campaigns alone. That assumption has to be added — fairness alone does not provide it. musil shows the livelock as a lasso, which makes the need for the assumption concrete.

## Summary

Quorum gives you safety (never two leaders) for free. Liveness is harder and needs more than a fair scheduler: it needs the randomization that breaks symmetric ties. The example shows both properties in one model.

Run it: `python examples/leader_election.py`
