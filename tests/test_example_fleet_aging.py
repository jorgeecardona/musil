"""The fleet-aging chapter must keep telling its story: independent deaths under a disruption budget
pass, the same fleet with one correlated fault loses every node, and the jittered design makes that
fault unreachable. Run as a subprocess so it stays the real example a reader would run."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "fleet_aging.py"


def test_example_runs_and_reports_the_finding() -> None:
    proc = subprocess.run([sys.executable, str(_EXAMPLE)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "FALSE ASSURANCE" in out  # independent deaths under the budget: green, and unsafe
    assert "FLEET-WIDE OUTAGE" in out  # the correlated fault reaches what they cannot
    assert "cohort:fleet:fail" in out  # the counterexample names the one atomic step
    assert "STAGGER HOLDS" in out  # jittered: green, with the fault reported dead
