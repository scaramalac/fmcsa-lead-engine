"""Opportunity transition ledger — append-only audit trail proofs."""
import sqlite3

import pytest

from app.opportunities import (
    create_opportunity, transition_opportunity_db, get_opportunity_detail,
    ensure_opportunities_schema,
)


def mem():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_opportunities_schema(conn)
    return conn


def test_ledger_table_created():
    conn = mem()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "opportunity_transitions" in tables


def test_creation_writes_genesis_row():
    conn = mem()
    opp_id = create_opportunity(conn, 1, "DOT1", owner_email="op@example.com")
    rows = conn.execute("SELECT * FROM opportunity_transitions WHERE opportunity_id=?", (opp_id,)).fetchall()
    assert len(rows) == 1
    row = dict(rows[0])
    assert row["from_stage"] is None
    assert row["to_stage"] == "open"
    assert row["actor_email"] == "op@example.com"
    assert row["workspace_id"] == 1


def test_transition_writes_history_row_with_actor():
    conn = mem()
    opp_id = create_opportunity(conn, 1, "DOT1", owner_email="op@example.com")
    transition_opportunity_db(conn, opp_id, "qualified", actor_email="closer@example.com")
    rows = conn.execute(
        "SELECT * FROM opportunity_transitions WHERE opportunity_id=? ORDER BY id", (opp_id,)
    ).fetchall()
    assert len(rows) == 2
    trans = dict(rows[1])
    assert trans["from_stage"] == "open"
    assert trans["to_stage"] == "qualified"
    assert trans["actor_email"] == "closer@example.com"


def test_close_reason_recorded_in_ledger():
    conn = mem()
    opp_id = create_opportunity(conn, 1, "DOT1", owner_email="op@example.com")
    transition_opportunity_db(conn, opp_id, "lost", close_reason="chose competitor", actor_email="op@example.com")
    rows = conn.execute(
        "SELECT * FROM opportunity_transitions WHERE opportunity_id=? AND to_stage='lost'", (opp_id,)
    ).fetchall()
    assert len(rows) == 1
    assert dict(rows[0])["reason"] == "chose competitor"


def test_invalid_transition_writes_no_ledger_row():
    conn = mem()
    opp_id = create_opportunity(conn, 1, "DOT1", owner_email="op@example.com")
    transition_opportunity_db(conn, opp_id, "won", actor_email="op@example.com")
    with pytest.raises(ValueError):
        transition_opportunity_db(conn, opp_id, "open", actor_email="op@example.com")
    rows = conn.execute("SELECT * FROM opportunity_transitions WHERE opportunity_id=?", (opp_id,)).fetchall()
    assert len(rows) == 2  # genesis + the won transition only


def test_full_chain_is_complete_audit():
    conn = mem()
    opp_id = create_opportunity(conn, 1, "DOT1", owner_email="op@example.com")
    for stage in ["qualified", "proposal", "won"]:
        transition_opportunity_db(conn, opp_id, stage, actor_email="op@example.com")
    detail = get_opportunity_detail(conn, opp_id)
    stages = [(h["from_stage"], h["to_stage"]) for h in detail["history"]]
    assert stages == [(None, "open"), ("open", "qualified"), ("qualified", "proposal"), ("proposal", "won")]
    assert detail["stage"] == "won"


def test_detail_returns_none_for_missing():
    conn = mem()
    assert get_opportunity_detail(conn, 9999) is None


def test_detail_history_oldest_first():
    conn = mem()
    opp_id = create_opportunity(conn, 1, "DOT1", owner_email="op@example.com")
    transition_opportunity_db(conn, opp_id, "qualified", actor_email="a@example.com")
    detail = get_opportunity_detail(conn, opp_id)
    assert detail["history"][0]["to_stage"] == "open"
    assert detail["history"][-1]["to_stage"] == "qualified"


def test_ledger_rows_never_mutated_by_field_update():
    conn = mem()
    from app.opportunities import update_opportunity_fields
    opp_id = create_opportunity(conn, 1, "DOT1", owner_email="op@example.com")
    before = conn.execute("SELECT COUNT(*) FROM opportunity_transitions WHERE opportunity_id=?", (opp_id,)).fetchone()[0]
    update_opportunity_fields(conn, opp_id, value_cents=50000, notes="hot lead")
    after = conn.execute("SELECT COUNT(*) FROM opportunity_transitions WHERE opportunity_id=?", (opp_id,)).fetchone()[0]
    assert before == after  # value/notes edits are not stage transitions — no ledger spam
