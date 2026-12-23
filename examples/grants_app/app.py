"""An application that changes a grant only through the checked actions.

Eight processes try to decide the same grant at the same time. One decision is written.
Then a refused transition raises.

Run: python examples/grants_app/app.py
"""

from __future__ import annotations

import multiprocessing
import tempfile
from pathlib import Path

from model import MODEL
from store import GrantStore, create

from musil import check
from musil.machine import Conflict, Machine, Refused


def decide(path: str, action: str) -> bool:
    """True when this process wrote the decision."""
    try:
        Machine(MODEL, GrantStore(path)).apply(action)
    except (Refused, Conflict):
        return False
    return True


def main() -> None:
    assert check(MODEL).ok
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "grants.db")
        create(path)
        with multiprocessing.Pool(8) as pool:
            written = pool.starmap(decide, [(path, "grant"), (path, "deny")] * 4)
        print(f"decisions written: {sum(written)} of {len(written)}")
        try:
            Machine(MODEL, GrantStore(path)).apply("grant")
        except Refused as refused:
            print(f"refused: {refused}")


if __name__ == "__main__":
    main()
