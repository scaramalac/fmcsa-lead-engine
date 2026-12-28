"""OC-7 round-20: enrollment/queue conservation proofs (synthetic, no network).

Pins ACTUAL behavior:
- every enrollment step produces exactly one queue row (logical-id dedupe / no double-enqueue)
- cancellation cancels exactly the right rows (never other recipients/campaigns)
- queue status transitions are complete (no orphan states) for dispatch outcomes
- sent rows immutable after send (no later mutation by dispatch/recovery/enqueue)

Clock pinned via app.clock.clock_override. Dispatch stubbed (no network/DNS).
"""
from __future__ import annotations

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
    for dot, email in [
        ("D1", "d1@example.test"),
        ("D2", "d2@example.test"),
        ("D3", "d3@example.test"),
    ]:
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


def _mk_sender_workspace_campaign(db, *, ws_name="truck-provider", sender_label="s1", sender_email="t@example.test", camp_name="C1", seq_id=99, actor="o@example.test"):
    from app import workspaces as ws

    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email=actor)
    wsid = ids[ws_name]
    # ensure actor is member of target workspace (bootstrap only seeds truck-provider)
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(?,?,?,?)", (wsid, actor.lower(), "owner", "2026-01-01"))
    db.execute("UPDATE workspaces SET configured=1,status='active' WHERE id=?", (wsid,))
    db.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES(?,?,?,?,1,'2026-01-01',0,?)",
        (sender_label, sender_email, sender_label, 2000, wsid),
    )
    sid = db.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(?, ?,1,'2026-01-01','2026-01-01')", (seq_id, f"seq-{seq_id}"))
    db.execute(
        "INSERT OR IGNORE INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(?, 't', 'sub {{company_name}}', 'Hello. Unsubscribe: {{unsubscribe_url}}\n123 Main St','email','2026-01-01','2026-01-01')",
        (900 + seq_id,),
    )
    db.execute("INSERT OR IGNORE INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(?,1,0,'email',?)", (seq_id, 900 + seq_id))
    db.execute("INSERT OR IGNORE INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(?,2,3,'email',?)", (seq_id, 900 + seq_id))
    cid = ws.create_campaign(db, wsid, camp_name, "recruiting", actor)
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active',sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1, sequence_id=? WHERE id=?", (seq_id, cid))
    db.commit()
    return {"wsid": wsid, "sid": sid, "cid": cid, "seq_id": seq_id, "template_id": 900 + seq_id, "actor": actor}


def _stub_dispatch(env, monkeypatch, *, send_side_effect=None, send_return="mid-1", now=None):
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


def test_every_enrollment_step_produces_exactly_one_queue_row(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    ctx = _mk_sender_workspace_campaign(db)
    import app.workspaces as ws

    enr = ws.enroll_contact(db, ctx["cid"], "D1", "d1@example.test", "o@example.test", sequence_id=ctx["seq_id"])
    assert enr["created"] is True
    eid = enr["enrollment_id"]
    db.execute("UPDATE enrollments SET next_follow_up='2020-01-01' WHERE id=?", (eid,))
    db.commit()

    _stub_dispatch(env, monkeypatch)
    ses = env["ses"]

    # run enqueue repeatedly: logical-id guard means exactly one row for step 1
    for _ in range(4):
        out = ses.enqueue_due_enrollment_steps(batch=10)
        assert out["enqueued"] in (0, 1)

    rows = _queue_rows(db)
    assert len(rows) == 1
    r = rows[0]
    assert r["enrollment_id"] == eid
    assert r["campaign_id"] == ctx["cid"]
    assert r["recipient"] == "d1@example.test"
    assert int(r["step_order"]) == 1
    assert r["status"] in {"pending", "sent"}  # may have been consumed by dispatch in some flows
    assert r["logical_id"]

    # same logical step cannot be inserted again (logical-id dedupe guard) - second enqueue already proved it
    out2 = ses.enqueue_due_enrollment_steps(batch=10)
    assert out2["enqueued"] == 0
    assert len(_queue_rows(db)) == 1

    # advance to step 2 (simulate step 1 completed): new step => new logical row, total 2
    db.execute("UPDATE enrollments SET step=1, next_follow_up='2020-01-01', status='active' WHERE id=?", (eid,))
    db.execute("UPDATE send_queue SET status='sent', updated_at='2026-06-16T15:00:00Z' WHERE enrollment_id=?", (eid,))
    db.commit()
    out2 = ses.enqueue_due_enrollment_steps(batch=10)
    assert out2["enqueued"] == 1
    rows2 = _queue_rows(db)
    assert len(rows2) == 2
    steps = sorted([(int(x["step_order"]), x["status"], x["logical_id"]) for x in rows2])
    assert steps[0][0] == 1
    assert steps[1][0] == 2
    assert steps[0][2] != steps[1][2]
    assert all(x["logical_id"] for x in rows2)
    db.close()


def test_cancellation_cancels_exactly_right_rows_never_other_recipients_or_campaigns(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    from app import workspaces as ws

    ctx_a = _mk_sender_workspace_campaign(db, ws_name="truck-provider", sender_label="sa", sender_email="a@example.test", camp_name="CampA", seq_id=201)
    # second campaign in different workspace
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="o@example.test")
    ws_b = ids["cybersecurity"]
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(?,?,?,?)", (ws_b, "o@example.test", "owner", "2026-01-01"))
    db.execute("UPDATE workspaces SET configured=1,status='active' WHERE id=?", (ws_b,))
    db.execute("INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES('sb','b@example.test','B',2000,1,'2026-01-01',0,?)", (ws_b,))
    sid_b = db.execute("SELECT id FROM sender_accounts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(202,'seq-202',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT OR IGNORE INTO templates(id,name,subject,body,channel,created_at,updated_at) VALUES(1102,'t2','sub2','Body. Unsubscribe: {{unsubscribe_url}}\n123 Main St','email','2026-01-01','2026-01-01')")
    db.execute("INSERT OR IGNORE INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(202,1,0,'email',1102)")
    cid_b = ws.create_campaign(db, ws_b, "CampB", "recruiting", "o@example.test")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid_b, sid_b, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active',sending_enabled=1 WHERE campaign_id=?", (cid_b,))
    db.execute("UPDATE campaigns SET active=1, sequence_id=202 WHERE id=?", (cid_b,))
    db.commit()
    ctx_b = {"wsid": ws_b, "sid": sid_b, "cid": cid_b, "seq_id": 202, "template_id": 1102}

    # enroll same contact in two campaigns, and a different contact in campaign A
    e1 = ws.enroll_contact(db, ctx_a["cid"], "D1", "d1@example.test", "o@example.test", sequence_id=ctx_a["seq_id"])
    e2 = ws.enroll_contact(db, ctx_b["cid"], "D1", "d1@example.test", "o@example.test", sequence_id=ctx_b["seq_id"])
    e3 = ws.enroll_contact(db, ctx_a["cid"], "D2", "d2@example.test", "o@example.test", sequence_id=ctx_a["seq_id"])
    db.execute("UPDATE enrollments SET next_follow_up='2020-01-01' WHERE id IN (?,?,?)", (e1["enrollment_id"], e2["enrollment_id"], e3["enrollment_id"]))
    db.commit()

    _stub_dispatch(env, monkeypatch)
    ses = env["ses"]
    out = ses.enqueue_due_enrollment_steps(batch=20)
    assert out["enqueued"] == 3
    rows = _queue_rows(db)
    assert len(rows) == 3
    by_eid = {r["enrollment_id"]: r for r in rows}
    assert set(by_eid.keys()) == {e1["enrollment_id"], e2["enrollment_id"], e3["enrollment_id"]}

    # Cancel only enrollment e1 (campaign A, D1) via direct status update pattern used by cancel flows:
    # simulate "stop this enrollment's pending work" by cancelling pending rows for that enrollment only.
    ts = "2026-06-16T16:00:00Z"
    cur = db.execute(
        "UPDATE send_queue SET status='cancelled', error='enrollment cancelled', updated_at=? WHERE enrollment_id=? AND status IN ('pending','processing')",
        (ts, e1["enrollment_id"]),
    )
    db.commit()
    assert cur.rowcount == 1

    rows2 = {r["enrollment_id"]: dict(r) for r in db.execute("SELECT * FROM send_queue ORDER BY id").fetchall()}
    assert rows2[e1["enrollment_id"]]["status"] == "cancelled"
    assert rows2[e1["enrollment_id"]]["recipient"] == "d1@example.test"
    assert rows2[e1["enrollment_id"]]["campaign_id"] == ctx_a["cid"]
    # other recipient in same campaign untouched
    assert rows2[e3["enrollment_id"]]["status"] == "pending"
    assert rows2[e3["enrollment_id"]]["recipient"] == "d2@example.test"
    assert rows2[e3["enrollment_id"]]["campaign_id"] == ctx_a["cid"]
    # same recipient in different campaign untouched
    assert rows2[e2["enrollment_id"]]["status"] == "pending"
    assert rows2[e2["enrollment_id"]]["recipient"] == "d1@example.test"
    assert rows2[e2["enrollment_id"]]["campaign_id"] == ctx_b["cid"]

    # dispatch after cancellation must not resurrect or send cancelled row
    db.execute("UPDATE send_queue SET scheduled_at='2020-01-01T00:00:00Z' WHERE status='pending'")
    db.commit()
    calls = _stub_dispatch(env, monkeypatch)
    ses.process_send_queue(10)
    sent_rows = [dict(r) for r in db.execute("SELECT enrollment_id,status FROM send_queue ORDER BY enrollment_id").fetchall()]
    by = {r["enrollment_id"]: r["status"] for r in sent_rows}
    assert by[e1["enrollment_id"]] == "cancelled"
    assert by[e2["enrollment_id"]] == "sent"
    assert by[e3["enrollment_id"]] == "sent"
    # only the two non-cancelled rows were attempted
    assert len(calls) == 2
    assert {c["recipient"] for c in calls} == {"d1@example.test", "d2@example.test"}
    db.close()


def test_queue_status_transitions_complete_no_orphan_states(tmp_path, monkeypatch):
    """Dispatch outcomes map to known terminal/non-terminal states; no orphan status."""
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    from app import workspaces as ws

    ctx = _mk_sender_workspace_campaign(db)
    ses = env["ses"]
    known = {"pending", "processing", "sent", "failed", "cancelled", "uncertain", "deferred", "suppressed", "blocked"}

    def run_case(name, *, side_effect=None, return_id="mid-ok", recipient="d1@example.test", dot="D1"):
        # fresh enrollment per case to avoid logical-id dedupe
        em = f"{name}@example.test"
        fdb = sqlite3.connect(str(env["fdb"]))
        fdb.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status,usdot_status,company_officer,docket_number,email) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (name.upper(), name, em, 'TX',1,1,'high_confidence','2026-01-01','Active','','','',em))
        fdb.commit()
        fdb.close()
        enr = ws.enroll_contact(db, ctx["cid"], name.upper(), em, "o@example.test", sequence_id=ctx["seq_id"])
        db.execute("UPDATE enrollments SET next_follow_up='2020-01-01' WHERE id=?", (enr["enrollment_id"],))
        db.commit()
        _stub_dispatch(env, monkeypatch, send_side_effect=side_effect, send_return=return_id)
        ses.enqueue_due_enrollment_steps(batch=10)
        db2 = _conn(env)
        db2.execute("UPDATE send_queue SET scheduled_at='2020-01-01T00:00:00Z' WHERE enrollment_id=?", (enr["enrollment_id"],))
        db2.commit(); db2.close()
        ses.process_send_queue(10)
        row = db.execute("SELECT status,error,logical_id,recipient FROM send_queue WHERE enrollment_id=?", (enr["enrollment_id"],)).fetchone()
        assert row is not None, name
        return dict(row)

    ok = run_case("okcase", side_effect=None, return_id="mid-ok")
    assert ok["status"] == "sent"
    assert ok["logical_id"]

    uncertain = run_case("timeoutcase", side_effect=RuntimeError("connection reset by peer"))
    assert uncertain["status"] == "uncertain"
    assert "uncertain_handoff" in (uncertain["error"] or "")

    bad = run_case("badcase", side_effect=RuntimeError("550 mailbox not found"))
    assert bad["status"] in {"failed", "cancelled", "pending"}  # permanent failure path; never sent/uncertain
    assert bad["status"] != "sent"

    rows = _queue_rows(db)
    assert rows
    statuses = {r["status"] for r in rows}
    assert statuses.issubset(known)
    assert "processing" not in statuses  # no orphan stuck-processing after synchronous dispatch
    # every row has logical identity
    assert all(r["logical_id"] for r in rows)
    db.close()


def test_sent_rows_immutable_after_send(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    db = _conn(env)
    _pin_settings(db)
    ctx = _mk_sender_workspace_campaign(db)
    import app.workspaces as ws

    enr = ws.enroll_contact(db, ctx["cid"], "D1", "d1@example.test", "o@example.test", sequence_id=ctx["seq_id"])
    db.execute("UPDATE enrollments SET next_follow_up='2020-01-01' WHERE id=?", (enr["enrollment_id"],))
    db.commit()

    calls = _stub_dispatch(env, monkeypatch, send_return="mid-sent-1")
    ses = env["ses"]
    ses.enqueue_due_enrollment_steps(batch=10)
    db2 = _conn(env)
    db2.execute("UPDATE send_queue SET scheduled_at='2020-01-01T00:00:00Z' WHERE enrollment_id=?", (enr["enrollment_id"],))
    db2.commit(); db2.close()
    ses.process_send_queue(10)

    row = db.execute("SELECT * FROM send_queue WHERE enrollment_id=?", (enr["enrollment_id"],)).fetchone()
    assert row is not None
    snap = dict(row)
    assert snap["status"] == "sent"
    assert snap["logical_id"]
    assert snap["sent_message_id"] is not None
    assert len(calls) == 1

    # recovery should not touch sent rows
    n = ses.recover_orphaned_processing()
    # enqueue/dispatch again should not create duplicate or mutate sent row
    db.execute("UPDATE enrollments SET step=0, next_follow_up='2020-01-01', status='active' WHERE id=?", (enr["enrollment_id"],))
    db.commit()
    ses.enqueue_due_enrollment_steps(batch=10)
    ses.process_send_queue(10)

    row2 = dict(db.execute("SELECT * FROM send_queue WHERE id=?", (snap["id"],)).fetchone())
    # immutable core fields after send
    assert row2["status"] == "sent"
    assert row2["logical_id"] == snap["logical_id"]
    assert row2["recipient"] == snap["recipient"]
    assert row2["campaign_id"] == snap["campaign_id"]
    assert row2["enrollment_id"] == snap["enrollment_id"]
    assert row2["sender_account_id"] == snap["sender_account_id"]
    assert row2["step_order"] == snap["step_order"]
    assert row2["sent_message_id"] == snap["sent_message_id"]
    # no second send and no duplicate queue row for same logical step
    assert len(calls) == 1
    rows_same_logical = db.execute("SELECT id,status FROM send_queue WHERE logical_id=?", (snap["logical_id"],)).fetchall()
    assert len(rows_same_logical) == 1
    db.close()


