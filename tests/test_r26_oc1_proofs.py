"""Round-26 OC-1 adversarial proofs: inbox SLA timers.

Surface: first-response / resolution SLA tracking in inbox.
Proves (against current master):
- breach computation correctness across timezone edges (DST, offsets, naive/aware, Z)
- auto-resolve interaction with SLA state (resolution does not satisfy first-response SLA)
- SLA badges/data never appear on threads without SLA basis (no inbound => no SLA entry)

All synthetic. No network, no real sends.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.sla import sla_state
from app.ses import thread_sla_map


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE replies (id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, sender TEXT, "
        "account_email TEXT, created_at TEXT, classification TEXT, resolved_at TEXT, resolved_by TEXT, "
        "resolution_type TEXT, resolution_note TEXT)"
    )
    conn.execute(
        "CREATE TABLE sent_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, sender_account_id INTEGER, "
        "recipient TEXT, status TEXT, created_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE sender_accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, sender_email TEXT, workspace_id INTEGER)"
    )
    conn.execute(
        "CREATE TABLE campaign_workspace_link (campaign_id INTEGER, workspace_id TEXT)"
    )
    return conn


# ---------------- timezone / breach computation ----------------

def test_dst_spring_forward_utc_elapsed_minutes_not_wall_clock():
    # America/Chicago springs forward 2026-03-08 02:00 -> 03:00 local.
    # Inbound 01:30 CST (-06:00) = 07:30 UTC. +120 real minutes = 09:30 UTC = 04:30 CDT (-05:00).
    inbound = "2026-03-08T01:30:00-06:00"
    now_before = "2026-03-08T09:29:59Z"  # 119m59s real elapsed
    now_due = "2026-03-08T09:30:00Z"     # exactly 120m
    now_after = "2026-03-08T09:30:01Z"   # 1s past due

    before = sla_state(inbound, None, now_before, target_minutes=120)
    at_due = sla_state(inbound, None, now_due, target_minutes=120)
    after = sla_state(inbound, None, now_after, target_minutes=120)

    assert before["state"] == "pending"
    assert before["minutes_elapsed"] == 119
    # minutes_remaining uses floor-minute arithmetic (int(total_seconds//60));
    # 1 second before due floors to 0 remaining minutes. State remains pending.
    assert before["minutes_remaining"] == 0
    assert before["due_at"] == "2026-03-08T09:30:00+00:00"

    assert at_due["state"] == "pending"  # boundary is not breached (> due)
    assert at_due["minutes_elapsed"] == 120
    assert at_due["minutes_remaining"] == 0

    assert after["state"] == "breached"
    assert after["minutes_elapsed"] == 120  # floor(240m1s)=120
    assert after["minutes_remaining"] == 0


def test_dst_fall_back_utc_elapsed_minutes_not_wall_clock():
    # America/Chicago falls back 2026-11-01 02:00 CDT (-05:00) -> 01:00 CST (-06:00).
    # Inbound 00:30 CDT (-05:00) = 05:30 UTC. +120 real minutes = 07:30 UTC.
    inbound = datetime(2026, 11, 1, 0, 30, 0, tzinfo=ZoneInfo("America/Chicago"))
    now = "2026-11-01T07:31:00Z"
    r = sla_state(inbound, None, now, target_minutes=120)
    assert r["state"] == "breached"
    assert r["due_at"] == "2026-11-01T07:30:00+00:00"
    assert r["minutes_elapsed"] == 121


def test_mixed_offset_z_naive_equivalent_same_instant():
    # same instant expressed differently
    base_z = sla_state("2026-06-15T18:00:00Z", None, "2026-06-15T20:00:00Z", target_minutes=60)
    base_offset = sla_state("2026-06-15T13:00:00-05:00", None, "2026-06-15T15:00:00-05:00", target_minutes=60)
    base_naive = sla_state("2026-06-15T18:00:00", None, "2026-06-15T20:00:00", target_minutes=60)
    aware_now = sla_state(
        datetime(2026, 6, 15, 18, 0, tzinfo=timezone.utc),
        None,
        datetime(2026, 6, 15, 20, 0, tzinfo=ZoneInfo("UTC")),
        target_minutes=60,
    )
    for r in (base_z, base_offset, base_naive, aware_now):
        assert r["state"] == "breached"
        assert r["due_at"] == "2026-06-15T19:00:00+00:00"
        assert r["minutes_elapsed"] == 120
        assert r["minutes_remaining"] == 0


def test_reply_at_exact_due_is_met_not_breached():
    inbound = "2026-01-01T00:00:00Z"
    due = "2026-01-01T04:00:00Z"
    r = sla_state(inbound, due, "2026-01-02T00:00:00Z", target_minutes=240)
    assert r["state"] == "met"
    assert r["minutes_elapsed"] == 240
    assert r["minutes_remaining"] == 0


def test_sub_minute_overdue_floors_elapsed_but_state_breached():
    # 1 second past due: minutes_elapsed floors to 240, but state must be breached.
    inbound = "2026-01-01T00:00:00Z"
    now = "2026-01-01T04:00:01Z"
    r = sla_state(inbound, None, now, target_minutes=240)
    assert r["state"] == "breached"
    assert r["minutes_elapsed"] == 240  # floor(240m1s)
    assert r["minutes_remaining"] == 0


# ---------------- auto-resolve interaction with SLA state ----------------

def test_auto_resolve_terminal_classification_does_not_satisfy_first_response_sla():
    """Auto-resolve (not_interested/wrong_person) closes the thread via resolved_at but
    does NOT create an outbound reply. First-response SLA must remain pending/breached
    based on inbound vs now, never 'met'."""
    conn = _db()
    # inbound only, no outbound sent_messages
    conn.execute(
        "INSERT INTO replies(id,dot_number,sender,account_email,created_at,classification,resolved_at,resolution_type,resolved_by) "
        "VALUES (1,'100','lead@example.com','acct@co.test','2026-01-01T00:00:00Z','not_interested','2026-01-01T01:00:00Z','not_interested','op@test')"
    )
    conn.execute("INSERT INTO sender_accounts(id,sender_email) VALUES (1,'acct@co.test')")
    conn.commit()

    # after auto-resolve, no outbound exists -> SLA must not be met
    m = thread_sla_map(conn, "", ["lead@example.com"], now="2026-01-01T02:00:00Z")
    st = m["lead@example.com"]
    assert st["state"] == "pending"
    assert st["minutes_elapsed"] == 120
    assert st["minutes_remaining"] == 120

    # much later, still no outbound -> breached, even though resolved_at is set
    m2 = thread_sla_map(conn, "", ["lead@example.com"], now="2026-01-01T06:00:00Z")
    st2 = m2["lead@example.com"]
    assert st2["state"] == "breached"
    assert st2["minutes_elapsed"] == 360
    # resolved_at has no bearing on first-response SLA
    row = conn.execute("SELECT resolved_at, resolution_type FROM replies WHERE id=1").fetchone()
    assert row["resolved_at"] == "2026-01-01T01:00:00Z"
    assert row["resolution_type"] == "not_interested"
    conn.close()


def test_auto_resolve_then_actual_outbound_reply_marks_sla_met():
    """If operator later sends an outbound reply after auto-resolve, first-response SLA
    is satisfied by that outbound (resolution does not block SLA computation)."""
    conn = _db()
    conn.execute(
        "INSERT INTO replies(id,dot_number,sender,account_email,created_at,classification,resolved_at,resolution_type) "
        "VALUES (1,'100','lead@example.com','acct@co.test','2026-01-01T00:00:00Z','not_interested','2026-01-01T00:30:00Z','not_interested')"
    )
    conn.execute("INSERT INTO sender_accounts(id,sender_email) VALUES (1,'acct@co.test')")
    conn.execute(
        "INSERT INTO sent_messages(sender_account_id,recipient,status,created_at) VALUES (1,'lead@example.com','sent','2026-01-01T01:00:00Z')"
    )
    conn.commit()

    m = thread_sla_map(conn, "", ["lead@example.com"], now="2026-01-01T06:00:00Z")
    st = m["lead@example.com"]
    assert st["state"] == "met"
    assert st["minutes_elapsed"] == 60
    conn.close()


# ---------------- no SLA basis / no policy -> no badge data ----------------

def test_no_inbound_thread_has_no_sla_entry():
    """Threads without an inbound reply (no SLA basis) must not produce an SLA map entry,
    so the inbox cannot render an SLA badge for them."""
    conn = _db()
    # outbound only, no inbound reply row
    conn.execute("INSERT INTO sender_accounts(id,sender_email) VALUES (1,'acct@co.test')")
    conn.execute(
        "INSERT INTO sent_messages(sender_account_id,recipient,status,created_at) VALUES (1,'lead@example.com','sent','2026-01-01T01:00:00Z')"
    )
    conn.commit()

    m = thread_sla_map(conn, "", ["lead@example.com"], now="2026-01-01T06:00:00Z")
    assert "lead@example.com" not in m
    assert m == {}
    conn.close()


def test_blank_sender_and_missing_inbound_rows_not_emitted():
    conn = _db()
    # a reply row exists but for a different sender; queried sender has no inbound
    conn.execute(
        "INSERT INTO replies(id,dot_number,sender,account_email,created_at,classification) "
        "VALUES (1,'100','other@example.com','acct@co.test','2026-01-01T00:00:00Z','positive')"
    )
    conn.commit()
    m = thread_sla_map(conn, "", ["lead@example.com", "", "  "], now="2026-01-01T06:00:00Z")
    assert m == {}
    conn.close()


def test_sla_state_no_inbound_returns_pending_without_due():
    # Pure-function contract: no inbound means no SLA clock/badge basis.
    r = sla_state(None, None, "2026-01-01T00:00:00Z", target_minutes=240)
    assert r["state"] == "pending"
    assert r["due_at"] is None
    assert r["minutes_elapsed"] == 0
    assert r["minutes_remaining"] == 0


def test_latest_inbound_reopens_sla_window_after_prior_outbound():
    """Adversarial: an older inbound was answered, then a newer inbound arrives with no
    new outbound. SLA must track the LATEST inbound (window reopens), not the answered one."""
    conn = _db()
    conn.execute("INSERT INTO sender_accounts(id,sender_email) VALUES (1,'acct@co.test')")
    # older inbound (answered)
    conn.execute(
        "INSERT INTO replies(id,dot_number,sender,account_email,created_at,classification) "
        "VALUES (1,'100','lead@example.com','acct@co.test','2026-01-01T00:00:00Z','positive')"
    )
    # outbound replying to older inbound
    conn.execute(
        "INSERT INTO sent_messages(sender_account_id,recipient,status,created_at) VALUES (1,'lead@example.com','sent','2026-01-01T00:30:00Z')"
    )
    # newer inbound, unanswered
    conn.execute(
        "INSERT INTO replies(id,dot_number,sender,account_email,created_at,classification) "
        "VALUES (2,'100','lead@example.com','acct@co.test','2026-01-02T00:00:00Z','positive')"
    )
    conn.commit()

    m = thread_sla_map(conn, "", ["lead@example.com"], now="2026-01-02T01:00:00Z")
    st = m["lead@example.com"]
    # must be pending based on latest inbound (1h elapsed), NOT met based on old pair
    assert st["state"] == "pending"
    assert st["due_at"] == "2026-01-02T04:00:00+00:00"
    assert st["minutes_elapsed"] == 60
    conn.close()


def test_cross_workspace_outbound_does_not_satisfy_other_workspace_sla():
    """Adversarial: outbound sent by a different workspace's sender account must not
    mark this workspace's SLA as met."""
    conn = _db()
    # workspace 10 sender + inbound visible to workspace 10
    conn.execute("INSERT INTO sender_accounts(id,sender_email,workspace_id) VALUES (1,'a@co.test',10)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,workspace_id) VALUES (2,'b@co.test',20)")
    # inbound attributed to ws-10 via account_email
    conn.execute(
        "INSERT INTO replies(id,dot_number,sender,account_email,created_at,classification) "
        "VALUES (1,'100','lead@example.com','a@co.test','2026-01-01T00:00:00Z','positive')"
    )
    # outbound is from ws-20 sender (different workspace) - must NOT satisfy ws-10 SLA
    conn.execute(
        "INSERT INTO sent_messages(sender_account_id,recipient,status,created_at) VALUES (2,'lead@example.com','sent','2026-01-01T00:30:00Z')"
    )
    conn.commit()

    m = thread_sla_map(conn, "10", ["lead@example.com"], now="2026-01-01T05:00:00Z")
    st = m["lead@example.com"]
    assert st["state"] == "breached"
    assert st["minutes_elapsed"] == 300
    conn.close()
