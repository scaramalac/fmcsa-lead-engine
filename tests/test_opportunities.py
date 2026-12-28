"""Opportunity pipeline — deal-stage machine + db layer proofs (Option B)."""
import sqlite3
from datetime import datetime, timezone, timedelta

import pytest

from app.opportunities import (
    STAGES, valid_transition, pipeline_summary,
    ensure_opportunities_schema, create_opportunity, transition_opportunity_db,
    update_opportunity_fields, list_opportunities,
)


def mem():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def test_stages_deal_vocabulary():
    assert STAGES == ["open", "qualified", "proposal", "won", "lost"]


def test_forward_transitions_valid():
    assert valid_transition("open", "qualified") is True
    assert valid_transition("qualified", "proposal") is True
    assert valid_transition("proposal", "won") is True
    assert valid_transition("open", "proposal") is True  # skipping forward allowed
    assert valid_transition("open", "won") is True


def test_backward_transitions_invalid():
    assert valid_transition("qualified", "open") is False
    assert valid_transition("proposal", "qualified") is False
    assert valid_transition("won", "open") is False


def test_same_stage_not_transition():
    for s in STAGES:
        assert valid_transition(s, s) is False


def test_any_non_terminal_can_go_lost():
    for s in ["open", "qualified", "proposal"]:
        assert valid_transition(s, "lost") is True


def test_terminal_stages_have_no_exits():
    for terminal in ["won", "lost"]:
        for target in STAGES:
            assert valid_transition(terminal, target) is False


def test_unknown_stage_invalid():
    assert valid_transition("unknown", "open") is False
    assert valid_transition("open", "unknown") is False


def test_schema_idempotent():
    conn = mem()
    ensure_opportunities_schema(conn)
    ensure_opportunities_schema(conn)  # second call must not error
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    assert "opportunities" in tables


def test_create_opportunity_persists():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com", reply_id=7, value_cents=50000, notes="positive reply")
    row = dict(conn.execute("SELECT * FROM opportunities WHERE id=?", (oid,)).fetchone())
    assert row["stage"] == "open"
    assert row["workspace_id"] == 1
    assert row["dot_number"] == "12345"
    assert row["reply_id"] == 7
    assert row["value_cents"] == 50000
    assert row["owner_email"] == "owner@x.com"
    assert row["opened_at"] and row["closed_at"] is None


def test_one_open_deal_per_dot_per_workspace():
    conn = mem()
    create_opportunity(conn, 1, "12345", "owner@x.com")
    with pytest.raises(ValueError, match="already exists"):
        create_opportunity(conn, 1, "12345", "owner@x.com")
    # different workspace is fine
    create_opportunity(conn, 2, "12345", "owner@x.com")
    # different dot is fine
    create_opportunity(conn, 1, "99999", "owner@x.com")


def test_closed_deal_allows_new_one():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com")
    transition_opportunity_db(conn, oid, "lost", close_reason="no budget")
    create_opportunity(conn, 1, "12345", "owner@x.com")  # must not raise



def test_backward_transition_raises():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com")
    transition_opportunity_db(conn, oid, "qualified")
    with pytest.raises(ValueError, match="invalid transition"):
        transition_opportunity_db(conn, oid, "open")


def test_terminal_transition_sets_closed_at():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com")
    updated = transition_opportunity_db(conn, oid, "won", close_reason="signed")
    assert updated["stage"] == "won"
    assert updated["closed_at"] is not None
    assert updated["close_reason"] == "signed"
    with pytest.raises(ValueError):
        transition_opportunity_db(conn, oid, "qualified")  # terminal has no exits


def test_update_fields():
    conn = mem()
    oid = create_opportunity(conn, 1, "12345", "owner@x.com")
    updated = update_opportunity_fields(conn, oid, value_cents=90000, notes="revised")
    assert updated["value_cents"] == 90000
    assert updated["notes"] == "revised"


def test_list_opportunities_workspace_scoped():
    conn = mem()
    create_opportunity(conn, 1, "11111", "a@x.com")
    create_opportunity(conn, 2, "22222", "b@x.com")
    ws1 = list_opportunities(conn, 1)
    assert len(ws1) == 1 and ws1[0]["dot_number"] == "11111"
    ws2 = list_opportunities(conn, 2)
    assert len(ws2) == 1 and ws2[0]["dot_number"] == "22222"


def test_pipeline_summary_math():
    conn = mem()
    create_opportunity(conn, 1, "11111", "a@x.com", value_cents=10000)
    oid2 = create_opportunity(conn, 1, "22222", "a@x.com", value_cents=20000)
    transition_opportunity_db(conn, oid2, "qualified")
    opps = list_opportunities(conn, 1)
    summary = pipeline_summary(opps, datetime.now(timezone.utc))
    assert summary["stages"]["open"]["count"] == 1
    assert summary["stages"]["qualified"]["count"] == 1
    assert summary["total_count"] == 2
    assert summary["total_value_cents"] == 30000


def test_pipeline_summary_stale_detection():
    old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    opps = [{"stage": "open", "value_cents": 0, "updated_at": old}]
    summary = pipeline_summary(opps, datetime.now(timezone.utc), stale_days=14)
    assert summary["stale_count"] == 1


def test_pipeline_summary_no_wallclock():
    with pytest.raises(ValueError):
        pipeline_summary([], None)
