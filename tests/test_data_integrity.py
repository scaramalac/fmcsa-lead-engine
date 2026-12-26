"""QWEN-024: data-integrity invariants (synthetic fixtures, disposable DBs, no network)."""
import os
import sqlite3
from datetime import datetime, timezone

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
    fc.execute(
        "INSERT INTO leads VALUES('D2','D2 Co','d2@example.test','TX',1,1,'high_confidence','2026-01-01','Active','','','','d2@example.test')"
    )
    fc.commit()
    fc.close()
    return {"odb": odb, "fdb": fdb, "ses": ses}


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _pin_permissive_sending(db):
    for k, v in [
        ("sending_policy", "permissive"),
        ("send_start_hour", "0"),
        ("send_end_hour", "23"),
        ("postal_address", "123 Main St"),
        ("sender_email", "t@example.test"),
        ("sender_name", "T"),
    ]:
        db.execute(
            "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)",
            (k, v, "2026-01-01"),
        )
    db.commit()


def _mk_workspace_campaign_sender(db, *, campaign_purpose="recruiting", sender_enabled=1):
    from app import workspaces as ws

    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="o@example.test")
    wsid = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1,status='active' WHERE id=?", (wsid,))
    db.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled) VALUES('t','t@example.test','T',2000,?, '2026-01-01',0)",
        (int(sender_enabled),),
    )
    sid = db.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=? WHERE id=?", (wsid, sid))
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(99,'s',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(900,'t','sub','{{unsubscribe_link}} body','email','2026-01-01','2026-01-01')")
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,1,0,'email',900)")
    cid = ws.create_campaign(db, wsid, "C", campaign_purpose, "o@example.test")
    db.execute(
        "INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)",
        (cid, sid, ws.now_iso()),
    )
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active',sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))
    db.commit()
    return {"ws": ws, "wsid": wsid, "sid": sid, "cid": cid}


def _stub_provider(env, monkeypatch, calls):
    ses = env["ses"]

    def fake_send_email(client, settings, recipient, subject, body, *a, **kw):
        calls.append({"recipient": recipient, "account": kw.get("account")})
        return "mid-fake-1"

    monkeypatch.setattr(ses, "send_email", fake_send_email)
    monkeypatch.setattr(ses, "ses_client", lambda settings: object())
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    import app.clock as clock

    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 6, 16, 15, 0, 0, tzinfo=timezone.utc))


@pytest.mark.xfail(strict=True, reason="proven defect: orphaned rows dispatch; CTO fix pending approval — remove xfail when fix lands")
def test_orphaned_enrollment_queue_row_does_not_dispatch(tmp_path, monkeypatch):
    """Item 1 (proven defect): pending queue row whose enrollment was hard-deleted must NOT dispatch."""
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_permissive_sending(db)
    ctx = _mk_workspace_campaign_sender(db)
    ctx["ws"].enroll_contact(db, ctx["cid"], "D1", "d1@example.test", "o@example.test", sequence_id=99)
    db.commit()
    eid = db.execute("SELECT id FROM enrollments WHERE dot_number='D1'").fetchone()["id"]
    db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id,enrollment_id)
           VALUES('D1',900,99,1,'d1@example.test','sub','Hello {{unsubscribe_link}}','pending','2020-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01','lid-orphan',?,?,?)""",
        (ctx["sid"], ctx["cid"], eid),
    )
    db.commit()
    db.execute("DELETE FROM enrollments WHERE id=?", (eid,))
    db.commit()

    calls = []
    _stub_provider(env, monkeypatch, calls)
    r = env["ses"].process_send_queue(5)

    row = db.execute("SELECT status,error FROM send_queue WHERE logical_id='lid-orphan'").fetchone()
    sent = db.execute("SELECT count(*) c FROM sent_messages WHERE dot_number='D1'").fetchone()["c"]
    db.close()

    assert calls == [], f"provider must not be called for orphaned enrollment row: {calls!r} result={r!r}"
    assert sent == 0
    assert row["status"] != "sent"
    assert row["status"] == "cancelled"
    assert "enrollment" in (row["error"] or "").lower()


def test_duplicate_enrollment_prevention_schema_and_enroll_contact(tmp_path):
    """Item 2: same dot+campaign+contact active scope is prevented (enroll_contact refuses duplicate; row count stays 1)."""
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_permissive_sending(db)
    ctx = _mk_workspace_campaign_sender(db)

    first = ctx["ws"].enroll_contact(db, ctx["cid"], "D1", "d1@example.test", "o@example.test", sequence_id=99)
    db.commit()
    second = ctx["ws"].enroll_contact(db, ctx["cid"], "D1", "d1@example.test", "o@example.test", sequence_id=99)
    db.commit()

    n = db.execute(
        "SELECT count(*) c FROM enrollments WHERE campaign_id=? AND dot_number=? AND lower(contact_email)=lower(?)",
        (ctx["cid"], "D1", "d1@example.test"),
    ).fetchone()["c"]
    db.close()

    assert first["enrollment_id"] == second["enrollment_id"]
    assert first["created"] is True
    assert second["created"] is False
    assert second["reason"] == "duplicate_active_enrollment"
    assert n == 1


def test_duplicate_enrollment_raw_insert_blocked_by_unique_index(tmp_path):
    """Item 2 (schema): raw duplicate insert is rejected by the unique enrollment scope index."""
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_permissive_sending(db)
    ctx = _mk_workspace_campaign_sender(db)
    ctx["ws"].enroll_contact(db, ctx["cid"], "D1", "d1@example.test", "o@example.test", sequence_id=99)
    db.commit()

    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """INSERT INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,cycle,status,step,sequence_id,next_follow_up,owner,enrolled_at,closed_at,close_reason,source,updated_at)
               VALUES(?,?,?,?,1,'active',0,99,NULL,'o@example.test','2026-01-01',NULL,'','manual','2026-01-01')""",
            (ctx["cid"], ctx["wsid"], "D1", "d1@example.test"),
        )
    db.rollback()
    db.close()


def test_pinned_sender_missing_never_substitutes(tmp_path, monkeypatch):
    """Item 3: pinned sender missing at dispatch -> explicit defer, no send, no substitute identity."""
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_permissive_sending(db)
    ctx = _mk_workspace_campaign_sender(db)
    db.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES('other','other@example.test','Other',2000,1,'2026-01-01',0,?)",
        (ctx["wsid"],),
    )
    db.commit()
    other_sid = db.execute("SELECT id FROM sender_accounts WHERE sender_email='other@example.test'").fetchone()["id"]

    db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id)
           VALUES('D1',900,99,1,'d1@example.test','sub','Hello {{unsubscribe_link}}','pending','2020-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01','lid-pin-missing',?,?)""",
        (999999, ctx["cid"]),
    )
    db.commit()

    calls = []
    _stub_provider(env, monkeypatch, calls)
    r = env["ses"].process_send_queue(5)

    row = db.execute("SELECT status,error,sender_account_id FROM send_queue WHERE logical_id='lid-pin-missing'").fetchone()
    msg = db.execute("SELECT count(*) c FROM sent_messages WHERE dot_number='D1'").fetchone()["c"]
    used_other = [c for c in calls if (c.get("account") or {}).get("id") == other_sid]
    db.close()

    assert calls == []
    assert used_other == []
    assert msg == 0
    assert row["status"] == "pending"
    assert "never substituted" in (row["error"] or "").lower()
    assert row["sender_account_id"] == 999999
    assert r["items"][0]["status"] == "deferred"


def test_pinned_sender_disabled_never_substitutes(tmp_path, monkeypatch):
    """Item 3: pinned sender disabled at dispatch -> explicit defer, no send, no substitute identity."""
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_permissive_sending(db)
    ctx = _mk_workspace_campaign_sender(db)
    db.execute("UPDATE sender_accounts SET enabled=0 WHERE id=?", (ctx["sid"],))
    db.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES('other','other@example.test','Other',2000,1,'2026-01-01',0,?)",
        (ctx["wsid"],),
    )
    db.commit()
    db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id)
           VALUES('D1',900,99,1,'d1@example.test','sub','Hello {{unsubscribe_link}}','pending','2020-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01','lid-pin-disabled',?,?)""",
        (ctx["sid"], ctx["cid"]),
    )
    db.commit()

    calls = []
    _stub_provider(env, monkeypatch, calls)
    env["ses"].process_send_queue(5)

    row = db.execute("SELECT status,error,sender_account_id FROM send_queue WHERE logical_id='lid-pin-disabled'").fetchone()
    db.close()
    assert calls == []
    assert row["status"] == "pending"
    assert "never substituted" in (row["error"] or "").lower()
    assert row["sender_account_id"] == ctx["sid"]


def test_cancelled_rows_are_immutable_across_enqueue_and_dispatch(tmp_path, monkeypatch):
    """Item 4: cancelled queue row must never transition back to pending/sent by enqueue or dispatch."""
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_permissive_sending(db)
    ctx = _mk_workspace_campaign_sender(db)
    ctx["ws"].enroll_contact(db, ctx["cid"], "D1", "d1@example.test", "o@example.test", sequence_id=99)
    db.execute("UPDATE enrollments SET next_follow_up='2020-01-01' WHERE campaign_id=?", (ctx["cid"],))
    db.commit()

    db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id,enrollment_id)
           VALUES('D1',900,99,1,'d1@example.test','sub','Hello {{unsubscribe_link}}','cancelled','2020-01-01T00:00:00Z',0,'operator cancelled','2026-01-01','2026-01-01','lid-cancelled',?,?,(SELECT id FROM enrollments WHERE dot_number='D1'))""",
        (ctx["sid"], ctx["cid"]),
    )
    db.commit()

    calls = []
    _stub_provider(env, monkeypatch, calls)
    enq = env["ses"].enqueue_due_enrollment_steps(batch=10)
    disp = env["ses"].process_send_queue(5)

    row = db.execute("SELECT status,error,attempts FROM send_queue WHERE logical_id='lid-cancelled'").fetchone()
    rows = db.execute("SELECT logical_id,status FROM send_queue WHERE dot_number='D1' AND campaign_id=?", (ctx["cid"],)).fetchall()
    by_lid = {r["logical_id"]: r["status"] for r in rows}
    db.close()

    assert calls == []
    assert row["status"] == "cancelled"
    assert row["error"] == "operator cancelled"
    assert row["attempts"] == 0
    # The cancelled row itself must never transition back to pending/sent.
    assert by_lid.get("lid-cancelled") == "cancelled"
    assert "sent" not in by_lid.values()
    assert isinstance(enq, dict)
    assert isinstance(disp, dict)
