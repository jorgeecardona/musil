"""ZeroMQ PUSH/PULL, and a queue with acknowledgements to compare.

PUSH hands tasks round-robin to connected workers at once, so tasks wait in a queue per worker. At
the high-water mark of every worker, send blocks: PUSH does not discard. There is no
acknowledgement, so a crash loses every task queued at that worker.

``ack_queue_model`` is not PUSH/PULL. It is a broker that keeps each task until a worker confirms
it and gives it out again after a timeout. No task is lost, but a task can run twice, even with no
crash, when the timeout fires on a slow worker.

Run: python examples/messaging_push_pull.py
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from musil import Action, Invariant, Model, check

WORKERS = 2

# PUSH/PULL
PUSH_TASKS = 5
HIGH_WATER_MARK = 2

# queue with acknowledgements
ACK_TASKS = 2
EARLY_TIMEOUTS = 1  # timeouts that fire while the worker is still up


@dataclass(frozen=True)
class Puller:
    up: bool = True
    queue: tuple[int, ...] = ()


@dataclass(frozen=True)
class Push:
    sent: int = 0
    turn: int = 0  # the worker round-robin tries first
    workers: tuple[Puller, ...] = (Puller(),) * WORKERS
    done: frozenset[int] = frozenset()


def _target(s: Push) -> int | None:
    for step in range(WORKERS):
        i = (s.turn + step) % WORKERS
        if s.workers[i].up and len(s.workers[i].queue) < HIGH_WATER_MARK:
            return i
    return None


def _set_puller(s: Push, i: int, puller: Puller) -> Push:
    return replace(s, workers=(*s.workers[:i], puller, *s.workers[i + 1 :]))


def _send(s: Push) -> Push:
    i = _target(s)
    assert i is not None
    after = _set_puller(s, i, replace(s.workers[i], queue=(*s.workers[i].queue, s.sent)))
    return replace(after, sent=s.sent + 1, turn=(i + 1) % WORKERS)


def _run(s: Push, i: int) -> Push:
    task, rest = s.workers[i].queue[0], s.workers[i].queue[1:]
    return replace(_set_puller(s, i, replace(s.workers[i], queue=rest)), done=s.done | {task})


def send_blocked(s: Push) -> bool:
    """True when a task waits to be sent and no worker can take it."""
    return s.sent < PUSH_TASKS and _target(s) is None


def lost_tasks(s: Push) -> frozenset[int]:
    queued = {t for w in s.workers for t in w.queue}
    return frozenset(range(s.sent)) - s.done - queued


def push_pull_model(*, crashes: int = 1) -> Model[Push]:
    actions: list[Action[Push]] = [
        Action("send", lambda s: s.sent < PUSH_TASKS and _target(s) is not None, _send)
    ]
    for i in range(WORKERS):
        actions += [
            Action(
                f"W{i}_run",
                lambda s, i=i: s.workers[i].up and bool(s.workers[i].queue),
                lambda s, i=i: _run(s, i),
            ),
            Action(
                f"W{i}_crash",
                lambda s, i=i: s.workers[i].up and sum(not w.up for w in s.workers) < crashes,
                lambda s, i=i: _set_puller(s, i, Puller(up=False)),
            ),
        ]
    return Model(
        init=Push(),
        actions=actions,
        invariants={"no-task-lost": lambda s: not lost_tasks(s)},
        terminal=lambda s: s.sent == PUSH_TASKS and all(not w.queue for w in s.workers),
    )


@dataclass(frozen=True)
class Consumer:
    up: bool = True
    task: int | None = None
    worked: bool = False  # the held task has run but is not acknowledged yet


@dataclass(frozen=True)
class Broker:
    """``queue`` holds tasks to give out. ``runs[t]`` counts how often task ``t`` ran."""

    queue: tuple[int, ...] = tuple(range(ACK_TASKS))
    workers: tuple[Consumer, ...] = (Consumer(),) * WORKERS
    acked: frozenset[int] = frozenset()
    runs: tuple[int, ...] = (0,) * ACK_TASKS
    early_timeouts: int = 0


def _set_consumer(s: Broker, i: int, consumer: Consumer) -> Broker:
    return replace(s, workers=(*s.workers[:i], consumer, *s.workers[i + 1 :]))


def _take(s: Broker, i: int) -> Broker:
    return replace(_set_consumer(s, i, Consumer(task=s.queue[0])), queue=s.queue[1:])


def _work(s: Broker, i: int) -> Broker:
    task = s.workers[i].task
    assert task is not None
    runs = (*s.runs[:task], s.runs[task] + 1, *s.runs[task + 1 :])
    return replace(_set_consumer(s, i, replace(s.workers[i], worked=True)), runs=runs)


def _ack(s: Broker, i: int) -> Broker:
    task = s.workers[i].task
    assert task is not None
    queue = tuple(t for t in s.queue if t != task)
    return replace(_set_consumer(s, i, Consumer()), acked=s.acked | {task}, queue=queue)


def _can_time_out(s: Broker, i: int) -> bool:
    worker = s.workers[i]
    if worker.task is None or worker.task in s.queue or worker.task in s.acked:
        return False
    return not worker.up or s.early_timeouts < EARLY_TIMEOUTS


def _time_out(s: Broker, i: int) -> Broker:
    worker = s.workers[i]
    assert worker.task is not None
    queue = (*s.queue, worker.task)
    if worker.up:  # slow, not dead: it keeps working on the task
        return replace(s, queue=queue, early_timeouts=s.early_timeouts + 1)
    return replace(_set_consumer(s, i, Consumer(up=False)), queue=queue)


def _kept(s: Broker) -> bool:
    held = {w.task for w in s.workers}
    return all(t in s.acked or t in s.queue or t in held for t in range(ACK_TASKS))


def _at_most_once(s: Broker) -> bool:
    return all(n <= 1 for n in s.runs)


def ack_queue_model(*, crashes: int = 1, exactly_once: bool = False) -> Model[Broker]:
    """``exactly_once`` also requires that no task runs twice."""
    actions: list[Action[Broker]] = []
    for i in range(WORKERS):
        actions += [
            Action(
                f"W{i}_take",
                lambda s, i=i: bool(s.queue) and s.workers[i].up and s.workers[i].task is None,
                lambda s, i=i: _take(s, i),
                fair="weak",
            ),
            Action(
                f"W{i}_work",
                lambda s, i=i: (
                    s.workers[i].up and s.workers[i].task is not None and not s.workers[i].worked
                ),
                lambda s, i=i: _work(s, i),
                fair="weak",
            ),
            Action(
                f"W{i}_ack",
                lambda s, i=i: s.workers[i].up and s.workers[i].worked,
                lambda s, i=i: _ack(s, i),
                fair="weak",
            ),
            Action(
                f"W{i}_timeout",
                lambda s, i=i: _can_time_out(s, i),
                lambda s, i=i: _time_out(s, i),
                fair="weak",
            ),
            Action(
                f"W{i}_crash",
                lambda s, i=i: s.workers[i].up and sum(not w.up for w in s.workers) < crashes,
                lambda s, i=i: _set_consumer(s, i, replace(s.workers[i], up=False)),
            ),
        ]
    invariants: dict[str, Invariant[Broker]] = {"no-task-lost": _kept}
    if exactly_once:
        invariants["at-most-once"] = _at_most_once
    return Model(
        init=Broker(),
        actions=actions,
        invariants=invariants,
        terminal=lambda s: len(s.acked) == ACK_TASKS,
    )


def main() -> int:
    print("=== PUSH/PULL with a worker crash ===")
    print(check(push_pull_model()))

    print("\n=== queue with acknowledgements: nothing lost ===")
    print(check(ack_queue_model()))

    print("\n=== the same with no crash, expecting each task to run once ===")
    print(check(ack_queue_model(crashes=0, exactly_once=True)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
