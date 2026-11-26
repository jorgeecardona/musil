"""Zenoh publish/subscribe: congestion control ``Drop`` against ``Block``.

A node forwards each message to its subscribers one after another, through one queue per link.
``Drop`` (the default for publications) discards the message for a full link and moves on.
``Block`` waits for room. If the link stays full (5 s by default), Zenoh closes the transport to
that peer.

So ``Drop`` loses messages and never blocks. ``Block`` delivers every message to a subscriber that
stays connected, but one stalled subscriber delays the others until it is disconnected.

Read from the Zenoh 1.10.2 source and configuration, not measured. The sequential forwarding is a
reading of the routing loop, not a documented promise.

Assumptions: a link keeps order, only a stalled subscriber stays full long enough to be closed,
and a stalled subscriber does not recover. Not modeled: late subscribers, several hops, priorities,
and the history and recovery of ``zenoh-ext``.

Run: python examples/messaging_zenoh_pub_sub.py
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from musil import Action, Invariant, Model, check

MESSAGES = 3
QUEUE_SIZE = 1
SUBSCRIBERS = 2
SLOW = 0  # the subscriber that may stall; the node forwards to it first

type CongestionControl = Literal["drop", "block"]


@dataclass(frozen=True)
class Link:
    connected: bool = True
    stalled: bool = False
    queue: tuple[int, ...] = ()
    received: tuple[int, ...] = ()


@dataclass(frozen=True)
class Node:
    """``cursor`` is the link the current message goes to next, or None between messages."""

    published: int = 0
    cursor: int | None = None
    links: tuple[Link, ...] = (Link(),) * SUBSCRIBERS


def _put(s: Node, i: int, link: Link) -> Node:
    return replace(s, links=(*s.links[:i], link, *s.links[i + 1 :]))


def _full(link: Link) -> bool:
    return len(link.queue) >= QUEUE_SIZE


def blocked(s: Node) -> bool:
    """True when ``Block`` holds the current message at a full link."""
    return s.cursor is not None and s.links[s.cursor].connected and _full(s.links[s.cursor])


def _forward(s: Node, i: int) -> Node:
    link = s.links[i]
    if link.connected and not _full(link):
        s = _put(s, i, replace(link, queue=(*link.queue, s.published)))
    following = i + 1 if i + 1 < SUBSCRIBERS else None
    return replace(s, cursor=following)


def _link_actions(i: int, control: CongestionControl) -> list[Action[Node]]:
    def can_forward(s: Node) -> bool:
        if s.cursor != i:
            return False
        return control == "drop" or not blocked(s)

    def can_receive(s: Node) -> bool:
        link = s.links[i]
        return link.connected and not link.stalled and bool(link.queue)

    def receive(s: Node) -> Node:
        link = s.links[i]
        after = replace(link, queue=link.queue[1:], received=(*link.received, link.queue[0]))
        return _put(s, i, after)

    return [
        Action(f"forward_{i}", can_forward, lambda s: _forward(s, i), fair="weak"),
        Action(f"receive_{i}", can_receive, receive, fair="weak"),
    ]


def _every_message(s: Node) -> bool:
    if s.cursor is not None:
        return True
    expected = tuple(range(1, s.published + 1))
    return all(x.received + x.queue == expected for x in s.links if x.connected)


def zenoh_model(control: CongestionControl, *, expect_all: bool = False) -> Model[Node]:
    """``expect_all`` requires that each connected subscriber gets every message."""
    actions: list[Action[Node]] = [
        Action(
            "publish",
            lambda s: s.cursor is None and s.published < MESSAGES,
            lambda s: replace(s, published=s.published + 1, cursor=0),
            fair="weak",
        ),
        Action(
            "stall",
            lambda s: not s.links[SLOW].stalled,
            lambda s: _put(s, SLOW, replace(s.links[SLOW], stalled=True)),
        ),
    ]
    for i in range(SUBSCRIBERS):
        actions += _link_actions(i, control)
    if control == "block":
        actions.append(
            Action(
                "close_transport",
                lambda s: blocked(s) and s.cursor == SLOW and s.links[SLOW].stalled,
                lambda s: _put(s, SLOW, Link(connected=False, received=s.links[SLOW].received)),
                fair="weak",
            )
        )
    invariants: dict[str, Invariant[Node]] = {}
    if expect_all:
        invariants["connected-get-every-message"] = _every_message
    return Model(
        init=Node(),
        actions=actions,
        invariants=invariants,
        terminal=lambda s: (
            s.published == MESSAGES
            and s.cursor is None
            and all(not x.queue or x.stalled for x in s.links)
        ),
    )


def main() -> int:
    controls: tuple[CongestionControl, ...] = ("drop", "block")
    for control in controls:
        print(f"=== {control}: every connected subscriber gets every message ===")
        print(check(zenoh_model(control, expect_all=True)))
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
