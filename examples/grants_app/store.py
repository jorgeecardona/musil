"""The only module that writes the ``grants`` table."""

from __future__ import annotations

import sqlite3


def create(path: str) -> None:
    """Make the table with one grant in the status ``requested``."""
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE grants(status TEXT NOT NULL)")
        db.execute("INSERT INTO grants VALUES ('requested')")


class GrantStore:
    """``musil.machine.Store`` for the grant in the database at ``path``."""

    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path, isolation_level=None, timeout=30)

    def load(self) -> str:
        """The status of the grant."""
        return str(self._db.execute("SELECT status FROM grants").fetchone()[0])

    def compare_and_set(self, expected: str, new: str) -> bool:
        """Write ``new`` in one statement, only if the status is still ``expected``."""
        sql = "UPDATE grants SET status=? WHERE status=?"
        return self._db.execute(sql, (new, expected)).rowcount == 1
