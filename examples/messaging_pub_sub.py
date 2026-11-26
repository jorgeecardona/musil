"""ZeroMQ PUB/SUB: what a PUB socket does not promise.

PUB does not wait for subscribers. A message published before the subscription arrives is lost. At
the high-water mark of a subscriber, PUB drops the messages for that subscriber.

So "the subscriber receives every message" fails for two separate reasons, and the subscriber can
see a gap between two messages. What it does receive stays in publish order.

Run: python examples/messaging_pub_sub.py
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from musil import Action, Invariant, Model, check

MESSAGES = 3
HIGH_WATER_MARK = 1


@dataclass(frozen=True)
class PubSub:
    """``published`` numbers the messages 1..n. ``queue`` is what PUB holds for the subscriber."""

    published: int = 0
    subscribed: bool = False
    queue: tuple[int, ...] = ()
    received: tuple[int, ...] = ()


def _publish(s: PubSub) -> PubSub:
    n = s.published + 1
    if s.subscribed and len(s.queue) < HIGH_WATER_MARK:
        return replace(s, published=n, queue=(*s.queue, n))
    return replace(s, published=n)  # no subscription, or queue full: dropped


def _in_order(s: PubSub) -> bool:
    return all(a < b for a, b in zip(s.received, s.received[1:], strict=False))


def _got_all(s: PubSub) -> bool:
    done = s.published == MESSAGES and not s.queue
    return not done or len(s.received) == MESSAGES


def has_gap(s: PubSub) -> bool:
    """True when a message is missing between two received ones."""
    return any(b - a > 1 for a, b in zip(s.received, s.received[1:], strict=False))


def pub_sub_model(*, subscribed: bool = False, expect_all: bool = False) -> Model[PubSub]:
    """``subscribed`` starts after the subscription. ``expect_all`` asks for what PUB lacks."""
    invariants: dict[str, Invariant[PubSub]] = {"in-publish-order": _in_order}
    if expect_all:
        invariants["every-message-received"] = _got_all
    return Model(
        init=PubSub(subscribed=subscribed),
        actions=[
            Action("subscribe", lambda s: not s.subscribed, lambda s: replace(s, subscribed=True)),
            Action("publish", lambda s: s.published < MESSAGES, _publish),
            Action(
                "receive",
                lambda s: bool(s.queue),
                lambda s: replace(s, queue=s.queue[1:], received=(*s.received, s.queue[0])),
            ),
        ],
        invariants=invariants,
        terminal=lambda s: s.published == MESSAGES and s.subscribed and not s.queue,
    )


def main() -> int:
    print("=== late subscriber ===")
    print(check(pub_sub_model(expect_all=True)))

    print("\n=== already subscribed: the high-water mark ===")
    print(check(pub_sub_model(subscribed=True, expect_all=True)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
