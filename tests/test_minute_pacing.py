"""QWEN-050: minute-pacing regression tests (pinned clock / explicit now).

Pins hour_pace_allowance behavior uncovered by QWEN-037 flake hunt.
"""
from datetime import datetime, timezone

import app.clock as clock
from app.ses import hour_pace_allowance


UTC = timezone.utc


def test_hour_pace_allowance_at_representative_offsets():
    budget = 500
    cases = [
        (datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC), 1),    # top of hour clamps to min 1
        (datetime(2026, 6, 15, 12, 0, 30, tzinfo=UTC), 4),   # 0.5 min elapsed
        (datetime(2026, 6, 15, 12, 1, 0, tzinfo=UTC), 8),    # 1 min
        (datetime(2026, 6, 15, 12, 15, 0, tzinfo=UTC), 125), # quarter hour
        (datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC), 250), # half hour
        (datetime(2026, 6, 15, 12, 45, 0, tzinfo=UTC), 375), # three-quarter hour
        (datetime(2026, 6, 15, 12, 59, 59, tzinfo=UTC), 499),# last second of hour
    ]
    for now, expected in cases:
        assert hour_pace_allowance(budget, now=now) == expected, (now, expected)


def test_hour_pace_allowance_monotonic_non_decreasing_within_hour():
    budget = 500
    values = []
    for minute in range(60):
        for second in (0, 30):
            now = datetime(2026, 6, 15, 12, minute, second, tzinfo=UTC)
            values.append(hour_pace_allowance(budget, now=now))
    assert values == sorted(values)
    assert all(b >= 1 for b in values)


def test_hour_pace_allowance_never_negative_and_never_exceeds_cap():
    budgets = [0, 1, 2, 10, 59, 60, 61, 500]
    for budget in budgets:
        for minute in range(60):
            for second in (0, 1, 59):
                now = datetime(2026, 6, 15, 12, minute, second, tzinfo=UTC)
                v = hour_pace_allowance(budget, now=now)
                assert v >= 0
                assert v >= 1  # function clamps minimum to 1
                assert v <= max(1, budget)


def test_hour_pace_allowance_hour_rollover_boundary():
    budget = 500
    end_of_hour = datetime(2026, 6, 15, 12, 59, 59, tzinfo=UTC)
    start_next_hour = datetime(2026, 6, 15, 13, 0, 0, tzinfo=UTC)
    assert hour_pace_allowance(budget, now=end_of_hour) == 499
    # Rollover resets to minute-0 allowance for the new hour (caller counts sent_this_hour per hour).
    assert hour_pace_allowance(budget, now=start_next_hour) == 1


def test_hour_pace_allowance_uses_clock_override_when_now_omitted(monkeypatch):
    budget = 500
    try:
        clock.clock_override = datetime(2026, 6, 15, 12, 0, 5, tzinfo=UTC)
        assert hour_pace_allowance(budget) == 1
        clock.clock_override = datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)
        assert hour_pace_allowance(budget) == 250
    finally:
        clock.clock_override = None
