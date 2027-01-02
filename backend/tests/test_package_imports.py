"""The signal engine also loads as part of the backend package, from the repo root."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("module", ["alerts_engine", "live_ranking"])
def test_it_loads_from_the_repo_root(module):
    """In a process of its own: here backend/ is on the path, which hides a gap."""
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    run = subprocess.run(
        [sys.executable, "-c", f"import backend.{module}"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
