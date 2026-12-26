"""Regression tests: pause/resume cycle semantics end-to-end (QWEN-034, PR #94 rewind).

Verifies:
- pause mid-sequence cancels exactly that enrollment's pending row
- resume re-stages the same step (never skips) via rewind marker
- repeated close of old enrollment never cancels a newer enrollment's rows
- second-campaign rows untouched
- cross-tenant isolation throughout

Synthetic fixtures only; disposable DB; no network; no wall-clock dependence.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness
from test_review import grant_synthetic_permission


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


@pytest.fixture()
def setup(env, monkeypatch):
    from app import workspaces as ws
    import app.workspace_api as wapi
    import app.google_auth as ga
    import app.ses as ses

    # permissive sending policy (wall-clock independent)
    monkeypatch.setattr(ses, "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})

    db = _conn(env)
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="stan@truckprovider.com")
    ws1 = ids["truck-provider"]
    db.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (ws1,))
    sid = db.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=? WHERE id=?", (ws1, sid))

    # sequence with 2 steps
    db.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(99,'pause-test',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t1','S1','Body 1','email','2026-01-01','2026-01-01')")
    tid1 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO templates(name,subject,body,channel,created_at,updated_at) VALUES('t2','S2','Body 2','email','2026-01-01','2026-01-01')")
    tid2 = db.execute("SELECT id FROM templates ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,1,0,'email',?)", (tid1,))
    db.execute("INSERT INTO sequence_steps(sequence_id,step_order,delay_days,channel,template_id) VALUES(99,2,3,'email',?)", (tid2,))

    cid = ws.create_campaign(db, ws1, "Camp A", "recruiting", "stan@truckprovider.com")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid, sid, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))

    # second campaign in SAME workspace (used for "second-campaign rows untouched")
    cid2 = ws.create_campaign(db, ws1, "Camp B", "recruiting", "stan@truckprovider.com")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid2, sid, ws.now_iso()))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid2,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid2,))

    # second workspace (tenant isolation)
    now = ws.now_iso()
    db.execute("INSERT INTO workspaces(name,slug,brand_label,configured,status,created_at,updated_at) VALUES('Other WS','other-ws','Other',1,'active',?,?)", (now, now))
    ws2 = db.execute("SELECT id FROM workspaces WHERE slug='other-ws'").fetchone()["id"]
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'stan@truckprovider.com','owner',?)", (ws2, now))
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,created_at) VALUES('other@sender.example.com','Other',?,0,'',1,?)", (ws2, now))
    sid2 = db.execute("SELECT id FROM sender_accounts WHERE sender_email='other@sender.example.com'").fetchone()["id"]
    cid_other = ws.create_campaign(db, ws2, "Other Tenant Camp", "recruiting", "stan@truckprovider.com")
    db.execute("INSERT INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)", (cid_other, sid2, now))
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid_other,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid_other,))

    db.commit()

    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(env["odb"]))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(env["fdb"]))
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    client = TestClient(app)

    yield {"db": db, "ws": ws, "ses": ses, "env": env, "client": client,
           "ws1": ws1, "ws2": ws2, "sid1": sid, "sid2": sid2,
           "cid": cid, "cid2": cid2, "cid_other": cid_other}
    db.close()


def _enroll(setup, campaign_id, dot, email, seq=99, step=0):
    res = setup["ws"].enroll_contact(setup["db"], campaign_id, dot, email, "stan@truckprovider.com", sequence_id=seq)
    if step:
        setup["db"].execute("UPDATE enrollments SET step=? WHERE id=?", (step, res["enrollment_id"]))
    setup["db"].commit()
    return res["enrollment_id"]


def _stage_row(db, *, dot, recipient, campaign_id, enrollment_id, sender_account_id, step_order=1, status="pending", error=""):
    now = "2026-01-01T00:00:00Z"
    db.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,
               sender_account_id,campaign_id,enrollment_id,step_order,sequence_id)
           VALUES(?,?, 'Subj','Body', ?, '2026-01-01T00:00:00Z', 0, ?, ?, ?,
               ?, ?, ?, ?, 99)""",
        (dot, recipient, status, error, now, now, sender_account_id, campaign_id, enrollment_id, step_order),
    )
    db.commit()
    return db.execute("SELECT id FROM send_queue WHERE enrollment_id=? AND step_order=? ORDER BY id DESC LIMIT 1", (enrollment_id, step_order)).fetchone()["id"]


def test_pause_mid_sequence_cancels_only_that_enrollments_pending_row(setup):
    db = setup["db"]
    eid_a = _enroll(setup, setup["cid"], "D1", "a@ex.test")
    eid_b = _enroll(setup, setup["cid"], "D2", "b@ex.test")
    grant_synthetic_permission(db, "a@ex.test")
    grant_synthetic_permission(db, "b@ex.test")
    q_a = _stage_row(db, dot="D1", recipient="a@ex.test", campaign_id=setup["cid"], enrollment_id=eid_a, sender_account_id=setup["sid1"], step_order=1)
    q_b = _stage_row(db, dot="D2", recipient="b@ex.test", campaign_id=setup["cid"], enrollment_id=eid_b, sender_account_id=setup["sid1"], step_order=1)

    r = setup["client"].post(f"/api/enrollments/{eid_a}/status", json={"status": "paused"})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["status"] == "paused"
    assert body["queue_cancelled"] == 1

    row_a = db.execute("SELECT status FROM send_queue WHERE id=?", (q_a,)).fetchone()
    row_b = db.execute("SELECT status FROM send_queue WHERE id=?", (q_b,)).fetchone()
    assert row_a["status"] == "cancelled"
    assert row_b["status"] == "pending", "other enrollment's row must remain pending"


def test_resume_re_stages_same_step_never_skips(setup):
    db = setup["db"]
    eid = _enroll(setup, setup["cid"], "D3", "c@ex.test")
    grant_synthetic_permission(db, "c@ex.test")
    # simulate step 1 was staged and step advanced at enqueue time
    q1 = _stage_row(db, dot="D3", recipient="c@ex.test", campaign_id=setup["cid"], enrollment_id=eid, sender_account_id=setup["sid1"], step_order=1)
    db.execute("UPDATE enrollments SET step=1 WHERE id=?", (eid,))
    db.commit()

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "paused"})
    assert r.status_code == 200
    assert r.json()["queue_cancelled"] == 1
    assert db.execute("SELECT status FROM send_queue WHERE id=?", (q1,)).fetchone()["status"] == "cancelled"

    r = setup["client"].post(f"/api/enrollments/{eid}/status", json={"status": "active"})
    assert r.status_code == 200
    body = r.json()
    assert body["steps_rewound"] == 1
    enr = db.execute("SELECT step, status FROM enrollments WHERE id=?", (eid,)).fetchone()
    assert enr["status"] == "active"
    assert int(enr["step"]) == 0, f"resume must rewind to re-stage cancelled step, got step={enr['step']}"

    # next enqueue re-stages SAME step (1), never skips to step 2
    db.execute("UPDATE enrollments SET next_follow_up='2000-01-01' WHERE id=?", (eid,))
    db.commit()
    out = setup["ses"].enqueue_due_enrollment_steps(batch=10)
    assert out["enqueued"] == 1, out
    rows = db.execute("SELECT id, step_order, status FROM send_queue WHERE enrollment_id=? ORDER BY id", (eid,)).fetchall()
    pending = [dict(r) for r in rows if r["status"] == "pending"]
    assert len(pending) == 1
    assert int(pending[0]["step_order"]) == 1, "must re-stage step 1, not skip to step 2"
    assert int(pending[0]["id"]) != q1, "must be a NEW queue row"
    # original row remains cancelled and marked rewound
    orig = db.execute("SELECT status, error FROM send_queue WHERE id=?", (q1,)).fetchone()
    assert orig["status"] == "cancelled"
    assert (orig["error"] or "").endswith("+rewound")


def test_repeated_close_of_old_enrollment_never_cancels_newer_enrollment_rows(setup):
    db = setup["db"]
    dot = "D4"
    # old enrollment (closed) for same dot/campaign
    eid_old = _enroll(setup, setup["cid"], dot, "old@ex.test")
    q_old = _stage_row(db, dot=dot, recipient="old@ex.test", campaign_id=setup["cid"], enrollment_id=eid_old, sender_account_id=setup["sid1"], step_order=1)
    r = setup["client"].post(f"/api/enrollments/{eid_old}/status", json={"status": "closed"})
    assert r.status_code == 200
    assert db.execute("SELECT status FROM send_queue WHERE id=?", (q_old,)).fetchone()["status"] == "cancelled"

    # newer enrollment for same dot/campaign (different contact) with its own pending row
    eid_new = _enroll(setup, setup["cid"], dot, "new@ex.test")
    q_new = _stage_row(db, dot=dot, recipient="new@ex.test", campaign_id=setup["cid"], enrollment_id=eid_new, sender_account_id=setup["sid1"], step_order=1)

    # repeat close on old enrollment (idempotent) must NOT touch new enrollment's row
    r2 = setup["client"].post(f"/api/enrollments/{eid_old}/status", json={"status": "closed"})
    assert r2.status_code == 200

    row_new = db.execute("SELECT status FROM send_queue WHERE id=?", (q_new,)).fetchone()
    row_old = db.execute("SELECT status FROM send_queue WHERE id=?", (q_old,)).fetchone()
    assert row_new["status"] == "pending", "newer enrollment's row must not be cancelled by old enrollment close"
    assert row_old["status"] == "cancelled"


def test_second_campaign_rows_untouched(setup):
    db = setup["db"]
    dot = "D5"
    eid_a = _enroll(setup, setup["cid"], dot, "same@ex.test")
    eid_b = _enroll(setup, setup["cid2"], dot, "same@ex.test")  # same dot/contact, different campaign
    q_a = _stage_row(db, dot=dot, recipient="same@ex.test", campaign_id=setup["cid"], enrollment_id=eid_a, sender_account_id=setup["sid1"], step_order=1)
    q_b = _stage_row(db, dot=dot, recipient="same@ex.test", campaign_id=setup["cid2"], enrollment_id=eid_b, sender_account_id=setup["sid1"], step_order=1)

    r = setup["client"].post(f"/api/enrollments/{eid_a}/status", json={"status": "paused"})
    assert r.status_code == 200
    assert r.json()["queue_cancelled"] == 1

    assert db.execute("SELECT status FROM send_queue WHERE id=?", (q_a,)).fetchone()["status"] == "cancelled"
    assert db.execute("SELECT status FROM send_queue WHERE id=?", (q_b,)).fetchone()["status"] == "pending", "second-campaign row must be untouched"


def test_cross_tenant_isolation_throughout(setup):
    db = setup["db"]
    dot = "D6"
    # enrollment in ws1/cid
    eid_ws1 = _enroll(setup, setup["cid"], dot, "tenant@ex.test")
    q_ws1 = _stage_row(db, dot=dot, recipient="tenant@ex.test", campaign_id=setup["cid"], enrollment_id=eid_ws1, sender_account_id=setup["sid1"], step_order=1)

    # enrollment in ws2/other campaign for SAME dot
    eid_ws2 = _enroll(setup, setup["cid_other"], dot, "tenant-other@ex.test")
    q_ws2 = _stage_row(db, dot=dot, recipient="tenant-other@ex.test", campaign_id=setup["cid_other"], enrollment_id=eid_ws2, sender_account_id=setup["sid2"], step_order=1)

    # pause ws1 enrollment
    r = setup["client"].post(f"/api/enrollments/{eid_ws1}/status", json={"status": "paused"})
    assert r.status_code == 200

    assert db.execute("SELECT status FROM send_queue WHERE id=?", (q_ws1,)).fetchone()["status"] == "cancelled"
    ws2_row = db.execute("SELECT status, campaign_id, enrollment_id FROM send_queue WHERE id=?", (q_ws2,)).fetchone()
    assert ws2_row["status"] == "pending", "cross-tenant row must never be touched"
    assert int(ws2_row["campaign_id"]) == int(setup["cid_other"])
    assert int(ws2_row["enrollment_id"]) == int(eid_ws2)

    # also cannot mutate other-tenant enrollment via API as wrong-tenant context? actor is member of ws2 too here;
    # but isolation is proven by row scoping: closing ws1 never touches ws2. Close ws2's own enrollment separately.
    r2 = setup["client"].post(f"/api/enrollments/{eid_ws2}/status", json={"status": "closed"})
    assert r2.status_code == 200
    assert db.execute("SELECT status FROM send_queue WHERE id=?", (q_ws2,)).fetchone()["status"] == "cancelled"
    # ws1 row remains cancelled (not flipped back)
    assert db.execute("SELECT status FROM send_queue WHERE id=?", (q_ws1,)).fetchone()["status"] == "cancelled"
