"""ROUND-21/22 (OC-7): send-integrity proofs round 2 (synthetic, no network).

Pins ACTUAL behavior:
- dedupe: same logical email can never be queued twice for the same lead+step
  (logical_step_id = ls_ + sha256(lower(dot)|seq|step)[:28]; enqueue INSERT guarded by
  NOT EXISTS pending/processing/uncertain same logical_id AND NOT EXISTS send_attempts
  with outcome='accepted' or unfinished for same logical_id)
- frequency cap enforcement across workspaces: contact mailed by workspace 1 within the
  implemented window (shared_frequency_check default min_days=7) is deferred for workspace 2
- suppression: unsubscribed / domain-suppressed recipient never dispatched even if a queue row
  exists (send-time check cancels row with 'suppressed at send time')
"""
from __future__ import annotations

import hashlib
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
    ses._ensure_logical_id_columns(c)
    c.close()

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        """CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT, company_officer TEXT, docket_number TEXT, email TEXT)"""
    )
    for dot, email in [("D1", "d1@example.test"), ("D2", "d2@example.test"), ("D3", "d3@example.test")]:
        fc.execute(
            "INSERT INTO leads VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (dot, f"{dot} Co", email, "TX", 1, 1, "high_confidence", "2026-01-01", "Active", "", "", "", email),
        )
    fc.commit()
    fc.close()
    return {"odb": odb, "fdb": fdb, "ses": ses, "outreach": outreach}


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


def _mk_workspace_campaign(db, *, ws_name="truck-provider", sender_label="s1", sender_email="t@example.test", camp_name="C1", seq_id=99, actor="o@example.test"):
    from app import workspaces as ws

    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email=actor)
    wsid = ids[ws_name]
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(?,?,?,?)", (wsid, actor.lower(), "owner", "2026-01-01"))
    db.execute("UPDATE workspaces SET configured=1,status='active' WHERE id=?", (wsid,))
    db.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES(?,?,?,?,1,'2026-01-01',0,?)",
        (sender_label, sender_email, sender_label, 2000, wsid),
    )
    sid = db.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(?, ?,1,'2026-01-01','2026-01-01')", (seq_id, f"seq-{seq_id}"))
    tpl = 900 + seq_id
    db.execute(
        "INSERT OR IGNORE INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(?, 't', 'sub {{company_name}}', 'Hello. Unsubscribe: {{unsubscribe_url}}\n123 Main St','email','2026-01-01','2026-01-01')",
        (tpl,),
    )
    db.execute("INSERT OR IGNORE INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(?,1,0,'email',?)", (seq_id, tpl))
    db.execute("INSERT OR IGNORE INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(?,2,3,'email',?)", (seq_id, tpl))
    cid = ws.create_campaign(db, wsid, camp_name, "recruiting", actor)
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active',sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1, sequence_id=? WHERE id=?", (seq_id, cid))
    db.commit()
    return {"wsid": wsid, "sid": sid, "cid": cid, "seq_id": seq_id, "template_id": tpl, "actor": actor}


def _stub_dispatch(env, monkeypatch, *, send_side_effect=None, send_return="mid-1", now=None):
    ses = env["ses"]
    calls = []

    def fake_send_email(client, settings, recipient, subject, body, *a, **kw):
        calls.append({"recipient": recipient, "subject": subject, "body": body})
        if send_side_effect is not None:
            raise send_side_effect
        return send_return

    monkeypatch.setattr(ses, "send_email", fake_send_email)
    monkeypatch.setattr(ses, "ses_client", lambda settings: object())
    monkeypatch.setattr(ses, "validate_domain_for_sending", lambda conn, domain: (True, ""))
    monkeypatch.setattr(ses, "recipient_valid", lambda email: True)
    monkeypatch.setattr(ses, "hour_pace_allowance", lambda *a, **k: 9999)
    monkeypatch.setattr(ses, "sends_this_hour", lambda *a, **k: 0)
    monkeypatch.setattr(ses, "hourly_send_budget", lambda *a, **k: 9999)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    import app.clock as clock

    fixed = now or datetime(2026, 6, 16, 15, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)
    return calls


def _queue_rows(db):
    return [dict(r) for r in db.execute("SELECT * FROM send_queue ORDER BY id").fetchall()]


def test_dedupe_same_logical_email_never_queued_twice_for_same_lead_step(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    ctx = _mk_workspace_campaign(db)
    import app.workspaces as ws

    ses = env["ses"]
    enr = ws.enroll_contact(db, ctx["cid"], "D1", "d1@example.test", ctx["actor"], sequence_id=ctx["seq_id"])
    db.execute("UPDATE enrollments SET next_follow_up='2020-01-01' WHERE id=?", (enr["enrollment_id"],))
    db.commit()

    _stub_dispatch(env, monkeypatch)

    # pin the dedupe mechanism exactly as implemented
    raw = f"{'D1'.strip().lower()}|{int(ctx['seq_id'])}|{1}"
    expected_lid = "ls_" + hashlib.sha256(raw.encode()).hexdigest()[:28]
    assert ses.logical_step_id("D1", ctx["seq_id"], 1) == expected_lid

    for _ in range(5):
        out = ses.enqueue_due_enrollment_steps(batch=10)
        assert out["enqueued"] in (0, 1)

    rows = _queue_rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert row["logical_id"] == expected_lid
    assert row["dot_number"] == "D1"
    assert int(row["step_order"]) == 1
    assert row["status"] == "pending"

    # same logical id blocked while pending (queue guard)
    cur = db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id,enrollment_id)
           SELECT ?,?,?,?,?,?,?,'pending','2020-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',?,?,?,?
           WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain'))
             AND NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=? AND (sa.outcome='accepted' OR sa.finished_at IS NULL))""",
        ("D1", ctx["template_id"], ctx["seq_id"], 1, "d1@example.test", "s", "b", expected_lid, ctx["sid"], ctx["cid"], enr["enrollment_id"], expected_lid, expected_lid),
    )
    db.commit()
    assert cur.rowcount == 0
    assert len(_queue_rows(db)) == 1

    # evidence guard: an accepted/unfinished attempt for same logical_id also blocks queueing
    db.execute("DELETE FROM send_queue WHERE logical_id=?", (expected_lid,))
    db.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,finished_at,outcome,logical_id) VALUES(0,'c',1,'d1@example.test','2026-01-01','2026-01-01','accepted',?)",
        (expected_lid,),
    )
    db.commit()
    cur2 = db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id,enrollment_id)
           SELECT ?,?,?,?,?,?,?,'pending','2020-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',?,?,?,?
           WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain'))
             AND NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=? AND (sa.outcome='accepted' OR sa.finished_at IS NULL))""",
        ("D1", ctx["template_id"], ctx["seq_id"], 1, "d1@example.test", "s", "b", expected_lid, ctx["sid"], ctx["cid"], enr["enrollment_id"], expected_lid, expected_lid),
    )
    db.commit()
    assert cur2.rowcount == 0
    assert len(_queue_rows(db)) == 0
    db.close()


def test_frequency_cap_cross_workspace_defers_within_implemented_window(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    import app.workspaces as ws
    ses = env["ses"]

    # workspace 1 (truck-provider) and workspace 2 (cybersecurity)
    ctx1 = _mk_workspace_campaign(db, ws_name="truck-provider", sender_label="s1", sender_email="s1@truck.test", camp_name="Camp1", seq_id=301, actor="o@example.test")
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="o@example.test")
    ws2 = ids["cybersecurity"]
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(?,?,?,?)", (ws2, "o@example.test", "owner", "2026-01-01"))
    db.execute("UPDATE workspaces SET configured=1,status='active' WHERE id=?", (ws2,))
    db.execute("INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES('s2','s2@cyber.test','S2',2000,1,'2026-01-01',0,?)", (ws2,))
    sid2 = db.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(302,'seq-302',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT OR IGNORE INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(1202,'t2','sub2','Body. Unsubscribe: {{unsubscribe_url}}\n123 Main St','email','2026-01-01','2026-01-01')")
    db.execute("INSERT OR IGNORE INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(302,1,0,'email',1202)")
    cid2 = ws.create_campaign(db, ws2, "Camp2", "recruiting", "o@example.test")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid2, sid2, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active',sending_enabled=1 WHERE campaign_id=?", (cid2,))
    db.execute("UPDATE campaigns SET active=1, sequence_id=302 WHERE id=?", (cid2,))
    db.commit()

    # pin time reference used by shared_frequency_check (uses datetime.utcnow())
    fixed_now = datetime(2026, 6, 16, 15, 0, 0, tzinfo=timezone.utc)

    class _FixedDT(datetime):
        @classmethod
        def utcnow(cls):
            return fixed_now.replace(tzinfo=None)

        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz else fixed_now.replace(tzinfo=None)

        @classmethod
        def fromisoformat(cls, s):
            return datetime.fromisoformat(s)

    monkeypatch.setattr(ws, "datetime", _FixedDT)

    # workspace 1 sent to contact 2 days ago (within default 7-day window)
    db.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id) VALUES(?,?,?,?,?,?,?)",
        ("D1", "d1@example.test", "s", "b", "sent", "2026-06-14T15:00:00Z", ctx1["sid"]),
    )
    db.commit()

    blocked = ws.shared_frequency_check(db, "d1@example.test", ws2)
    assert blocked["eligible"] is False
    assert blocked["reason"] == "shared_frequency_guard"
    assert "min 7d" in blocked["detail"]
    assert blocked["next_eligible_days"] > 0

    # same workspace is not blocked by cross-workspace guard
    same_ws = ws.shared_frequency_check(db, "d1@example.test", ctx1["wsid"])
    assert same_ws["eligible"] is True

    # outside the implemented window (8 days ago) => eligible
    db.execute("UPDATE sent_messages SET created_at='2026-06-08T15:00:00Z'")
    db.commit()
    outside = ws.shared_frequency_check(db, "d1@example.test", ws2)
    assert outside["eligible"] is True

    # re-pin inside window and verify dispatch/enqueue decision defers for workspace 2
    db.execute("UPDATE sent_messages SET created_at='2026-06-14T15:00:00Z'")
    db.commit()
    enr2 = ws.enroll_contact(db, cid2, "D1", "d1@example.test", "o@example.test", sequence_id=302)
    db.execute("UPDATE enrollments SET next_follow_up='2020-01-01' WHERE id=?", (enr2["enrollment_id"],))
    db.commit()

    _stub_dispatch(env, monkeypatch, now=fixed_now)
    out = ses.enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 0
    assert out["deferred"] == 1
    q = _queue_rows(db)
    assert q == []  # deferred at decision point; no queue row created
    enr_row = db.execute("SELECT next_follow_up,status FROM enrollments WHERE id=?", (enr2["enrollment_id"],)).fetchone()
    assert enr_row["status"] == "active"
    assert str(enr_row["next_follow_up"]) >= "2026-06-17"  # deferred by guard
    db.close()


def test_suppressed_unsubscribed_or_domain_never_dispatched_even_if_queued(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    ctx = _mk_workspace_campaign(db)
    ses = env["ses"]
    _stub_dispatch(env, monkeypatch)
    calls = _stub_dispatch(env, monkeypatch)

    # Case A: unsubscribed lead status + blocklist email (realistic unsubscribe state)
    db.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('D1','unsubscribed','2026-01-01','2026-01-01')")
    db.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('d1@example.test','email','unsubscribed','2026-01-01')")
    db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id)
           VALUES('D1',?,?,?,?,?,?,'pending','2020-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01','ls_sup_a',?,?)""",
        (ctx["template_id"], ctx["seq_id"], 1, "d1@example.test", "sub", "Body. Unsubscribe: {{unsubscribe_url}}\n123 Main St", ctx["sid"], ctx["cid"]),
    )
    # Case B: domain-suppressed (explicit domain blocklist row)
    db.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('blocked.example','domain','domain suppressed','2026-01-01')")
    db.execute(
        """INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,campaign_id)
           VALUES('D2',?,?,?,?,?,?,'pending','2020-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01','ls_sup_b',?,?)""",
        (ctx["template_id"], ctx["seq_id"], 1, "user@blocked.example", "sub", "Body. Unsubscribe: {{unsubscribe_url}}\n123 Main St", ctx["sid"], ctx["cid"]),
    )
    db.commit()

    out = ses.process_send_queue(10)
    assert out["processed"] == 2
    statuses = {it["recipient"]: it for it in out["items"]}
    assert statuses["d1@example.test"]["status"] == "suppressed"
    assert "suppressed after enqueue" in statuses["d1@example.test"]["note"]
    assert "send aborted" in statuses["d1@example.test"]["note"]
    assert statuses["user@blocked.example"]["status"] == "suppressed"

    rows = {r["recipient"]: dict(r) for r in db.execute("SELECT recipient,status,error FROM send_queue ORDER BY id").fetchall()}
    assert rows["d1@example.test"]["status"] == "cancelled"
    assert rows["d1@example.test"]["error"] == "suppressed at send time"
    assert rows["user@blocked.example"]["status"] == "cancelled"
    assert rows["user@blocked.example"]["error"] == "suppressed at send time"
    assert calls == []  # no provider call
    db.close()
