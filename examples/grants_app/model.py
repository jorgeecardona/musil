"""The statuses of one grant and the actions that change them."""

from __future__ import annotations

from musil import Action, Model


def _move(name: str, source: str, target: str) -> Action[str]:
    return Action(name, lambda s: s == source, lambda _s: target)


MODEL: Model[str] = Model(
    init="requested",
    actions=[
        _move("grant", "requested", "granted"),
        _move("deny", "requested", "denied"),
        _move("revoke", "granted", "revoked"),
    ],
    terminal=lambda s: s in ("denied", "revoked"),
)
