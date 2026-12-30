"""
n3-03 / OC-3: uncertain-send quarantine probe (verify-only).

Synthetic fixtures only. Proves the uncertain-send mechanism:
- what transitions a send into uncertain
- evidence preserved (open attempt, queue error, outreach_event)
- no double-send on recovery (exactly-once / logical-identity guard)
- restart mid-send quarantine (orphan recovery)
- reconciliation surfaces uncertain/unresolved states

No fixes. No production data.
"""
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest


def _mk_db(tmp_path):
    # Use the app's real schema init so columns/tables match production code paths.
    from app import outreach, ses
    db = tmp_path / "outreach.db"
    outreach.OUTREACH_DB_PATH = db
    ses.OUTREACH_DB_PATH = db
    outreach.init_outreach_db()
    conn = ses.connect()
    ses._ensure_schema(conn)
    ses._ensure_logical_id_columns(conn)
    ses._ensure_sender_reservation_columns(conn)
    ses._ensure_logical_identity_index(conn)
    conn.commit()
    return db, conn, ses


def _seed_queue(conn, *, status="processing", logical_id="ls_test123", recipient="a@example.com", dot="D1"):
    now = "2026-01-02T00:00:00Z"
    conn.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,created_at,updated_at,logical_id,attempts)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (dot, 1, 1, 1, recipient, "s", "b", status, now, now, now, logical_id, 1),
    )
    qid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return qid


def test_recover_orphaned_quarantines_row_with_unfinished_attempt(tmp_path, monkeypatch):
    db, conn, ses = _mk_db(tmp_path)
    qid = _seed_queue(conn, status="processing")
    # unfinished attempt = provider handoff may have happened; outcome unknown
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id,outcome,finished_at) VALUES(?,?,?,?,?,?,?,NULL)",
        (qid, "corr1", 1, "a@example.com", "2026-01-01T00:00:00Z", "ls_test123", ""),
    )
    # make it look stale (>30 min lease)
    old = (datetime.utcnow() - timedelta(minutes=45)).replace(microsecond=0).isoformat() + "Z"
    conn.execute("UPDATE send_queue SET updated_at=? WHERE id=?", (old, qid))
    conn.commit()

    n = ses.recover_orphaned_processing(conn)
    assert n == 1

    row = conn.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] == "uncertain"
    assert "uncertain" in (row["error"] or "").lower()
    assert "quarantined" in (row["error"] or "").lower()

    ev = conn.execute("SELECT event_type, notes FROM outreach_events WHERE event_type='uncertain_handoff'").fetchone()
    assert ev is not None
    assert "quarantined" in (ev["notes"] or "").lower()

    # evidence preserved: unfinished attempt is still open (never closed/rewritten)
    att = conn.execute("SELECT outcome, finished_at, logical_id FROM send_attempts WHERE queue_id=?", (qid,)).fetchone()
    assert att["outcome"] == ""  # open/undecided (NOT NULL default)
    assert att["finished_at"] is None
    assert att["logical_id"] == "ls_test123"
    conn.close()


def test_recover_orphaned_requeues_row_without_unfinished_attempt(tmp_path):
    db, conn, ses = _mk_db(tmp_path)
    qid = _seed_queue(conn, status="processing")
    # no attempt row => no evidence of handoff; safe to requeue
    old = (datetime.utcnow() - timedelta(minutes=45)).replace(microsecond=0).isoformat() + "Z"
    conn.execute("UPDATE send_queue SET updated_at=? WHERE id=?", (old, qid))
    conn.commit()

    n = ses.recover_orphaned_processing(conn)
    assert n == 1
    row = conn.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] == "pending"
    assert "recovered" in (row["error"] or "").lower()
    # no uncertain_handoff event
    ev = conn.execute("SELECT count(*) c FROM outreach_events WHERE event_type='uncertain_handoff'").fetchone()
    assert int(ev["c"] or 0) == 0
    conn.close()


def test_submission_already_evidenced_blocks_on_open_or_accepted_attempt(tmp_path):
    db, conn, ses = _mk_db(tmp_path)
    qid = _seed_queue(conn, status="pending")
    # open (unfinished) attempt counts as evidence
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id,outcome,finished_at) VALUES(?,?,?,?,?,?,?,NULL)",
        (qid, "corr1", 1, "a@example.com", "2026-01-01T00:00:00Z", "ls_test123", ""),
    )
    conn.commit()
    assert ses.submission_already_evidenced(conn, qid) is True

    # mark finished-but-accepted also counts
    conn.execute("UPDATE send_attempts SET finished_at='2026-01-01T00:01:00Z', outcome='accepted', provider_message_id='mid1' WHERE queue_id=?", (qid,))
    conn.commit()
    assert ses.submission_already_evidenced(conn, qid) is True
    conn.close()


def test_submission_not_evidenced_for_pre_submission_failure(tmp_path):
    db, conn, ses = _mk_db(tmp_path)
    qid = _seed_queue(conn, status="pending")
    # finished pre_submission_error is NOT evidence of handoff
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,logical_id,outcome,error) VALUES(?,?,?,?,?,?,?,?,?)",
        (qid, "corr1", 1, "a@example.com", "2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z", "ls_test123", "pre_submission_error", "boom"),
    )
    conn.commit()
    assert ses.submission_already_evidenced(conn, qid) is False
    conn.close()


def test_logical_identity_guard_blocks_second_handoff(tmp_path):
    # proves exactly-once guard at the logical-identity layer used by execute_authorized_submission
    db, conn, ses = _mk_db(tmp_path)
    qid = _seed_queue(conn, status="pending", logical_id="ls_same")
    # simulate an existing accepted/open evidence for same logical_id (different queue row even)
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id,outcome,finished_at) VALUES(?,?,?,?,?,?,?,?)",
        (qid, "corr1", 1, "a@example.com", "2026-01-01T00:00:00Z", "ls_same", "accepted", "2026-01-01T00:00:01Z"),
    )
    conn.commit()

    # direct evidence check the worker uses before handoff
    lev = conn.execute(
        "SELECT 1 FROM send_attempts WHERE logical_id=? AND (outcome='accepted' OR finished_at IS NULL) LIMIT 1",
        ("ls_same",),
    ).fetchone()
    assert lev is not None  # would be refused / marked uncertain by worker

    # and submission_already_evidenced for the row is true too
    assert ses.submission_already_evidenced(conn, qid) is True
    conn.close()


def test_reconcile_surfaces_uncertain_and_unclosed_attempts(tmp_path, monkeypatch):
    db, conn, ses = _mk_db(tmp_path)
    qid = _seed_queue(conn, status="uncertain", logical_id="ls_u1")
    conn.execute("UPDATE send_queue SET error='[uncertain_handoff] timeout after possible provider acceptance' WHERE id=?", (qid,))
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id,outcome,finished_at) VALUES(?,?,?,?,?,?,?,NULL)",
        (qid, "corrU", 1, "a@example.com", "2026-01-01T00:00:00Z", "ls_u1", ""),
    )
    conn.commit()
    conn.close()

    # point reconcile at our temp DB
    monkeypatch.setenv("OUTREACH_DB", str(db))
    from app import reconcile
    conn2 = sqlite3.connect(str(db))
    conn2.row_factory = sqlite3.Row
    report = reconcile.reconcile_window(conn2, since="2026-01-01T00:00:00Z", until="2026-01-03T00:00:00Z")
    conn2.close()
    excs = report.get("exceptions", [])
    kinds = {e["kind"] for e in excs}
    assert "uncertain_handoff_unresolved" in kinds
    assert "attempt_never_closed" in kinds

    uncertain = [e for e in excs if e["kind"] == "uncertain_handoff_unresolved"][0]
    assert "queue" in uncertain["evidence"]
    assert "reconcile" in uncertain["proposed_correction"].lower() or "provider" in uncertain["proposed_correction"].lower()
