from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.response_time import first_response_minutes, summarize_threads


def test_answered_basic():
    events = [
        {"direction": "in", "at": "2026-01-01T12:00:00Z"},
        {"direction": "out", "at": "2026-01-01T13:30:00Z"},
    ]
    assert first_response_minutes(events) == 90


def test_unanswered_returns_none():
    events = [{"direction": "in", "at": "2026-01-01T12:00:00Z"}]
    assert first_response_minutes(events) is None


def test_empty_input():
    assert first_response_minutes([]) is None


def test_reply_before_inbound_corruption_ignored():
    # outbound before first inbound does not count; unanswered
    events = [
        {"direction": "out", "at": "2026-01-01T11:00:00Z"},
        {"direction": "in", "at": "2026-01-01T12:00:00Z"},
    ]
    assert first_response_minutes(events) is None


def test_reply_before_and_after_inbound_uses_first_valid_reply():
    events = [
        {"direction": "out", "at": "2026-01-01T11:00:00Z"},
        {"direction": "in", "at": "2026-01-01T12:00:00Z"},
        {"direction": "out", "at": "2026-01-01T12:45:00Z"},
    ]
    assert first_response_minutes(events) == 45


def test_multi_cycle_uses_first_inbound_only():
    events = [
        {"direction": "in", "at": "2026-01-01T12:00:00Z"},
        {"direction": "out", "at": "2026-01-01T12:10:00Z"},
        {"direction": "in", "at": "2026-01-01T13:00:00Z"},
        {"direction": "out", "at": "2026-01-01T13:05:00Z"},
    ]
    assert first_response_minutes(events) == 10


def test_boundary_exactly_at_target():
    events = [
        {"direction": "in", "at": "2026-01-01T12:00:00Z"},
        {"direction": "out", "at": "2026-01-01T16:00:00Z"},
    ]
    assert first_response_minutes(events) == 240


def test_timezone_naive_vs_aware_mixing():
    # naive treated as UTC
    events = [
        {"direction": "in", "at": datetime(2026, 1, 1, 12, 0, 0)},
        {"direction": "out", "at": datetime(2026, 1, 1, 12, 30, 0, tzinfo=timezone.utc)},
    ]
    assert first_response_minutes(events) == 30


def test_cross_timezone():
    # 12:00 Chicago (UTC-6) = 18:00 UTC; reply 18:30 UTC => 30 minutes
    events = [
        {"direction": "in", "at": datetime(2026, 1, 1, 12, 0, 0, tzinfo=ZoneInfo("America/Chicago"))},
        {"direction": "out", "at": "2026-01-01T18:30:00Z"},
    ]
    assert first_response_minutes(events) == 30


def test_business_hours_flag_passthrough():
    events = [
        {"direction": "in", "at": "2026-01-01T12:00:00Z"},
        {"direction": "out", "at": "2026-01-01T13:00:00Z"},
    ]
    # flag accepted and does not break; MVP behavior same as False
    assert first_response_minutes(events, business_hours_only=True) == 60
    assert first_response_minutes(events, business_hours_only=False) == 60


def test_summarize_threads_basic():
    threads = {
        "t1": [
            {"direction": "in", "at": "2026-01-01T12:00:00Z"},
            {"direction": "out", "at": "2026-01-01T12:30:00Z"},  # 30 min
        ],
        "t2": [
            {"direction": "in", "at": "2026-01-01T12:00:00Z"},
            {"direction": "out", "at": "2026-01-01T16:30:00Z"},  # 270 min
        ],
        "t3": [
            {"direction": "in", "at": "2026-01-01T12:00:00Z"},
        ],
    }
    now = "2026-01-01T17:00:00Z"
    s = summarize_threads(threads, target_minutes=240, now=now)
    assert s["total_threads"] == 3
    assert s["answered"] == 2
    assert s["unanswered"] == 1
    assert s["within_target"] == 1
    assert s["median_first_response_minutes"] == 150  # (30+270)/2
    assert s["p90_first_response_minutes"] == 246
    assert s["threads"]["t1"]["state"] == "met"
    assert s["threads"]["t1"]["first_response_minutes"] == 30
    assert s["threads"]["t2"]["state"] == "breached"
    assert s["threads"]["t3"]["state"] == "breached"  # now past due
    assert s["threads"]["t3"]["first_response_minutes"] is None


def test_summarize_threads_deterministic_no_now_uses_max_event():
    threads = {
        "t1": [
            {"direction": "in", "at": "2026-01-01T12:00:00Z"},
        ],
        "t2": [
            {"direction": "in", "at": "2026-01-01T10:00:00Z"},
            {"direction": "out", "at": "2026-01-01T10:10:00Z"},
        ],
    }
    s1 = summarize_threads(threads, target_minutes=240)
    s2 = summarize_threads(threads, target_minutes=240)
    assert s1 == s2
    # max event is 12:00Z; t1 inbound at 12:00Z => elapsed 0, pending
    assert s1["threads"]["t1"]["state"] == "pending"
    assert s1["threads"]["t2"]["state"] == "met"


def test_summarize_empty():
    s = summarize_threads({}, target_minutes=240, now="2026-01-01T00:00:00Z")
    assert s["total_threads"] == 0
    assert s["answered"] == 0
    assert s["unanswered"] == 0
    assert s["within_target"] == 0
    assert s["median_first_response_minutes"] is None
    assert s["p90_first_response_minutes"] is None
    assert s["threads"] == {}
