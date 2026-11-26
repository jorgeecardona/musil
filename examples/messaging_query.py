"""Zenoh-style query: zero or more replies from zero or more queryables.

Each queryable sends any number of replies, from zero up, then closes the query. The caller ends on
"final" when every queryable has closed. A timeout covers a queryable that never closes and a link
that loses the final marker. Without the timeout, either one leaves the query open forever.

Assumptions, not measured against a running Zenoh: a query with no matching queryable ends at once,
and closing the query is what sends the final marker. The lossy link is pessimistic: it can lose
one reply and still deliver the final marker.

Run: python examples/messaging_query.py
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from musil import Action, Invariant, Model, check, check_liveness

QUERYABLES = 2
MAX_REPLIES = 2
FINAL = "final"
REPLY = "reply"


@dataclass(frozen=True)
class Source:
    """One queryable and its ordered link to the caller."""

    handler: Literal["waiting", "handling", "closed", "hung"] = "waiting"
    sent: int = 0
    wire: tuple[str, ...] = ()
    received: int = 0
    final: bool = False


@dataclass(frozen=True)
class Query:
    sources: tuple[Source, ...]
    ended: Literal["final", "timeout"] | None = None


def _put(s: Query, i: int, source: Source) -> Query:
    return replace(s, sources=(*s.sources[:i], source, *s.sources[i + 1 :]))


def _deliver(s: Query, i: int) -> Query:
    source = s.sources[i]
    head, rest = source.wire[0], source.wire[1:]
    if s.ended is not None:  # late messages of a finished query are discarded
        return _put(s, i, replace(source, wire=rest))
    if head == REPLY:
        return _put(s, i, replace(source, wire=rest, received=source.received + 1))
    after = _put(s, i, replace(source, wire=rest, final=True))
    done = all(x.final for x in after.sources)
    return replace(after, ended="final") if done else after


def _source_actions(i: int, *, hang: bool, lossy: bool) -> list[Action[Query]]:
    def handler(s: Query) -> str:
        return s.sources[i].handler

    actions: list[Action[Query]] = [
        Action(
            f"Q{i}_recv",
            lambda s: handler(s) == "waiting",
            lambda s: _put(s, i, replace(s.sources[i], handler="handling")),
            fair="weak",
        ),
        Action(
            f"Q{i}_reply",
            lambda s: handler(s) == "handling" and s.sources[i].sent < MAX_REPLIES,
            lambda s: _put(
                s,
                i,
                replace(s.sources[i], sent=s.sources[i].sent + 1, wire=(*s.sources[i].wire, REPLY)),
            ),
        ),
        Action(
            f"Q{i}_close",
            lambda s: handler(s) == "handling",
            lambda s: _put(
                s, i, replace(s.sources[i], handler="closed", wire=(*s.sources[i].wire, FINAL))
            ),
            fair="weak",
        ),
        Action(
            f"Q{i}_deliver",
            lambda s: bool(s.sources[i].wire),
            lambda s: _deliver(s, i),
            fair="weak",
        ),
    ]
    if hang:  # the handler stops and never closes the query
        actions.append(
            Action(
                f"Q{i}_hang",
                lambda s: handler(s) == "handling",
                lambda s: _put(s, i, replace(s.sources[i], handler="hung")),
            )
        )
    if lossy:
        actions.append(
            Action(
                f"Q{i}_drop",
                lambda s: bool(s.sources[i].wire),
                lambda s: _put(s, i, replace(s.sources[i], wire=s.sources[i].wire[1:])),
            )
        )
    return actions


def _final_means_all_closed(s: Query) -> bool:
    return s.ended != "final" or all(x.handler == "closed" for x in s.sources)


def _final_means_all_received(s: Query) -> bool:
    return s.ended != "final" or all(x.received == x.sent for x in s.sources)


def query_model(
    *,
    queryables: int = QUERYABLES,
    timeout: bool = True,
    hang: bool = True,
    lossy: bool = True,
    expect_all: bool = False,
) -> Model[Query]:
    """``expect_all`` requires that "final" implies every reply arrived."""
    actions: list[Action[Query]] = []
    for i in range(queryables):
        actions += _source_actions(i, hang=hang, lossy=lossy)
    if timeout:
        actions.append(
            Action(
                "timeout",
                lambda s: s.ended is None,
                lambda s: replace(s, ended="timeout"),
                fair="weak",
            )
        )
    invariants: dict[str, Invariant[Query]] = {"final-means-all-closed": _final_means_all_closed}
    if expect_all:
        invariants["final-means-all-received"] = _final_means_all_received
    init = Query(sources=(Source(),) * queryables, ended=None if queryables else "final")
    return Model(
        init=init,
        actions=actions,
        invariants=invariants,
        terminal=lambda s: s.ended is not None,
    )


def query_ends(model: Model[Query]) -> bool:
    """True when every run ends the caller's query."""
    return check_liveness(
        model, goal=lambda s: s.ended is not None, goal_name="the caller's query ends"
    ).ok


def main() -> int:
    print("=== query with a timeout, hanging handlers and a lossy link ===")
    print(check(query_model()))
    print(f"ends: {query_ends(query_model())}")

    print("\n=== no timeout ===")
    for hang, lossy in ((False, False), (True, False), (False, True)):
        ends = query_ends(query_model(timeout=False, hang=hang, lossy=lossy))
        print(f"hang={hang!s:5} lossy={lossy!s:5} ends: {ends}")

    print("\n=== lossy link, expecting every reply before final ===")
    print(check(query_model(queryables=1, expect_all=True)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
