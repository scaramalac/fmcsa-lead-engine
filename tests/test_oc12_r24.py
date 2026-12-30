"""Round-24 proof lane: enrollment pause/resume/remove lifecycle semantics (workspace_api)."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness
from test_review import grant_synthetic_permission


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


@pytest.fixture()
def setup(env, monkeypatch):
    from app import workspaces as ws
    import app.workspace_api as wapi
    import app.google_auth as ga
    import app.ses as ses

    monkeypatch.setattr(ses, "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})

    db = _conn(env)
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="stan@truckprovider.com")
    wsid = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (wsid,))
    sid = db.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=? WHERE id=?", (wsid, sid))

    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(99,'life-test',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t1','Hello {{company}}','Step 1 body','email','2026-01-01','2026-01-01')")
    tid1 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t2','Follow up','Step 2 body','email','2026-01-01','2026-01-01')")
    tid2 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,1,0,'email',?)", (tid1,))
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,2,3,'email',?)", (tid2,))

    cid = ws.create_campaign(db, wsid, "Life Campaign", "recruiting", "stan@truckprovider.com")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))
    db.commit()

    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(env["odb"]))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(env["fdb"]))
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    client = TestClient(app)

    yield {"db": db, "ws": ws, "cid": cid, "sid": sid, "wsid": wsid, "tid1": tid1, "tid2": tid2,
           "client": client, "env": env, "ses": ses}
    db.close()


def _enroll(setup, dot, email, seq=99, step=0):
    res = setup["ws"].enroll_contact(setup["db"], setup["cid"], dot, email, "stan@truckprovider.com", sequence_id=seq)
    if step:
        setup["db"].execute("UPDATE enrollments SET step=? WHERE id=?", (step, res["enrollment_id"]))
    setup["db"].commit()
    return res["enrollment_id"]


def _qrows(db, where="1=1", args=()):
    return [dict(r) for r in db.execute(f"SELECT * FROM send_queue WHERE {where} ORDER BY id", args).fetchall()]


def test_invalid_enrollment_status_rejected_without_mutation(setup):
    db = setup["db"]
    eid = _enroll(setup, "111", "badstatus@synthetic.example.com")
    grant_synthetic_permission(db, "badstatus@synthetic.example.com")
    setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    before = dict(db.execute("SELECT status, step FROM enrollments WHERE id=?", (eid,)).fetchone())
    q_before = _qrows(db, "enrollment_id=?", (eid,))

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "deleted"})
    assert r.status_code == 400
    assert r.json()["detail"] == "status must be paused, active or closed"

    after = dict(db.execute("SELECT status, step FROM enrollments WHERE id=?", (eid,)).fetchone())
    q_after = _qrows(db, "enrollment_id=?", (eid,))
    assert after == before
    assert [(r["status"], r["error"]) for r in q_after] == [(r["status"], r["error"]) for r in q_before]


def test_resume_active_enrollment_is_noop_no_rewind_or_queue_change(setup):
    db = setup["db"]
    eid = _enroll(setup, "222", "active@synthetic.example.com")
    grant_synthetic_permission(db, "active@synthetic.example.com")
    setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    before = dict(db.execute("SELECT status, step FROM enrollments WHERE id=?", (eid,)).fetchone())
    assert before["status"] == "active" and int(before["step"]) == 1
    q_before = _qrows(db, "enrollment_id=?", (eid,))

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["status"] == "active"
    assert body["queue_cancelled"] == 0 and body["steps_rewound"] == 0

    after = dict(db.execute("SELECT status, step FROM enrollments WHERE id=?", (eid,)).fetchone())
    q_after = _qrows(db, "enrollment_id=?", (eid,))
    assert after == before
    assert [(r["status"], r["error"]) for r in q_after] == [(r["status"], r["error"]) for r in q_before]


def test_close_is_terminal_resume_does_not_reopen_or_rewind(setup):
    db = setup["db"]
    eid = _enroll(setup, "333", "terminal@synthetic.example.com")
    grant_synthetic_permission(db, "terminal@synthetic.example.com")
    setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "closed"})
    assert r.status_code == 200
    assert r.json()["queue_cancelled"] == 1
    closed = dict(db.execute("SELECT status, close_reason, step, closed_at FROM enrollments WHERE id=?", (eid,)).fetchone())
    assert closed["status"] == "closed" and closed["close_reason"] == "operator_removed" and closed["closed_at"]

    # Resume after close: API echoes requested target, but DB remains closed (resume update gated on paused).
    r2 = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    assert r2.status_code == 200
    body = r2.json()
    assert body["status"] == "active"  # echoed target
    assert body["steps_rewound"] == 0
    after = dict(db.execute("SELECT status, close_reason, step, closed_at FROM enrollments WHERE id=?", (eid,)).fetchone())
    assert after["status"] == "closed"
    assert after["close_reason"] == "operator_removed"
    assert after["closed_at"] == closed["closed_at"]
    row = db.execute("SELECT status, error FROM send_queue WHERE enrollment_id=?", (eid,)).fetchone()
    assert row["status"] == "cancelled"
    assert "enrollment closed by operator" in (row["error"] or "")
    assert not (row["error"] or "").endswith("+rewound")


def test_campaign_pause_does_not_cancel_queued_rows_or_touch_enrollment(setup):
    """Campaign pause (workspace_api/workspaces.pause_campaign) is distinct from enrollment pause:
    it flips campaign lifecycle to paused and disables auto_enroll, but does NOT disable sending_enabled
    and does NOT cancel existing send_queue rows/enrollments."""
    db = setup["db"]
    cid = setup["cid"]
    eid = _enroll(setup, "444", "camppause@synthetic.example.com")
    grant_synthetic_permission(db, "camppause@synthetic.example.com")
    setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    qid = db.execute("SELECT id, status FROM send_queue WHERE enrollment_id=?", (eid,)).fetchone()
    assert qid["status"] == "pending"

    r = setup["client"].post(f"/api/campaigns/{cid}/pause")
    assert r.status_code == 200
    assert r.json() == {"paused": True}

    link = db.execute("SELECT lifecycle, sending_enabled, auto_enroll_enabled FROM campaign_workspace_link WHERE campaign_id=?", (cid,)).fetchone()
    assert link["lifecycle"] == "paused"
    assert int(link["sending_enabled"]) == 1      # pause_campaign leaves sending_enabled unchanged (actual behavior)
    assert int(link["auto_enroll_enabled"]) == 0  # flipped off by pause_campaign

    # Existing queued row remains pending (no campaign-wide queue cancellation).
    row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid["id"],)).fetchone()
    assert row["status"] == "pending"
    assert (row["error"] or "") == ""

    # Enrollment itself remains active; pause was campaign-level.
    enr = db.execute("SELECT status FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr["status"] == "active"
