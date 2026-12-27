"""QWEN-047: uncertain-state reconciliation regressions (synthetic, no network).

Contract (CTO-narrowed): read-only reconciliation is deliberate safety design.
- uncertain arises only from ambiguity class (timeout/reset/broken-pipe/EOF/incomplete)
- uncertain rows never auto-retried/rescheduled by any path
- recover_orphaned_processing: unfinished attempt => uncertain; no attempt started => pending requeue
- reconcile_window surfaces unresolved uncertain rows as uncertain_handoff_unresolved (escalation surface)
- invariant: no code path mutates uncertain -> sent/failed outside operator-visible flows
"""
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
    ses._ensure_logical_id_columns(c)
    c.close()

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        """CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT, company_officer TEXT, docket_number TEXT, email TEXT)"""
    )
    fc.execute(
        "INSERT INTO leads VALUES('D1','D1 Co','d1@example.test','TX',1,1,'high_confidence','2026-01-01','Active','','','','d1@example.test')"
    )
    fc.commit()
    fc.close()
    return {"odb": odb, "fdb": fdb, "ses": ses}


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _pin_settings(db):
    for k, v in [
        ("sending_policy", "permissive"),
        ("send_start_hour", "0"),
        ("send_end_hour", "23"),
        ("postal_address", "123 Main St"),
        ("sender_email", "t@example.test"),
        ("sender_name", "T"),
    ]:
        db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, "2026-01-01"))
    db.commit()


def _mk_sender_workspace_campaign(db):
    from app import workspaces as ws

    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="o@example.test")
    wsid = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1,status='active' WHERE id=?", (wsid,))
    db.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES('t','t@example.test','T',2000,1,'2026-01-01',0,?)",
        (wsid,),
    )
    sid = db.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(99,'s',1,'2026-01-01','2026-01-01')")
    db.execute(
        "INSERT OR IGNORE INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(900,'t','sub','Hello {{unsubscribe_link}}','email','2026-01-01','2026-01-01')"
    )
    db.execute("INSERT OR IGNORE INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,1,0,'email',900)")
    cid = ws.create_campaign(db, wsid, "C", "recruiting", "o@example.test")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active',sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))
    db.commit()
    return {"wsid": wsid, "sid": sid, "cid": cid}


def _insert_queue(db, *, logical_id, status="pending", sender_account_id, campaign_id, attempts=0, error="", scheduled_at="2020-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z", enrollment_id=None):
    cols = "dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id,enrollment_id"
    db.execute(
        f"""INSERT INTO send_queue({cols})
           VALUES('D1',900,99,1,'d1@example.test','sub','Hello {{unsubscribe_link}}',?,?,?,?,?,'2026-01-01T00:00:00Z',?,?,?,?)""",
        (status, scheduled_at, attempts, error, updated_at, logical_id, sender_account_id, campaign_id, enrollment_id),
    )
    db.commit()
    return db.execute("SELECT id FROM send_queue WHERE logical_id=?", (logical_id,)).fetchone()["id"]


def _stub_dispatch(env, monkeypatch, *, send_side_effect=None, send_return="mid-fake-1", now=None):
    ses = env["ses"]
    calls = []

    def fake_send_email(client, settings, recipient, subject, body, *a, **kw):
        calls.append({"recipient": recipient, "subject": subject})
        if send_side_effect is not None:
            raise send_side_effect
        return send_return

    monkeypatch.setattr(ses, "send_email", fake_send_email)
    monkeypatch.setattr(ses, "ses_client", lambda settings: object())
    monkeypatch.setattr(ses, "validate_domain_for_sending", lambda conn, domain: (True, ""))
    monkeypatch.setattr(ses, "recipient_valid", lambda email: True)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    import app.clock as clock

    fixed = now or datetime(2026, 6, 16, 15, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)
    return calls


def test_uncertain_arises_only_from_ambiguity_class_not_clean_success_or_failure(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    ses = env["ses"]

    # (1a) ambiguity class tokens => uncertain_handoff, not retryable
    for msg in [
        "timeout while sending",
        "request timed out",
        "connection reset by peer",
        "broken pipe",
        "unexpected EOF",
        "incomplete response",
        "read timed out / reset by peer",
    ]:
        cls, retryable, backoff = ses.classify_send_error(msg)
        assert cls == "uncertain_handoff", msg
        assert retryable is False
        assert backoff == 0

    # clean/non-ambiguous failures must NOT classify as uncertain
    assert ses.classify_send_error("550 mailbox not found")[0] == "permanent_recipient"
    assert ses.classify_send_error("535 authentication failed")[0] == "auth_config"
    assert ses.classify_send_error("throttling rate limit exceeded")[0] == "provider_throttle"
    assert ses.classify_send_error("connection refused")[0] == "temporary"
    assert ses.classify_send_error("database is locked")[0] == "database"
    assert ses.classify_send_error("")[0] == "unknown"
    for msg in ["mailbox not found", "connection refused", "throttling", "authentication failed", "database is locked", "something odd"]:
        assert ses.classify_send_error(msg)[0] != "uncertain_handoff"

    # (1b) behavior: ambiguity exception => uncertain quarantined; clean success => sent; clean failures => not uncertain
    cases = [
        ("ambig", RuntimeError("connection reset by peer")),
        ("ok", None),
        ("perm", RuntimeError("550 mailbox not found")),
        ("temp", RuntimeError("421 try again later")),
    ]
    outcomes = {}
    for name, exc in cases:
        db = _conn(env)
        _pin_settings(db)
        ctx = _mk_sender_workspace_campaign(db)
        lid = f"lid-{name}"
        _insert_queue(db, logical_id=lid, sender_account_id=ctx["sid"], campaign_id=ctx["cid"])
        _stub_dispatch(env, monkeypatch, send_side_effect=exc)
        ses.process_send_queue(5)
        row = db.execute("SELECT status,error,scheduled_at,attempts FROM send_queue WHERE logical_id=?", (lid,)).fetchone()
        outcomes[name] = dict(row)
        db.execute("DELETE FROM send_queue WHERE logical_id=?", (lid,))
        db.execute("DELETE FROM sent_messages")
        db.execute("DELETE FROM send_attempts")
        db.commit()
        db.close()

    assert outcomes["ambig"]["status"] == "uncertain"
    assert "uncertain_handoff" in (outcomes["ambig"]["error"] or "")
    assert outcomes["ok"]["status"] == "sent"
    # clean failures: never uncertain, never silently "sent" as ambiguous success
    assert outcomes["perm"]["status"] in {"failed", "cancelled", "pending"}
    assert outcomes["perm"]["status"] != "uncertain"
    assert outcomes["temp"]["status"] in {"failed", "cancelled", "pending"}
    assert outcomes["temp"]["status"] != "uncertain"


def test_uncertain_rows_never_auto_retried_or_rescheduled(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    ctx = _mk_sender_workspace_campaign(db)
    qid = _insert_queue(
        db,
        logical_id="lid-uncertain",
        status="uncertain",
        sender_account_id=ctx["sid"],
        campaign_id=ctx["cid"],
        attempts=1,
        error="[uncertain_handoff] timeout after possible acceptance",
        scheduled_at="2020-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    db.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,logical_id) VALUES(?,?,?,?,?,?)",
        (qid, "corr1", 1, "d1@example.test", "2026-01-01T00:00:00Z", "lid-uncertain"),
    )
    db.commit()
    before = dict(db.execute("SELECT status,error,scheduled_at,attempts,updated_at FROM send_queue WHERE id=?", (qid,)).fetchone())
    db.close()

    calls = _stub_dispatch(env, monkeypatch)
    ses = env["ses"]
    # dispatch only claims pending
    r = ses.process_send_queue(10)
    # orphan recovery only touches processing
    n = ses.recover_orphaned_processing()
    # enqueue cycle must not mutate existing uncertain row
    ses.enqueue_due_enrollment_steps(batch=10)

    db = _conn(env)
    after = dict(db.execute("SELECT status,error,scheduled_at,attempts FROM send_queue WHERE id=?", (qid,)).fetchone())
    db.close()

    assert calls == []
    assert after == {k: before[k] for k in ["status", "error", "scheduled_at", "attempts"]}
    assert after["status"] == "uncertain"
    assert isinstance(r, dict)
    assert n == 0


def test_recover_orphaned_processing_quarantines_unfinished_attempt_vs_requeues_no_attempt(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    ctx = _mk_sender_workspace_campaign(db)

    old = (datetime.utcnow() - timedelta(minutes=45)).isoformat(timespec="seconds") + "Z"
    # stale processing WITH unfinished attempt => uncertain quarantine
    q_unfinished = _insert_queue(db, logical_id="lid-mid", status="processing", sender_account_id=ctx["sid"], campaign_id=ctx["cid"], updated_at=old, error="in flight")
    db.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,logical_id) VALUES(?,?,?,?,?,?,?)",
        (q_unfinished, "corr-mid", 1, "d1@example.test", old, None, "lid-mid"),
    )
    # stale processing with NO attempt started => safe requeue to pending
    q_no_attempt = _insert_queue(db, logical_id="lid-noattempt", status="processing", sender_account_id=ctx["sid"], campaign_id=ctx["cid"], updated_at=old, error="picked")
    # stale processing with FINISHED attempt (should not be treated as unfinished) => safe requeue
    q_finished = _insert_queue(db, logical_id="lid-finished", status="processing", sender_account_id=ctx["sid"], campaign_id=ctx["cid"], updated_at=old, error="picked")
    db.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,outcome,logical_id) VALUES(?,?,?,?,?,?,?,?)",
        (q_finished, "corr-fin", 1, "d1@example.test", old, old, "accepted", "lid-finished"),
    )
    db.commit()
    db.close()

    n = env["ses"].recover_orphaned_processing()
    assert n >= 2

    db = _conn(env)
    mid = dict(db.execute("SELECT status,error FROM send_queue WHERE id=?", (q_unfinished,)).fetchone())
    noatt = dict(db.execute("SELECT status,error FROM send_queue WHERE id=?", (q_no_attempt,)).fetchone())
    fin = dict(db.execute("SELECT status,error FROM send_queue WHERE id=?", (q_finished,)).fetchone())
    db.close()

    # exact distinction: unfinished attempt => uncertain quarantine
    assert mid["status"] == "uncertain"
    assert "uncertain" in (mid["error"] or "").lower()
    assert "quarantined" in (mid["error"] or "").lower()
    # no attempt started => safe requeue to pending (not uncertain)
    assert noatt["status"] == "pending"
    assert "recovered after worker interruption" in (noatt["error"] or "").lower()
    assert noatt["status"] != "uncertain"
    # finished attempt is not "unfinished" => must not be quarantined as uncertain
    assert fin["status"] != "uncertain"


def test_reconcile_window_surfaces_unresolved_uncertain_rows(tmp_path):
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    ctx = _mk_sender_workspace_campaign(db)
    _insert_queue(
        db,
        logical_id="lid-u1",
        status="uncertain",
        sender_account_id=ctx["sid"],
        campaign_id=ctx["cid"],
        attempts=1,
        error="[uncertain_handoff] timeout after possible provider acceptance",
        updated_at="2026-06-16T14:00:00Z",
    )

    from app.reconcile import reconcile_window

    report = reconcile_window(db, since="2026-06-16T00:00:00Z", until="2026-06-16T23:59:59Z")
    exc = report["exceptions"]
    kinds = [e["kind"] for e in exc]
    uncertain = [e for e in exc if e["kind"] == "uncertain_handoff_unresolved"]

    assert "uncertain_handoff_unresolved" in kinds
    assert len(uncertain) == 1
    assert uncertain[0]["source"] == "send_queue"
    assert uncertain[0]["observed"] == "quarantined"
    assert "lid-" not in uncertain[0].get("evidence", "")  # evidence is human-facing; queue id/recipient present
    assert "d1@example.test" in uncertain[0].get("evidence", "")
    corr = (uncertain[0].get("proposed_correction") or "").lower()
    assert ("manual" in corr) or ("operator" in corr) or ("review" in corr)
    assert report["note"].startswith("read-only evidence")
    # reconcile_window must not mutate the row
    row = db.execute("SELECT status FROM send_queue WHERE logical_id='lid-u1'").fetchone()
    db.close()
    assert row["status"] == "uncertain"


def test_invariant_no_code_path_mutates_uncertain_to_sent_or_failed_outside_operator_flows():
    """Static invariant: no send_queue status transition moves uncertain -> sent/failed/retried in app code."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    py_files = sorted(app_dir.glob("*.py"))

    offenders = []
    for p in py_files:
        src = p.read_text(encoding="utf-8", errors="ignore")
        lower = src.lower()
        # no SQL/update that sets sent while targeting uncertain
        if "status='sent'" in lower and "uncertain" in lower:
            # allow mentions in comments/strings only if not an update; flag conservative
            for i, line in enumerate(src.splitlines(), 1):
                ll = line.lower()
                if "status='sent'" in ll and "uncertain" in ll:
                    offenders.append(f"{p.name}:{i}:{line.strip()}")
        # no update setting failed/cancelled/pending that also references uncertain as source state
        for needle in ["status='failed'", "status='cancelled'", "status='pending'"]:
            if needle in lower and "uncertain" in lower:
                for i, line in enumerate(src.splitlines(), 1):
                    ll = line.lower()
                    if needle in ll and "uncertain" in ll and "update send_queue" in ll:
                        offenders.append(f"{p.name}:{i}:{line.strip()}")
        # explicit guard: no "WHERE status='uncertain'" paired with a SET to sent/failed
        if "where status='uncertain'" in lower or 'where status="uncertain"' in lower:
            for i, line in enumerate(src.splitlines(), 1):
                ll = line.lower()
                if "where" in ll and "uncertain" in ll and ("set status='sent'" in ll or "set status='failed'" in ll):
                    offenders.append(f"{p.name}:{i}:{line.strip()}")

    # reconcile module must remain read-only (no SQL mutations)
    reconcile_src = (app_dir / "reconcile.py").read_text(encoding="utf-8", errors="ignore")
    lower_src = reconcile_src.lower()
    mutating = []
    for i, line in enumerate(reconcile_src.splitlines(), 1):
        ll = line.strip().lower()
        if ll.startswith((chr(34)*3, chr(39)*3, "#")):
            continue
        for kw in ["update ", "insert into ", "delete from "]:
            if kw in ll:
                mutating.append(f"reconcile.py:{i}:{line.strip()}")
    assert mutating == [], "reconcile.py must remain read-only; found mutating statements:\n" + "\n".join(mutating)
    assert "read-only evidence" in lower_src

    assert offenders == [], "found code mutating uncertain to sent/failed/retried:\n" + "\n".join(offenders)
