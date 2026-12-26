"""Regression tests: enrollment pause/resume rewind semantics (PR #94 / OC-5).

Covers enrollment-scoped cancellation and resume rewind so a paused enrollment does not
silently skip a cancelled-but-never-sent step, and never touches another enrollment's rows.
Synthetic fixtures only; no wall-clock dependence; no network.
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
    """Minimal active campaign/workspace/sequence/sender ready for enrollment dispatch."""
    from app import workspaces as ws
    import app.workspace_api as wapi
    import app.google_auth as ga
    import app.ses as ses

    # permissive sending policy (wall-clock independent) per card instruction
    monkeypatch.setattr(ses, "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})

    db = _conn(env)
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="stan@truckprovider.com")
    wsid = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (wsid,))
    sid = db.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=? WHERE id=?", (wsid, sid))

    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(99,'rewind-test',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t1','Hello {{company}}','Step 1 body','email','2026-01-01','2026-01-01')")
    tid1 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t2','Follow up','Step 2 body','email','2026-01-01','2026-01-01')")
    tid2 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,1,0,'email',?)", (tid1,))
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,2,3,'email',?)", (tid2,))

    cid = ws.create_campaign(db, wsid, "Rewind Campaign", "recruiting", "stan@truckprovider.com")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))
    db.commit()

    # API wiring (same pattern as test_enrollments_api)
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


def test_pause_cancels_only_target_enrollment_rows(setup):
    """Two enrollments same campaign/different contacts: pausing A cancels only A's rows; B stays pending."""
    db = setup["db"]
    eid_a = _enroll(setup, "111", "a@synthetic.example.com")
    eid_b = _enroll(setup, "222", "b@synthetic.example.com")
    grant_synthetic_permission(db, "a@synthetic.example.com")
    grant_synthetic_permission(db, "b@synthetic.example.com")
    db.commit()

    out = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 2, out
    rows = _qrows(db)
    assert len(rows) == 2
    # stamp identity is the load-bearing contract for scoped cancellation
    by_eid = {int(r["enrollment_id"]): r for r in rows}
    assert set(by_eid) == {eid_a, eid_b}
    assert all(r["status"] == "pending" for r in rows)

    r = setup["client"].post(f"/api/enrollments/{eid_a}/status", json={"status": "paused"})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["status"] == "paused"
    assert body["queue_cancelled"] == 1

    a_row = db.execute("SELECT status FROM send_queue WHERE enrollment_id=?", (eid_a,)).fetchone()
    b_row = db.execute("SELECT status FROM send_queue WHERE enrollment_id=?", (eid_b,)).fetchone()
    assert a_row["status"] == "cancelled"
    assert b_row["status"] == "pending", "other contact's row must survive pause of a different enrollment"


def test_pause_resume_rewinds_and_restages_cancelled_step(setup):
    """Pause after step 1 staged -> resume rewinds step and next enqueue re-stages that step (not skipped)."""
    db = setup["db"]
    eid = _enroll(setup, "333", "rewind@synthetic.example.com")
    grant_synthetic_permission(db, "rewind@synthetic.example.com")
    db.commit()

    out = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1, out
    q = db.execute("SELECT id, step_order, status, enrollment_id FROM send_queue WHERE enrollment_id=?", (eid,)).fetchone()
    assert q is not None and q["status"] == "pending" and int(q["step_order"]) == 1
    first_qid = int(q["id"])
    enr = db.execute("SELECT step FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert int(enr["step"]) == 1, "step advanced at enqueue time (staged but never sent)"

    # pause cancels the staged row
    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "paused"})
    assert r.status_code == 200, r.text[:300]
    assert r.json()["queue_cancelled"] == 1
    cancelled = db.execute("SELECT status, error FROM send_queue WHERE id=?", (first_qid,)).fetchone()
    assert cancelled["status"] == "cancelled"
    assert "enrollment paused" in (cancelled["error"] or "")

    # resume rewinds the cancelled-but-never-sent step (exactly once)
    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["status"] == "active"
    assert body["steps_rewound"] == 1, body
    enr = db.execute("SELECT step, status FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr["status"] == "active"
    assert int(enr["step"]) == 0, f"step must rewind below cancelled step so it re-stages; got {enr['step']}"
    marked = db.execute("SELECT error FROM send_queue WHERE id=?", (first_qid,)).fetchone()
    assert (marked["error"] or "").endswith("+rewound"), "cancelled row marked consumed to prevent double rewind"

    # next enqueue cycle re-stages the same logical step as a NEW queue row (not skipped to step 2)
    # make the enrollment due now (rewind restores step; next_follow_up may still be in future per schedule)
    db.execute("UPDATE enrollments SET next_follow_up='2000-01-01' WHERE id=?", (eid,))
    db.commit()
    out2 = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out2["enqueued"] == 1, out2
    rows = _qrows(db, "enrollment_id=?", (eid,))
    pending = [r for r in rows if r["status"] == "pending"]
    assert len(pending) == 1, f"exactly one re-staged pending row expected, got {rows}"
    restaged = pending[0]
    assert int(restaged["id"]) != first_qid, "re-staged row must be a NEW queue row"
    assert int(restaged["step_order"]) == 1, "cancelled step 1 must be re-staged, not skipped"
    # original cancelled row remains cancelled (history preserved)
    assert db.execute("SELECT status FROM send_queue WHERE id=?", (first_qid,)).fetchone()["status"] == "cancelled"

    # +rewound marker prevents double rewind: no new cancelled-paused row exists, so resume is a no-op rewind-wise
    db.execute("UPDATE enrollments SET step=1 WHERE id=?", (eid,))  # simulate drift; row is already +rewound
    db.commit()
    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    assert r.status_code == 200
    assert r.json()["steps_rewound"] == 0, "already-rewound row must not be rewound again"
    enr2 = db.execute("SELECT step FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert int(enr2["step"]) == 1, "step must not be decremented when no unconsumed cancelled step exists"


def test_close_is_terminal_and_resume_does_not_reopen(setup):
    """Closed enrollment rows cancel; resume on closed is a no-op/error (enrollment stays closed)."""
    db = setup["db"]
    eid = _enroll(setup, "444", "closed@synthetic.example.com")
    grant_synthetic_permission(db, "closed@synthetic.example.com")
    db.commit()

    out = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1, out
    qid = db.execute("SELECT id FROM send_queue WHERE enrollment_id=?", (eid,)).fetchone()["id"]

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "closed"})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["status"] == "closed"
    assert body["queue_cancelled"] == 1
    enr = db.execute("SELECT status, close_reason FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr["status"] == "closed"
    assert enr["close_reason"] == "operator_removed"
    assert db.execute("SELECT status FROM send_queue WHERE id=?", (qid,)).fetchone()["status"] == "cancelled"

    # resume on closed: terminal -> must not reopen the enrollment (no-op or error both acceptable)
    r2 = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    if r2.status_code == 200:
        # if endpoint returns 200, the enrollment record itself must remain closed (terminal)
        enr_after = db.execute("SELECT status FROM enrollments WHERE id=?", (eid,)).fetchone()
        assert enr_after["status"] == "closed", "closed enrollment must not be reopened by resume"
        # and it must not rewind/uncancel the closed rows
        assert db.execute("SELECT status FROM send_queue WHERE id=?", (qid,)).fetchone()["status"] == "cancelled"
    else:
        # explicit error is also acceptable for a terminal enrollment
        assert r2.status_code in (400, 409), r2.text[:200]


def test_legacy_unstamped_rows_cancel_by_dot_campaign_fallback(setup):
    """Legacy rows predating enrollment_id (NULL) still cancel via dot+campaign fallback."""
    db = setup["db"]
    eid = _enroll(setup, "555", "legacy@synthetic.example.com")
    grant_synthetic_permission(db, "legacy@synthetic.example.com")
    db.commit()

    out = setup["env"]["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1, out
    qid = db.execute("SELECT id FROM send_queue WHERE enrollment_id=?", (eid,)).fetchone()["id"]
    # simulate legacy row: strip the enrollment stamp
    db.execute("UPDATE send_queue SET enrollment_id=NULL WHERE id=?", (qid,))
    db.commit()
    assert db.execute("SELECT enrollment_id FROM send_queue WHERE id=?", (qid,)).fetchone()["enrollment_id"] is None

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "paused"})
    assert r.status_code == 200, r.text[:300]
    assert r.json()["queue_cancelled"] == 1, "legacy NULL-enrollment_id row must be cancelled by dot+campaign fallback"
    row = db.execute("SELECT status, enrollment_id FROM send_queue WHERE id=?", (qid,)).fetchone()
    assert row["status"] == "cancelled"
    assert row["enrollment_id"] is None


def test_cross_workspace_isolation_same_dot(setup):
    """Same dot_number enrolled in another workspace's campaign is never touched by pause/cancel."""
    db = setup["db"]
    ws = setup["ws"]
    cid_a = setup["cid"]
    eid_a = _enroll(setup, "777", "same@synthetic.example.com")
    grant_synthetic_permission(db, "same@synthetic.example.com")

    # second workspace + campaign + its own enrollment for the SAME dot
    now = ws.now_iso()
    db.execute("INSERT INTO workspaces(name,slug,brand_label,configured,status,created_at,updated_at) VALUES('Other WS','other-ws','Other',1,'active',?,?)", (now, now))
    ws2 = db.execute("SELECT id FROM workspaces WHERE slug='other-ws'").fetchone()["id"]
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'stan@truckprovider.com','owner',?)", (ws2, now))
    # sender for ws2
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,created_at) VALUES('other@sender.example.com','Other',?,0,'',1,?)", (ws2, now))
    sid2 = db.execute("SELECT id FROM sender_accounts WHERE sender_email='other@sender.example.com'").fetchone()["id"]
    cid_b = ws.create_campaign(db, ws2, "Other Campaign", "recruiting", "stan@truckprovider.com")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid_b, sid2, now))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid_b,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid_b,))
    # enroll same dot in campaign B (different contact to keep enrollment unique per campaign+dot+email)
    res_b = ws.enroll_contact(db, cid_b, "777", "other-contact@synthetic.example.com", "stan@truckprovider.com", sequence_id=99)
    eid_b = res_b["enrollment_id"]
    grant_synthetic_permission(db, "other-contact@synthetic.example.com")
    db.commit()

    # manually stage a pending row for campaign B's enrollment (same dot, different campaign/workspace)
    db.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,
               sender_account_id,campaign_id,enrollment_id,step_order,sequence_id)
           VALUES('777','other-contact@synthetic.example.com','s','b','pending','2026-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',
               ?,?,?,1,99)""",
        (sid2, cid_b, eid_b),
    )
    # and a real staged row for campaign A (insert directly to keep test scoped to cancel semantics,
    # not the full enqueue driver which depends on logical_id columns in this harness schema)
    db.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,
               sender_account_id,campaign_id,enrollment_id,step_order,sequence_id)
           VALUES('777','same@synthetic.example.com','s','b','pending','2026-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',
               ?,?,?,1,99)""",
        (setup['sid'], cid_a, eid_a),
    )
    db.commit()

    a_rows = _qrows(db, "enrollment_id=?", (eid_a,))
    b_rows = _qrows(db, "enrollment_id=?", (eid_b,))
    assert len(a_rows) >= 1 and all(int(r["campaign_id"]) == int(cid_a) for r in a_rows)
    assert len(b_rows) == 1 and int(b_rows[0]["campaign_id"]) == int(cid_b)
    assert b_rows[0]["status"] == "pending"

    # pause enrollment A (campaign A) — must NOT touch campaign B's row (different enrollment_id, and fallback is dot+campaign scoped)
    r = setup["client"].post(f"/api/enrollments/{eid_a}/status", json={"status": "paused"})
    assert r.status_code == 200, r.text[:300]

    b_after = db.execute("SELECT status, campaign_id, enrollment_id FROM send_queue WHERE enrollment_id=?", (eid_b,)).fetchone()
    assert b_after["status"] == "pending", "other workspace/campaign row for same dot must never be touched"
    assert int(b_after["campaign_id"]) == int(cid_b)
    a_after = db.execute("SELECT status FROM send_queue WHERE enrollment_id=?", (eid_a,)).fetchall()
    assert a_after and all(row["status"] == "cancelled" for row in a_after)
