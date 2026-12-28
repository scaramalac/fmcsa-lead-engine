"""Enrollment lifecycle deep proofs (pause/resume/remove edges, re-enroll, queue consistency)."""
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


def test_remove_close_cancels_pending_and_processing_atomically_and_resume_edge(setup):
    """Close cancels pending+processing queue rows atomically and sets closed/operator_removed.
    Actual resume edge: API echoes target status 'active' but DB status stays closed (resume SQL only updates
    WHERE status='paused'); no queue rows uncancelled/rewound."""
    db = setup["db"]
    eid = _enroll(setup, "111", "remove@synthetic.example.com")
    grant_synthetic_permission(db, "remove@synthetic.example.com")
    db.commit()

    out = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1
    q = db.execute("SELECT id, status FROM send_queue WHERE enrollment_id=?", (eid,)).fetchone()
    assert q["status"] == "pending"
    # simulate a second in-flight processing row for same enrollment (edge)
    db.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,
               sender_account_id,campaign_id,enrollment_id,step_order,sequence_id)
           VALUES('111','remove@synthetic.example.com','s2','b2','processing','2026-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',?,?,?,2,99)""",
        (setup["sid"], setup["cid"], eid),
    )
    db.commit()

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "closed"})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["status"] == "closed"
    assert body["queue_cancelled"] == 2  # pending + processing cancelled atomically with close
    enr = db.execute("SELECT status, close_reason, closed_at FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr["status"] == "closed"
    assert enr["close_reason"] == "operator_removed"
    assert enr["closed_at"]
    rows = _qrows(db, "enrollment_id=?", (eid,))
    assert len(rows) == 2
    assert all(row["status"] == "cancelled" for row in rows)
    assert all("enrollment closed by operator" in (row["error"] or "") for row in rows)

    # Actual edge: resume endpoint echoes 'active' but DB remains closed (UPDATE gated on status='paused').
    r2 = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    assert r2.status_code == 200
    assert r2.json()["status"] == "active"  # echoed target
    assert r2.json()["steps_rewound"] == 0
    enr2 = db.execute("SELECT status, close_reason FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr2["status"] == "closed"  # actual DB state unchanged
    assert enr2["close_reason"] == "operator_removed"
    rows2 = _qrows(db, "enrollment_id=?", (eid,))
    assert all(row["status"] == "cancelled" for row in rows2)
    assert not any((row["error"] or "").endswith("+rewound") for row in rows2)


def test_pause_then_close_then_resume_edge_actual_behavior(setup):
    """Actual edge interaction: pause cancels staged row (paused error); close after pause cancels nothing more.
    Resume API echoes 'active' and rewind logic runs on paused-cancelled rows (marks +rewound, decrements step)
    even though enrollment DB status remains closed because status update is gated on paused."""
    db = setup["db"]
    eid = _enroll(setup, "222", "edge@synthetic.example.com")
    grant_synthetic_permission(db, "edge@synthetic.example.com")
    db.commit()

    setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    qid_row = db.execute("SELECT id, step_order FROM send_queue WHERE enrollment_id=? AND status='pending'", (eid,)).fetchone()
    qid, step_order = int(qid_row["id"]), int(qid_row["step_order"])
    assert step_order == 1
    assert int(db.execute("SELECT step FROM enrollments WHERE id=?", (eid,)).fetchone()["step"]) == 1

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "paused"})
    assert r.status_code == 200
    assert r.json()["queue_cancelled"] == 1
    paused_row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert paused_row["status"] == "cancelled"
    assert "enrollment paused by operator" in (paused_row["error"] or "")

    # close after pause: already-cancelled rows are not recancelled; enrollment becomes closed
    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "closed"})
    assert r.status_code == 200
    assert r.json()["status"] == "closed"
    assert r.json()["queue_cancelled"] == 0
    enr = db.execute("SELECT status, close_reason FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr["status"] == "closed" and enr["close_reason"] == "operator_removed"

    # Actual edge: API echoes active; DB status stays closed; rewind still marks paused-cancelled row +rewound and steps back.
    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "active"  # echoed target
    assert body["steps_rewound"] == 1
    enr2 = db.execute("SELECT status, step, close_reason FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr2["status"] == "closed"  # status not reopened (update gated on paused)
    assert int(enr2["step"]) == 0  # rewind applied to step counter
    assert enr2["close_reason"] == "operator_removed"
    row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] == "cancelled"
    assert (row["error"] or "").endswith("+rewound")


def test_reenrollment_after_completion_creates_new_cycle_and_old_state_remains(setup):
    db = setup["db"]
    ws = setup["ws"]
    cid = setup["cid"]
    dot = "333"
    email = "done@synthetic.example.com"
    eid1 = _enroll(setup, dot, email)
    grant_synthetic_permission(db, email)
    db.commit()

    # drive to completion: step 1 enqueued/advanced, then step 2 enqueued/advanced, then no next step => completed
    out1 = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out1["enqueued"] == 1
    db.execute("UPDATE enrollments SET next_follow_up='2000-01-01' WHERE id=?", (eid1,))
    db.execute("UPDATE send_queue SET status='sent', updated_at='2026-01-02' WHERE enrollment_id=? AND step_order=1", (eid1,))
    db.commit()
    out2 = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out2["enqueued"] == 1
    db.execute("UPDATE enrollments SET next_follow_up='2000-01-01' WHERE id=?", (eid1,))
    db.execute("UPDATE send_queue SET status='sent', updated_at='2026-01-05' WHERE enrollment_id=? AND step_order=2", (eid1,))
    db.commit()
    out3 = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out3["closed"] >= 1

    old = db.execute("SELECT id, status, close_reason, cycle FROM enrollments WHERE id=?", (eid1,)).fetchone()
    assert old["status"] == "completed"
    assert old["close_reason"] == "sequence_complete"
    assert int(old["cycle"]) == 1

    # re-enroll after completion creates a new independent enrollment/cycle; completed record remains
    res = ws.enroll_contact(db, cid, dot, email, "stan@truckprovider.com", sequence_id=99)
    db.commit()
    assert res["created"] is True
    assert int(res["cycle"]) == 2
    eid2 = int(res["enrollment_id"])
    assert eid2 != eid1

    rows = db.execute("SELECT id, status, cycle FROM enrollments WHERE campaign_id=? AND dot_number=? AND lower(contact_email)=? ORDER BY id", (cid, dot, email)).fetchall()
    assert len(rows) == 2
    assert {r["status"] for r in rows} == {"completed", "active"}
    cycles = sorted(int(r["cycle"]) for r in rows)
    assert cycles == [1, 2]

    # new enrollment is driveable; old completed remains untouched
    db.execute("UPDATE enrollments SET next_follow_up='2000-01-01' WHERE id=?", (eid2,))
    db.commit()
    out4 = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out4["enqueued"] == 1
    new_q = db.execute("SELECT enrollment_id, step_order, status FROM send_queue WHERE enrollment_id=? AND status='pending'", (eid2,)).fetchone()
    assert new_q is not None and int(new_q["step_order"]) == 1
    old_after = db.execute("SELECT status, close_reason FROM enrollments WHERE id=?", (eid1,)).fetchone()
    assert old_after["status"] == "completed" and old_after["close_reason"] == "sequence_complete"


def test_enrollment_state_and_queue_row_consistency_pause_blocks_new_enqueue(setup):
    db = setup["db"]
    eid = _enroll(setup, "444", "consistency@synthetic.example.com")
    grant_synthetic_permission(db, "consistency@synthetic.example.com")
    db.commit()

    # pause before any enqueue: no rows should be created for paused enrollment
    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "paused"})
    assert r.status_code == 200
    out = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 0
    assert db.execute("SELECT count(*) c FROM send_queue WHERE enrollment_id=?", (eid,)).fetchone()["c"] == 0
    enr = db.execute("SELECT status, step FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr["status"] == "paused" and int(enr["step"]) == 0

    # resume makes it active and eligible again; enqueue creates exactly one stamped row and advances step
    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    assert r.status_code == 200
    db.execute("UPDATE enrollments SET next_follow_up='2000-01-01' WHERE id=?", (eid,))
    db.commit()
    out2 = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out2["enqueued"] == 1
    rows = _qrows(db, "enrollment_id=?", (eid,))
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "pending"
    assert int(row["campaign_id"]) == int(setup["cid"])
    assert int(row["step_order"]) == 1
    enr2 = db.execute("SELECT status, step FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr2["status"] == "active" and int(enr2["step"]) == 1  # advanced at enqueue time, consistent with row

    # closing after enqueue cancels row and leaves state consistent (closed + no pending rows)
    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "closed"})
    assert r.status_code == 200
    assert r.json()["queue_cancelled"] == 1
    enr3 = db.execute("SELECT status FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr3["status"] == "closed"
    pending = db.execute("SELECT count(*) c FROM send_queue WHERE enrollment_id=? AND status IN ('pending','processing')", (eid,)).fetchone()["c"]
    assert pending == 0
