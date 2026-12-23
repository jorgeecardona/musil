"""The grants example (MU-12): the checked actions are the only way to change the status."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

_APP = Path(__file__).resolve().parent.parent / "examples" / "grants_app"
_WRITE = re.compile(
    r"\b(insert\s+(or\s+\w+\s+)?into|replace\s+into|update|delete\s+from)\s+grants\b", re.I
)


def _writers(folder: Path) -> list[str]:
    """The modules other than ``store.py`` that hold SQL which writes the ``grants`` table."""
    return sorted(
        p.name for p in folder.glob("*.py") if p.name != "store.py" and _WRITE.search(p.read_text())
    )


def test_eight_processes_write_one_decision_and_a_refused_transition_raises() -> None:
    proc = subprocess.run(
        [sys.executable, str(_APP / "app.py")], capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stderr
    assert "decisions written: 1 of 8" in proc.stdout
    assert "refused: grant: not enabled" in proc.stdout


def test_only_the_store_writes_the_state_table() -> None:
    assert _writers(_APP) == []


def test_a_write_added_in_another_module_is_found(tmp_path: Path) -> None:
    (tmp_path / "admin.py").write_text("db.execute(\"UPDATE grants SET status='granted'\")\n")
    assert _writers(tmp_path) == ["admin.py"]
