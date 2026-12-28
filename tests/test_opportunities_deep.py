"""Deep opportunity-pipeline coverage: summary aggregation, list filtering,
value-update edge cases, close_reason persistence, transition timestamps."""
import sqlite3
from datetime import datetime, timezone, timedelta

import pytest

from app.opportunities import (
    STAGES,
    create_opportunity,
    ensure_opportunities_schema,
    get_opportunity_detail,
    list_opportunities,
    pipeline_summary,
    transition_opportunity_db,
    update_opportunity_fields,
)


def mem():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _iso(dt: datetime) -> str:
    return dt.isoformat()


# --- pipeline_summary aggregation correctness ---

def test_pipeline_summary_empty_and_none():
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    for opps in ([], None):
        s = pipeline_summary(opps, now)
        assert s["total_count"] == 0
        assert s["total_value_cents"] == 0
        assert s["stale_count"] == 0
        assert set(s["stages"].keys()) == set(STAGES)
        assert all(v == {"count": 0, "value_cents": 0} for v in s["stages"].values())


def test_pipeline_summary_unknown_stage_counted_and_bucket_created():
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    opps = [
        {"stage": "negotiation", "value_cents": 1200, "updated_at": _iso(now)},
        {"stage": "open", "value_cents": 300, "updated_at": _iso(now)},
    ]
    s = pipeline_summary(opps, now)
    assert s["stages"]["negotiation"] == {"count": 1, "value_cents": 1200}
    assert s["stages"]["open"]["count"] == 1
    assert s["total_count"] == 2
    assert s["total_value_cents"] == 1500


def test_pipeline_summary_missing_stage_defaults_to_open():
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    opps = [{"value_cents": 500, "updated_at": _iso(now)}]
    s = pipeline_summary(opps, now)
    assert s["stages"]["open"]["count"] == 1
    assert s["stages"]["open"]["value_cents"] == 500
    assert s["total_count"] == 1


def test_pipeline_summary_value_coercion_and_bad_values():
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    opps = [
        {"stage": "open", "value_cents": None, "updated_at": _iso(now)},
        {"stage": "qualified", "value_cents": "not-a-number", "updated_at": _iso(now)},
        {"stage": "proposal", "value_cents": "2500", "updated_at": _iso(now)},
        {"stage": "won", "updated_at": _iso(now)},  # missing value_cents
    ]
    s = pipeline_summary(opps, now)
    assert s["stages"]["open"]["value_cents"] == 0
    assert s["stages"]["qualified"]["value_cents"] == 0
    assert s["stages"]["proposal"]["value_cents"] == 2500
    assert s["stages"]["won"]["value_cents"] == 0
    assert s["total_count"] == 4
    assert s["total_value_cents"] == 2500


def test_pipeline_summary_stale_boundary_and_custom_window():
    now = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
    exactly_14_days = now - timedelta(days=14)
    just_over_14 = now - timedelta(days=14, seconds=1)
    just_under_14 = now - timedelta(days=13, hours=23, minutes=59)
    opps = [
        {"stage": "open", "value_cents": 0, "updated_at": _iso(exactly_14_days)},
        {"stage": "open", "value_cents": 0, "updated_at": _iso(just_over_14)},
        {"stage": "open", "value_cents": 0, "updated_at": _iso(just_under_14)},
        {"stage": "open", "value_cents": 0},  # missing updated_at -> not stale
    ]
    s = pipeline_summary(opps, now, stale_days=14)
    # > timedelta(days=14) is strict: exactly 14 days is NOT stale, just_over is stale
    assert s["stale_count"] == 1

    # custom window: exactly_14_days, just_over_14, and just_under_14 are all > 13 days
    s2 = pipeline_summary(opps, now, stale_days=13)
    assert s2["stale_count"] == 3


def test_pipeline_summary_invalid_timestamp_raises():
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        pipeline_summary([{"stage": "open", "value_cents": 0, "updated_at": "not-a-date"}], now)


def test_pipeline_summary_aggregates_multiple_same_stage():
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    opps = [
        {"stage": "proposal", "value_cents": 1000, "updated_at": _iso(now)},
        {"stage": "proposal", "value_cents": 2000, "updated_at": _iso(now)},
        {"stage": "proposal", "value_cents": None, "updated_at": _iso(now)},
    ]
    s = pipeline_summary(opps, now)
    assert s["stages"]["proposal"] == {"count": 3, "value_cents": 3000}
    assert s["total_count"] == 3
    assert s["total_value_cents"] == 3000


# --- list filtering ---

def test_list_opportunities_filters_by_stage():
    conn = mem()
    a = create_opportunity(conn, 1, "11111", "a@x.com", value_cents=100)
    b = create_opportunity(conn, 1, "22222", "a@x.com", value_cents=200)
    c = create_opportunity(conn, 1, "33333", "a@x.com", value_cents=300)
    transition_opportunity_db(conn, b, "qualified")
    transition_opportunity_db(conn, c, "qualified")
    transition_opportunity_db(conn, c, "proposal")

    open_only = list_opportunities(conn, 1, stage="open")
    qualified_only = list_opportunities(conn, 1, stage="qualified")
    proposal_only = list_opportunities(conn, 1, stage="proposal")
    won_only = list_opportunities(conn, 1, stage="won")

    assert [r["dot_number"] for r in open_only] == ["11111"]
    assert [r["dot_number"] for r in qualified_only] == ["22222"]
    assert [r["dot_number"] for r in proposal_only] == ["33333"]
    assert won_only == []
    all_rows = list_opportunities(conn, 1)
    assert {r["id"] for r in all_rows} == {a, b, c}


def test_list_opportunities_stage_filter_is_workspace_scoped():
    conn = mem()
    ws1 = create_opportunity(conn, 1, "11111", "a@x.com")
    ws2 = create_opportunity(conn, 2, "22222", "b@x.com")
    transition_opportunity_db(conn, ws2, "qualified")

    ws1_open = list_opportunities(conn, 1, stage="open")
    ws2_open = list_opportunities(conn, 2, stage="open")
    ws2_qualified = list_opportunities(conn, 2, stage="qualified")

    assert len(ws1_open) == 1 and ws1_open[0]["id"] == ws1
    assert ws2_open == []
    assert len(ws2_qualified) == 1 and ws2_qualified[0]["id"] == ws2


# --- value-update edge cases ---

def test_update_opportunity_fields_preserves_existing_when_none():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com", value_cents=5000, notes="orig")
    updated = update_opportunity_fields(conn, oid, value_cents=None, notes=None)
    assert updated["value_cents"] == 5000
    assert updated["notes"] == "orig"
    # update only notes, value preserved
    updated2 = update_opportunity_fields(conn, oid, notes="changed")
    assert updated2["value_cents"] == 5000
    assert updated2["notes"] == "changed"
    # update only value, notes preserved
    updated3 = update_opportunity_fields(conn, oid, value_cents=999)
    assert updated3["value_cents"] == 999
    assert updated3["notes"] == "changed"


def test_update_opportunity_fields_allows_zero_and_updates_timestamp():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com", value_cents=5000)
    before = dict(conn.execute("SELECT updated_at FROM opportunities WHERE id=?", (oid,)).fetchone())["updated_at"]
    updated = update_opportunity_fields(conn, oid, value_cents=0)
    assert updated["value_cents"] == 0
    assert updated["updated_at"] >= before


def test_update_opportunity_fields_terminal_immutable():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com", value_cents=100, notes="n")
    transition_opportunity_db(conn, oid, "qualified")
    transition_opportunity_db(conn, oid, "won", close_reason="signed")
    with pytest.raises(ValueError, match="terminal deals are immutable"):
        update_opportunity_fields(conn, oid, value_cents=999, notes="tamper")
    row = dict(conn.execute("SELECT value_cents, notes, stage FROM opportunities WHERE id=?", (oid,)).fetchone())
    assert row["value_cents"] == 100
    assert row["notes"] == "n"
    assert row["stage"] == "won"

    # lost is also immutable
    oid2 = create_opportunity(conn, 1, "99999", "owner@x.com", value_cents=50)
    transition_opportunity_db(conn, oid2, "lost", close_reason="nope")
    with pytest.raises(ValueError, match="terminal deals are immutable"):
        update_opportunity_fields(conn, oid2, notes="x")


def test_update_opportunity_fields_missing_row_returns_none_like():
    conn = mem()
    ensure_opportunities_schema(conn)
    # no row exists; function updates 0 rows then tries to fetch - should raise or return None-ish
    # current implementation will fetchone() after update and dict(None) would fail; assert behavior
    with pytest.raises(TypeError):
        update_opportunity_fields(conn, 99999, value_cents=1)


# --- close_reason persistence + transition timestamps ---

def test_transition_close_reason_only_on_terminal_and_persisted():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com")
    # non-terminal transition: close_reason should NOT be stored on the opportunity row
    mid = transition_opportunity_db(conn, oid, "qualified", close_reason="should-not-stick")
    assert mid["stage"] == "qualified"
    assert mid["closed_at"] is None
    assert mid["close_reason"] is None

    # terminal transition: close_reason persisted
    won = transition_opportunity_db(conn, oid, "won", close_reason="signed contract")
    assert won["stage"] == "won"
    assert won["close_reason"] == "signed contract"
    assert won["closed_at"] is not None
    # reopened? not possible, but ensure persisted in row
    row = dict(conn.execute("SELECT close_reason, closed_at FROM opportunities WHERE id=?", (oid,)).fetchone())
    assert row["close_reason"] == "signed contract"
    assert row["closed_at"] == won["closed_at"]


def test_transition_lost_persists_reason_and_closed_at():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com")
    lost = transition_opportunity_db(conn, oid, "lost", close_reason="no budget")
    assert lost["stage"] == "lost"
    assert lost["close_reason"] == "no budget"
    assert lost["closed_at"] is not None


def test_transition_timestamps_and_history(monkeypatch):
    conn = mem()
    import app.opportunities as opp_mod

    times = iter([
        "2026-01-01T10:00:00+00:00",  # create
        "2026-01-02T11:00:00+00:00",  # qualify
        "2026-01-03T12:00:00+00:00",  # won
    ])
    monkeypatch.setattr(opp_mod, "_now_iso", lambda: next(times))

    oid = create_opportunity(conn, 1, "12345", "owner@x.com", notes="n")
    row0 = dict(conn.execute("SELECT opened_at, created_at, updated_at, closed_at FROM opportunities WHERE id=?", (oid,)).fetchone())
    assert row0["opened_at"] == "2026-01-01T10:00:00+00:00"
    assert row0["created_at"] == "2026-01-01T10:00:00+00:00"
    assert row0["updated_at"] == "2026-01-01T10:00:00+00:00"
    assert row0["closed_at"] is None

    transition_opportunity_db(conn, oid, "qualified", actor_email="rep@x.com")
    row1 = dict(conn.execute("SELECT updated_at, closed_at FROM opportunities WHERE id=?", (oid,)).fetchone())
    assert row1["updated_at"] == "2026-01-02T11:00:00+00:00"
    assert row1["closed_at"] is None

    transition_opportunity_db(conn, oid, "won", close_reason="signed", actor_email="closer@x.com")
    row2 = dict(conn.execute("SELECT updated_at, closed_at FROM opportunities WHERE id=?", (oid,)).fetchone())
    assert row2["updated_at"] == "2026-01-03T12:00:00+00:00"
    assert row2["closed_at"] == "2026-01-03T12:00:00+00:00"

    detail = get_opportunity_detail(conn, oid)
    assert detail is not None
    hist = detail["history"]
    assert [(h["from_stage"], h["to_stage"], h["created_at"]) for h in hist] == [
        (None, "open", "2026-01-01T10:00:00+00:00"),
        ("open", "qualified", "2026-01-02T11:00:00+00:00"),
        ("qualified", "won", "2026-01-03T12:00:00+00:00"),
    ]
    assert hist[0]["actor_email"] == "owner@x.com"
    assert hist[0]["reason"] == "deal created"
    assert hist[1]["actor_email"] == "rep@x.com"
    assert hist[2]["actor_email"] == "closer@x.com"
    assert hist[2]["reason"] == "signed"

