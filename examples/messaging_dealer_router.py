"""ZeroMQ DEALER/ROUTER: no alternation, so matching and timeouts are the caller's job.

DEALER sends without waiting. The ROUTER side answers requests in any order, or not at all. A
caller that credits each reply to its oldest pending request gets wrong answers. A request id in
the message fixes that. A skipped reply stays pending until the caller's own timeout.

Not modeled: ROUTER discards a reply for a peer that is gone.

Run: python examples/messaging_dealer_router.py
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from musil import Action, Invariant, Model, check

REQUESTS = 2


@dataclass(frozen=True)
class Match:
    request: int  # the request the caller credited
    reply_to: int  # the request the reply was produced for


@dataclass(frozen=True)
class DealerRouter:
    sent: int = 0
    pending: tuple[int, ...] = ()  # unanswered requests at the DEALER, in send order
    inbox: frozenset[int] = frozenset()  # requests at the ROUTER
    wire: tuple[int, ...] = ()  # replies, each named by the request that produced it
    matches: tuple[Match, ...] = ()


def _send(s: DealerRouter) -> DealerRouter:
    return replace(s, sent=s.sent + 1, pending=(*s.pending, s.sent), inbox=s.inbox | {s.sent})


def _receive(s: DealerRouter, *, request_id: bool) -> DealerRouter:
    reply, wire = s.wire[0], s.wire[1:]
    waiting = reply in s.pending if request_id else bool(s.pending)
    if not waiting:  # late reply: the caller already gave up
        return replace(s, wire=wire)
    request = reply if request_id else s.pending[0]
    pending = tuple(p for p in s.pending if p != request)
    return replace(s, wire=wire, pending=pending, matches=(*s.matches, Match(request, reply)))


def _right_answer(s: DealerRouter) -> bool:
    return all(m.request == m.reply_to for m in s.matches)


def _router_actions(i: int) -> list[Action[DealerRouter]]:
    """The ROUTER side answers request ``i``, or drops it without a reply."""

    def waiting(s: DealerRouter) -> bool:
        return i in s.inbox

    def reply(s: DealerRouter) -> DealerRouter:
        return replace(s, inbox=s.inbox - {i}, wire=(*s.wire, i))

    def skip(s: DealerRouter) -> DealerRouter:
        return replace(s, inbox=s.inbox - {i})

    return [Action(f"reply_{i}", waiting, reply), Action(f"skip_{i}", waiting, skip)]


def _timeout_action(i: int) -> Action[DealerRouter]:
    def apply(s: DealerRouter) -> DealerRouter:
        return replace(s, pending=tuple(p for p in s.pending if p != i))

    return Action(f"timeout_{i}", lambda s: i in s.pending, apply)


def dealer_router_model(*, request_id: bool, timeout: bool = True) -> Model[DealerRouter]:
    actions: list[Action[DealerRouter]] = [
        Action("send", lambda s: s.sent < REQUESTS, _send),
        Action(
            "receive",
            lambda s: bool(s.wire),
            lambda s: _receive(s, request_id=request_id),
        ),
    ]
    for i in range(REQUESTS):
        actions += _router_actions(i)
        if timeout:
            actions.append(_timeout_action(i))
    invariants: dict[str, Invariant[DealerRouter]] = {"reply-matches-request": _right_answer}
    return Model(
        init=DealerRouter(),
        actions=actions,
        invariants=invariants,
        terminal=lambda s: s.sent == REQUESTS and not s.pending,
    )


def main() -> int:
    print("=== replies credited to the oldest pending request ===")
    print(check(dealer_router_model(request_id=False)))

    print("\n=== replies matched by request id ===")
    print(check(dealer_router_model(request_id=True)))

    print("\n=== request id, no timeout: a skipped reply stays pending ===")
    print(check(dealer_router_model(request_id=True, timeout=False)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
