from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.opportunities import STAGES, pipeline_summary, stage_of, valid_transition


def test_stages_order_contains_expected():
    assert STAGES == ["prospect", "contacted", "engaged", "negotiating", "won", "lost", "disqualified"]


def test_forward_transitions_valid():
    assert valid_transition("prospect", "contacted") is True
    assert valid_transition("contacted", "engaged") is True
    assert valid_transition("engaged", "negotiating") is True
    assert valid_transition("negotiating", "won") is True
    # skipping forward is allowed
    assert valid_transition("prospect", "negotiating") is True
    assert valid_transition("prospect", "won") is True


def test_backward_transitions_invalid():
    assert valid_transition("contacted", "prospect") is False
    assert valid_transition("negotiating", "engaged") is False
    assert valid_transition("won", "prospect") is False


def test_same_stage_not_transition():
    for s in STAGES:
        assert valid_transition(s, s) is False


def test_any_non_terminal_can_go_lost_or_disqualified():
    for s in ["prospect", "contacted", "engaged", "negotiating"]:
        assert valid_transition(s, "lost") is True
        assert valid_transition(s, "disqualified") is True


def test_terminal_stages_have_no_exits():
    for terminal in ["won", "lost", "disqualified"]:
        for target in STAGES:
            assert valid_transition(terminal, target) is False


def test_unknown_stage_invalid():
    assert valid_transition("unknown", "contacted") is False
    assert valid_transition("prospect", "unknown") is False


def test_stage_of_empty():
    assert stage_of([]) == "prospect"
    assert stage_of(None) == "prospect"


def test_stage_of_valid_progression():
    events = [
        {"stage": "contacted", "at": "2026-01-01T10:00:00Z"},
        {"stage": "engaged", "at": "2026-01-02T10:00:00Z"},
    ]
    assert stage_of(events) == "engaged"


def test_stage_of_ignores_invalid_transitions():
    events = [
        {"stage": "contacted", "at": "2026-01-01T10:00:00Z"},
        {"stage": "prospect", "at": "2026-01-02T10:00:00Z"},  # backward invalid
        {"stage": "engaged", "at": "2026-01-03T10:00:00Z"},
    ]
    assert stage_of(events) == "engaged"


def test_stage_of_terminal_stays_terminal():
    events = [
        {"stage": "contacted", "at": "2026-01-01T10:00:00Z"},
        {"stage": "won", "at": "2026-01-02T10:00:00Z"},
        {"stage": "lost", "at": "2026-01-03T10:00:00Z"},  # invalid exit from won
    ]
    assert stage_of(events) == "won"


def test_stage_of_sorts_by_time():
    events = [
        {"stage": "engaged", "at": "2026-01-03T10:00:00Z"},
        {"stage": "contacted", "at": "2026-01-01T10:00:00Z"},
    ]
    assert stage_of(events) == "engaged"


def test_stage_of_naive_and_aware_mixing():
    events = [
        {"stage": "contacted", "at": datetime(2026, 1, 1, 12, 0, 0)},  # naive
        {"stage": "engaged", "at": datetime(2026, 1, 1, 13, 0, 0, tzinfo=timezone.utc)},
    ]
    assert stage_of(events) == "engaged"


def test_pipeline_summary_basic_counts_and_values():
    opps = [
        {"id": "a", "stage": "prospect", "value": 100, "updated_at": "2026-01-01T00:00:00Z"},
        {"id": "b", "stage": "prospect", "value": 50, "updated_at": "2026-01-10T00:00:00Z"},
        {"id": "c", "stage": "won", "value": 500, "updated_at": "2026-01-10T00:00:00Z"},
    ]
    s = pipeline_summary(opps, now="2026-01-10T00:00:00Z", stale_days=14)
    assert s["total_count"] == 3
    assert s["total_value"] == 650
    assert s["stages"]["prospect"]["count"] == 2
    assert s["stages"]["prospect"]["value"] == 150
    assert s["stages"]["won"]["count"] == 1
    assert s["stages"]["won"]["value"] == 500
    assert s["stale_count"] == 0


def test_pipeline_summary_stale_boundary_exactly_14_days_not_stale():
    opps = [
        {"id": "a", "stage": "prospect", "value": 0, "updated_at": "2026-01-01T00:00:00Z"},
    ]
    # exactly 14 days difference is NOT > 14 days
    s = pipeline_summary(opps, now="2026-01-15T00:00:00Z", stale_days=14)
    assert s["stale_count"] == 0


def test_pipeline_summary_stale_just_over_boundary():
    opps = [
        {"id": "a", "stage": "prospect", "value": 0, "updated_at": "2026-01-01T00:00:00Z"},
    ]
    s = pipeline_summary(opps, now="2026-01-15T00:00:01Z", stale_days=14)
    assert s["stale_count"] == 1


def test_pipeline_summary_timezone_mixing():
    opps = [
        {
            "id": "a",
            "stage": "engaged",
            "value": 10,
            "updated_at": datetime(2026, 1, 1, 12, 0, 0, tzinfo=ZoneInfo("America/Chicago")),
        },
    ]
    # 12:00 Chicago is 18:00 UTC; now is 19:00 UTC same day -> not stale
    s = pipeline_summary(opps, now="2026-01-01T19:00:00Z", stale_days=14)
    assert s["stale_count"] == 0
    assert s["stages"]["engaged"]["count"] == 1


def test_pipeline_summary_empty():
    s = pipeline_summary([], now="2026-01-01T00:00:00Z")
    assert s["total_count"] == 0
    assert s["total_value"] == 0
    assert s["stale_count"] == 0
    assert all(v["count"] == 0 for v in s["stages"].values())
