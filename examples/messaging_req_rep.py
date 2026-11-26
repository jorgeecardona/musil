"""ZeroMQ REQ/REP: strict alternation, with a handler that does not reply.

REP must send a reply before it can receive the next request, and REQ must receive that reply
before it can send again. A handler that skips the reply leaves both sides stuck, and musil reports
the deadlock.

Run: python examples/messaging_req_rep.py
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from musil import Action, Model, check

REQUESTS = 2


@dataclass(frozen=True)
class ReqRep:
    """``sent`` and ``answered`` count requests on the REQ side. ``server`` is the REP socket."""

    sent: int = 0
    answered: int = 0
    request: bool = False
    reply: bool = False
    server: Literal["receiving", "must_reply", "skipped"] = "receiving"


def req_rep_model(*, may_skip: bool = True) -> Model[ReqRep]:
    """``may_skip`` lets the handler decide not to reply."""
    actions: list[Action[ReqRep]] = [
        Action(
            "req_send",
            lambda s: s.sent == s.answered and s.sent < REQUESTS,
            lambda s: replace(s, sent=s.sent + 1, request=True),
        ),
        Action(
            "rep_recv",
            lambda s: s.request and s.server == "receiving",
            lambda s: replace(s, request=False, server="must_reply"),
        ),
        Action(
            "rep_send",
            lambda s: s.server == "must_reply",
            lambda s: replace(s, reply=True, server="receiving"),
        ),
        Action(
            "req_recv",
            lambda s: s.reply,
            lambda s: replace(s, reply=False, answered=s.answered + 1),
        ),
    ]
    if may_skip:
        actions.append(
            Action(
                "rep_skip",
                lambda s: s.server == "must_reply",
                lambda s: replace(s, server="skipped"),
            )
        )
    return Model(init=ReqRep(), actions=actions, terminal=lambda s: s.answered == REQUESTS)


def main() -> int:
    print("=== REQ/REP: the handler always replies ===")
    print(check(req_rep_model(may_skip=False)))

    print("\n=== REQ/REP: the handler may skip the reply ===")
    print(check(req_rep_model()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
