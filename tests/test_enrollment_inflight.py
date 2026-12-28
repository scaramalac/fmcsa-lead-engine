"""Enrollment pause/resume/cancel in-flight semantics proofs (actual current behavior).

Pins OC-1 round-21 gaps:
1) cancelling/closing an enrollment when its queue row is already 'processing'
2) pause cancellation scope (enrollment-scoped vs dot+campaign)
3) pause-then-resume: cancelled step re-enqueued immediately vs restaged on next enqueue
"""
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

    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(99,'inflight-test',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t1','Hello {{company}}','Step 1 body','email','2026-01-01','2026-01-01')")
    tid1 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t2','Follow up','Step 2 body','email','2026-01-01','2026-01-01')")
    tid2 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,1,0,'email',?)", (tid1,))
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,2,3,'email',?)", (tid2,))

    cid = ws.create_campaign(db, wsid, "Inflight Campaign", "recruiting", "stan@truckprovider.com")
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


def test_cancel_close_when_queue_row_already_processing_actual_behavior(setup):
    """Actual behavior: close does NOT refuse/report too-late for a processing row.
    It cancels the row (status cancelled, error stamped) and reports queue_cancelled=1.
    (Danger note: API mutates DB row even if a worker already claimed/snapshotted it.)"""
    db = setup["db"]
    eid = _enroll(setup, "111", "proc@synthetic.example.com")
    grant_synthetic_permission(db, "proc@synthetic.example.com")
    db.commit()

    out = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1
    qid = db.execute("SELECT id FROM send_queue WHERE enrollment_id=?", (eid,)).fetchone()["id"]
    # simulate worker claim/in-flight
    db.execute("UPDATE send_queue SET status='processing', updated_at='2026-01-01T00:00:01Z' WHERE id=?", (qid,))
    db.commit()

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "closed"})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "closed"
    assert body["queue_cancelled"] == 1  # processing row IS cancelled (not refused/too-late)

    row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] == "cancelled"
    assert row["error"] == "enrollment closed by operator"
    enr = db.execute("SELECT status, close_reason FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr["status"] == "closed"
    assert enr["close_reason"] == "operator_removed"


def test_pause_cancel_scope_is_enrollment_scoped_not_dot_campaign(setup):
    """Actual behavior: for stamped rows, pause cancels only the target enrollment's rows.
    A different enrollment sharing the same dot_number+campaign (different contact) is untouched."""
    db = setup["db"]
    # Same DOT, different contacts => two enrollments in same campaign (real collision surface).
    eid_a = _enroll(setup, "SAME-DOT", "a@synthetic.example.com")
    eid_b = _enroll(setup, "SAME-DOT", "b@synthetic.example.com")
    grant_synthetic_permission(db, "a@synthetic.example.com")
    grant_synthetic_permission(db, "b@synthetic.example.com")
    db.commit()

    # Stage pending rows for both enrollments directly (same dot+campaign, different enrollment/contact).
    db.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,
               sender_account_id,campaign_id,enrollment_id,step_order,sequence_id)
           VALUES('SAME-DOT','a@synthetic.example.com','s','b','pending','2026-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',?,?,?,1,99)""",
        (setup["sid"], setup["cid"], eid_a),
    )
    db.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,
               sender_account_id,campaign_id,enrollment_id,step_order,sequence_id)
           VALUES('SAME-DOT','b@synthetic.example.com','s','b','pending','2026-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',?,?,?,1,99)""",
        (setup["sid"], setup["cid"], eid_b),
    )
    db.commit()

    rows = _qrows(db, "dot_number='SAME-DOT'")
    assert len(rows) == 2
    assert {int(r["enrollment_id"]) for r in rows} == {eid_a, eid_b}
    assert all(int(r["campaign_id"]) == int(setup["cid"]) for r in rows)

    r = setup["client"].post(f"/api/enrollments/{eid_a}/status", json={"status": "paused"})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["status"] == "paused"
    assert body["queue_cancelled"] == 1  # only A's row

    a_row = db.execute("SELECT status, error FROM send_queue WHERE enrollment_id=?", (eid_a,)).fetchone()
    b_row = db.execute("SELECT status, error FROM send_queue WHERE enrollment_id=?", (eid_b,)).fetchone()
    assert a_row["status"] == "cancelled"
    assert a_row["error"] == "enrollment paused by operator"
    assert b_row["status"] == "pending", "other contact/enrollment sharing dot+campaign must not be cancelled"
    assert (b_row["error"] or "") == ""


def test_pause_then_resume_does_not_reenqueue_immediately_but_restages_on_next_enqueue(setup):
    """Actual behavior: pause cancels the staged pending row; resume rewinds step and marks row +rewound
    but does NOT create/re-enqueue a queue row immediately. The step is restaged only on next enqueue run."""
    db = setup["db"]
    eid = _enroll(setup, "333", "rewind@synthetic.example.com")
    grant_synthetic_permission(db, "rewind@synthetic.example.com")
    db.commit()

    out = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1, out
    q = db.execute("SELECT id, step_order, status FROM send_queue WHERE enrollment_id=?", (eid,)).fetchone()
    assert q["status"] == "pending" and int(q["step_order"]) == 1
    qid = int(q["id"])
    assert int(db.execute("SELECT step FROM enrollments WHERE id=?", (eid,)).fetchone()["step"]) == 1

    r_pause = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "paused"})
    assert r_pause.status_code == 200
    assert r_pause.json()["queue_cancelled"] == 1
    cancelled = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert cancelled["status"] == "cancelled"
    assert cancelled["error"] == "enrollment paused by operator"

    r_resume = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    assert r_resume.status_code == 200
    body = r_resume.json()
    assert body["status"] == "active"
    assert body["steps_rewound"] == 1

    # Immediately after resume: no new queue row exists; old row remains cancelled but marked +rewound.
    rows_after_resume = _qrows(db, "enrollment_id=?", (eid,))
    assert len(rows_after_resume) == 1, "resume does not immediately re-enqueue a new row"
    assert int(rows_after_resume[0]["id"]) == qid
    assert rows_after_resume[0]["status"] == "cancelled"
    assert (rows_after_resume[0]["error"] or "").endswith("+rewound")
    enr = db.execute("SELECT status, step FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr["status"] == "active"
    assert int(enr["step"]) == 0  # rewound below cancelled step

    # Next enqueue run restages the same step as a NEW pending row (not permanently lost).
    db.execute("UPDATE enrollments SET next_follow_up='2000-01-01' WHERE id=?", (eid,))
    db.commit()
    out2 = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out2["enqueued"] == 1, out2
    rows_after_enqueue = _qrows(db, "enrollment_id=?", (eid,))
    pending = [row for row in rows_after_enqueue if row["status"] == "pending"]
    assert len(pending) == 1
    assert int(pending[0]["id"]) != qid
    assert int(pending[0]["step_order"]) == 1
    assert db.execute("SELECT status FROM send_queue WHERE id=?", (qid,)).fetchone()["status"] == "cancelled"
