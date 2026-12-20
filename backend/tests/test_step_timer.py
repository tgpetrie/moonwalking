import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app
from app import _StepTimer


def _fake_clock(monkeypatch, times):
    ticks = iter(times)
    monkeypatch.setattr(app.time, "monotonic", lambda: next(ticks))


def test_slow_cycle_logs_each_step(monkeypatch, caplog):
    monkeypatch.setenv("MW_STEP_TIMING_LOG_S", "2")
    # start, three marks (one too small to print), finish
    _fake_clock(monkeypatch, [0.0, 0.5, 0.51, 30.0, 30.0])
    timer = _StepTimer("snapshot")
    timer.mark("prices")
    timer.mark("tiny")
    timer.mark("board_outcomes")
    with caplog.at_level(logging.INFO):
        total = timer.finish()

    assert total == 30.0
    lines = [r.getMessage() for r in caplog.records if "timing" in r.getMessage()]
    assert lines == ["snapshot timing: total=30.00s prices=0.50s board_outcomes=29.49s"]


def test_fast_cycle_stays_silent(monkeypatch, caplog):
    monkeypatch.setenv("MW_STEP_TIMING_LOG_S", "2")
    _fake_clock(monkeypatch, [0.0, 0.4, 1.0])
    timer = _StepTimer("snapshot")
    timer.mark("prices")
    with caplog.at_level(logging.INFO):
        timer.finish()

    assert not [r for r in caplog.records if "timing" in r.getMessage()]


def test_bad_threshold_falls_back_to_two_seconds(monkeypatch, caplog):
    monkeypatch.setenv("MW_STEP_TIMING_LOG_S", "soon")
    _fake_clock(monkeypatch, [0.0, 3.0, 3.0])
    timer = _StepTimer("snapshot")
    timer.mark("prices")
    with caplog.at_level(logging.INFO):
        timer.finish()

    assert [r for r in caplog.records if "snapshot timing" in r.getMessage()]
