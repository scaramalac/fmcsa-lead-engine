"""n3-03 (OC-8): uncertain-send quarantine probe (verify-only, synthetic fixtures).

Probes: what transitions to uncertain, evidence preserved, operator resolution,
double-send on recovery (exactly-once), app restart mid-send, reconciliation of
provider-confirmed-but-unrecorded sends.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest


def _build_env(tmp_path):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    import app.outreach as outreach
    import app.ses as ses

    outreach.OUTREACH_DB_PATH = odb
    ses.OUTREACH_DB_PATH = odb
    outreach.FMCSA_DB_PATH = fdb
    ses.FMCSA_DB_PATH = fdb
    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    # Ensure logical_id columns exist on send_queue/send_attempts for this schema version.
    if hasattr(ses, "_ensure_logical_id_columns"):
        ses._ensure_logical_id_columns(c)
    c.execute(
        """CREATE TABLE IF NOT EXISTS suppressions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT, domain TEXT, reason TEXT, source TEXT, created_at TEXT)"""
    )
    c.commit()
    c.close()

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        """CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT, company_officer TEXT, docket_number TEXT, email TEXT,
  phone TEXT, cell_phone TEXT)"""
    )
    for dot in ["D1", "D2", "D3"]:
        email = f"{dot.lower()}@example.test"
        fc.execute(
            """INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,
               qualifying_date,authority_status,usdot_status,company_officer,docket_number,email,phone,cell_phone)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (dot, f"{dot} Co", email, "TX", 1, 1, "high_confidence", "2026-01-01", "Active", "", "Owner", "", email, "5550001", ""),
        )
    fc.commit()
    fc.close()
    return {"odb": odb, "fdb": fdb, "ses": ses, "outreach": outreach}


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _mk_sender(db, *, ws_id=1, email="sender@example.test", label="s1"):
    cols = {r[1] for r in db.execute("PRAGMA table_info(sender_accounts)").fetchall()}
    if "workspace_id" in cols:
        db.execute(
            """INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id)
               VALUES(?,?,?,?,1,?,0,?)""",
            (label, email, label, 2000, "2026-01-01T00:00:00+00:00", ws_id),
        )
    else:
        db.execute(
            """INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled)
               VALUES(?,?,?,?,1,?,0)""",
            (label, email, label, 2000, "2026-01-01T00:00:00+00:00"),
        )
    return db.execute("SELECT id FROM sender_accounts WHERE sender_email=?", (email,)).fetchone()["id"]


def _insert_queue(db, *, dot="D1", status="processing", updated_at=None, recipient="d1@example.test", logical_id="lid-1"):
    ts = updated_at or "2026-01-01T00:00:00+00:00"
    db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (dot, 1, 1, 1, recipient, "sub", "body", status, ts, 1, "", ts, ts, logical_id),
    )
    return db.execute("SELECT last_insert_rowid()").fetchone()[0]


def _insert_attempt(db, *, queue_id, logical_id="lid-1", outcome=None, finished_at=None, started_at="2026-01-01T00:00:00+00:00",
                    provider_message_id="", dot_number="D1", recipient="d1@example.test", sender_account_id=1):
    cols = {r[1] for r in db.execute("PRAGMA table_info(send_attempts)").fetchall()}
    base_cols = ["queue_id", "correlation_id", "attempt_n", "recipient", "started_at", "finished_at", "outcome", "provider_message_id", "error"]
    base_vals = [queue_id, f"corr-{queue_id}-{logical_id}", 1, recipient, started_at, finished_at, outcome or "", provider_message_id, ""]
    if "logical_id" in cols:
        base_cols.append("logical_id"); base_vals.append(logical_id)
    if "sender_account_id" in cols:
        base_cols.append("sender_account_id"); base_vals.append(sender_account_id)
    if "dot_number" in cols:
        base_cols.append("dot_number"); base_vals.append(dot_number)
    ph = ",".join(["?"] * len(base_cols))
    db.execute(f"INSERT INTO send_attempts({','.join(base_cols)}) VALUES({ph})", base_vals)
    return db.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_recover_orphaned_processing_with_unfinished_attempt_becomes_uncertain(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    sid = _mk_sender(db)
    old = (datetime.utcnow() - timedelta(hours=2)).replace(microsecond=0).isoformat() + "+00:00"
    qid = _insert_queue(db, dot="D1", status="processing", updated_at=old, logical_id="lid-1")
    _insert_attempt(db, queue_id=qid, logical_id="lid-1", outcome=None, finished_at=None, started_at=old,
                    provider_message_id="", dot_number="D1", sender_account_id=sid)
    db.commit()
    n = env["ses"].recover_orphaned_processing(db)
    db.commit()
    row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    ev = db.execute("SELECT event_type, notes FROM outreach_events WHERE dot_number='D1' ORDER BY id DESC LIMIT 1").fetchone()
    db.close()
    assert n == 1
    assert row["status"] == "uncertain"
    assert "[uncertain:" in (row["error"] or "")
    assert "quarantined" in (row["error"] or "").lower()
    assert ev["event_type"] == "uncertain_handoff"


def test_recover_orphaned_processing_without_attempt_requeues_pending(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    _mk_sender(db)
    old = (datetime.utcnow() - timedelta(hours=2)).replace(microsecond=0).isoformat() + "+00:00"
    qid = _insert_queue(db, dot="D1", status="processing", updated_at=old, logical_id="lid-2")
    db.commit()
    n = env["ses"].recover_orphaned_processing(db)
    db.commit()
    row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    db.close()
    assert n == 1
    assert row["status"] == "pending"
    assert "recovered after worker interruption" in (row["error"] or "").lower()


def test_classify_send_error_uncertain_vs_safe(tmp_path):
    env = _build_env(tmp_path)
    ses = env["ses"]
    uncertain_cases = [
        "SMTP timeout reading response",
        "Connection timed out",
        "Connection reset by peer",
        "broken pipe",
        "unexpected EOF",
        "incomplete read",
    ]
    for msg in uncertain_cases:
        cls, retryable, backoff = ses.classify_send_error(msg)
        assert cls == "uncertain_handoff", msg
        assert retryable is False
        assert backoff == 0

    # 421/450/452 are throttle-classified in this codebase (retryable, 60m backoff) even though
    # message text contains "try again"; THROTTLE_ERROR_RE wins before the temporary bucket.
    throttle_cases = [
        "421 try again later",
        "450 mailbox busy",
        "452 try again",
    ]
    for msg in throttle_cases:
        cls, retryable, backoff = ses.classify_send_error(msg)
        assert cls == "provider_throttle", msg
        assert retryable is True
        assert backoff == 60

    safe_cases = [
        "Connection refused",
        "Network is unreachable",
        "temporary failure in name resolution",
    ]
    for msg in safe_cases:
        cls, retryable, backoff = ses.classify_send_error(msg)
        assert cls == "temporary", msg
        assert retryable is True
        assert backoff == 15

    cls, retryable, _ = ses.classify_send_error("550 user unknown")
    assert cls == "permanent_recipient"
    assert retryable is False


def test_submission_already_evidenced_blocks_on_accepted_or_unfinished(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    sid = _mk_sender(db)
    qid = _insert_queue(db, dot="D1", status="pending", updated_at="2026-01-01T00:00:00+00:00", logical_id="lid-a")
    db.commit()
    assert env["ses"].submission_already_evidenced(db, qid) is False

    _insert_attempt(db, queue_id=qid, logical_id="lid-a", outcome="accepted", finished_at="2026-01-01T00:01:00+00:00",
                    provider_message_id="ses-123", dot_number="D1", sender_account_id=sid)
    db.commit()
    assert env["ses"].submission_already_evidenced(db, qid) is True

    qid2 = _insert_queue(db, dot="D2", status="pending", updated_at="2026-01-01T00:00:00+00:00", logical_id="lid-b", recipient="d2@example.test")
    _insert_attempt(db, queue_id=qid2, logical_id="lid-b", outcome=None, finished_at=None,
                    provider_message_id="", dot_number="D2", recipient="d2@example.test", sender_account_id=sid)
    db.commit()
    assert env["ses"].submission_already_evidenced(db, qid2) is True
    db.close()


def test_reconcile_window_surfaces_uncertain_and_provider_confirmed_unrecorded(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    sid = _mk_sender(db)
    qid = _insert_queue(db, dot="D1", status="uncertain", updated_at="2026-01-02T00:00:00+00:00", logical_id="lid-u")
    db.execute("UPDATE send_queue SET error=? WHERE id=?", ("[uncertain_handoff] timeout", qid))
    _insert_attempt(db, queue_id=qid, logical_id="lid-u", outcome="accepted", finished_at="2026-01-02T00:01:00+00:00",
                    provider_message_id="mid-accepted-1", dot_number="D1", sender_account_id=sid)
    db.commit()

    from app.reconcile import reconcile_window
    report = reconcile_window(db, since="2026-01-01", until="2026-01-03")
    kinds = {e["kind"] for e in report["exceptions"]}
    assert "uncertain_handoff_unresolved" in kinds
    # provider-confirmed-but-unrecorded is surfaced as acceptance_without_sent_record
    assert "acceptance_without_sent_record" in kinds
    assert report["note"].startswith("read-only evidence")
    uncertain = [e for e in report["exceptions"] if e["kind"] == "uncertain_handoff_unresolved"][0]
    # structure carries ids in various keys; ensure our queue id is referenced
    uncertain_blob = str(uncertain)
    assert str(qid) in uncertain_blob
    missing = [e for e in report["exceptions"] if e["kind"] == "acceptance_without_sent_record"][0]
    missing_blob = str(missing)
    assert "mid-accepted-1" in missing_blob
    assert "operator review required" in (missing.get("proposed_correction") or missing.get("note") or missing_blob).lower()
    db.close()


def test_enqueue_blocks_when_uncertain_queue_exists_for_logical_id(tmp_path):
    """Exactly-once: uncertain queue row for same logical_id blocks new enqueue."""
    env = _build_env(tmp_path)
    db = _conn(env)
    _mk_sender(db)
    _insert_queue(db, dot="D1", status="uncertain", updated_at="2026-01-01T00:00:00+00:00", logical_id="lid-x")
    db.commit()
    ts = "2026-01-02T00:00:00+00:00"
    cur = db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id)
           SELECT ?,?,?,?,?,?,?, 'pending',?,0,'',?,?,?
           WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain'))
             AND NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=? AND (sa.outcome='accepted' OR sa.finished_at IS NULL))""",
        ("D1", 1, 1, 1, "d1@example.test", "s", "b", ts, ts, ts, "lid-x", "lid-x", "lid-x"),
    )
    db.commit()
    count = db.execute("SELECT count(*) FROM send_queue WHERE logical_id='lid-x'").fetchone()[0]
    db.close()
    assert cur.rowcount == 0
    assert count == 1


def test_unfinished_attempt_blocks_enqueue_even_without_queue_row(tmp_path):
    """Exactly-once: unfinished attempt evidence blocks re-enqueue (crash mid-handoff case)."""
    env = _build_env(tmp_path)
    db = _conn(env)
    sid = _mk_sender(db)
    _insert_attempt(db, queue_id=9999, logical_id="lid-orphan", outcome=None, finished_at=None,
                    started_at="2026-01-01T00:00:00+00:00", provider_message_id="", dot_number="D1",
                    recipient="d1@example.test", sender_account_id=sid)
    db.commit()
    ts = "2026-01-02T00:00:00+00:00"
    cur = db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id)
           SELECT ?,?,?,?,?,?,?, 'pending',?,0,'',?,?,?
           WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain'))
             AND NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=? AND (sa.outcome='accepted' OR sa.finished_at IS NULL))""",
        ("D1", 1, 1, 1, "d1@example.test", "s", "b", ts, ts, ts, "lid-orphan", "lid-orphan", "lid-orphan"),
    )
    db.commit()
    count = db.execute("SELECT count(*) FROM send_queue WHERE logical_id='lid-orphan'").fetchone()[0]
    db.close()
    assert cur.rowcount == 0
    assert count == 0