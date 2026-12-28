"""Enrollment caps/limits proofs (actual current behavior).

Pins (round-22 OC-1):
1) campaign.enrollment_limit boundary behavior as implemented today
2) per-lead re-enrollment after completed/closed (exhausted) status
3) same lead active in another campaign
4) whether paused enrollments count toward caps/tranche

Synthetic fixtures only. Notes gaps honestly where behavior is risky.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness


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

    cid = ws.create_campaign(db, wsid, "Limit Campaign", "recruiting", "stan@truckprovider.com")
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid,))
    db.commit()

    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(env["odb"]))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(env["fdb"]))
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    client = TestClient(app)

    yield {"db": db, "ws": ws, "cid": cid, "sid": sid, "wsid": wsid, "client": client, "env": env, "ses": ses}
    db.close()


def _enroll_api(setup, campaign_id, dot, email):
    return setup["client"].post(f"/api/campaigns/{campaign_id}/enroll", json={"dot_number": dot, "email": email})


def test_enrollment_limit_boundary_actual_behavior_not_enforced_by_enroll_contact(setup):
    """Actual behavior: campaigns.enrollment_limit is NOT enforced by workspaces.enroll_contact()/enroll API.
    At cap and at cap+1, enrollments are still created. (Gap: limit field exists but no boundary guard here;
    legacy assign_campaign enforces limit against outreach_leads, different path.)"""
    db = setup["db"]
    cid = setup["cid"]
    db.execute("UPDATE campaigns SET enrollment_limit=2 WHERE id=?", (cid,))
    db.commit()

    r1 = _enroll_api(setup, cid, "DOT1", "one@synthetic.example.com")
    r2 = _enroll_api(setup, cid, "DOT2", "two@synthetic.example.com")
    r3 = _enroll_api(setup, cid, "DOT3", "three@synthetic.example.com")  # cap+1

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 200
    b1, b2, b3 = r1.json(), r2.json(), r3.json()
    assert b1["created"] is True
    assert b2["created"] is True
    # actual: cap is not enforced at boundary
    assert b3["created"] is True, f"expected actual behavior: cap+1 still created; got {b3}"

    rows = db.execute("SELECT dot_number, status FROM enrollments WHERE campaign_id=? ORDER BY id", (cid,)).fetchall()
    assert [r["dot_number"] for r in rows] == ["DOT1", "DOT2", "DOT3"]
    assert all(r["status"] == "active" for r in rows)
    total = db.execute("SELECT count(*) c FROM enrollments WHERE campaign_id=?", (cid,)).fetchone()["c"]
    assert total == 3  # over configured limit=2


def test_completed_or_closed_lead_can_reenroll_as_new_cycle(setup):
    """Actual behavior: a lead/contact can re-enroll after completed/closed (exhausted) status.
    enroll_contact creates a new cycle when no active enrollment exists for same campaign+dot+email."""
    db = setup["db"]
    ws = setup["ws"]
    cid = setup["cid"]

    r1 = ws.enroll_contact(db, cid, "DOT9", "done@synthetic.example.com", "stan@truckprovider.com", sequence_id=None)
    db.commit()
    assert r1["created"] is True
    assert int(r1["cycle"]) == 1
    eid1 = int(r1["enrollment_id"])

    # completed (exhausted) -> re-enroll allowed
    db.execute("UPDATE enrollments SET status='completed', close_reason='sequence_complete', closed_at='2026-01-01' WHERE id=?", (eid1,))
    db.commit()
    r2 = ws.enroll_contact(db, cid, "DOT9", "done@synthetic.example.com", "stan@truckprovider.com", sequence_id=None)
    db.commit()
    assert r2["created"] is True
    assert int(r2["cycle"]) == 2
    assert int(r2["enrollment_id"]) != eid1

    # close the new one, then closed -> re-enroll allowed
    eid2 = int(r2["enrollment_id"])
    db.execute("UPDATE enrollments SET status='closed', close_reason='operator_removed', closed_at='2026-01-02' WHERE id=?", (eid2,))
    db.commit()
    r3 = ws.enroll_contact(db, cid, "DOT9", "done@synthetic.example.com", "stan@truckprovider.com", sequence_id=None)
    db.commit()
    assert r3["created"] is True
    assert int(r3["cycle"]) == 3

    rows = db.execute(
        "SELECT id, status, cycle FROM enrollments WHERE campaign_id=? AND dot_number=? AND lower(contact_email)=? ORDER BY id",
        (cid, "DOT9", "done@synthetic.example.com"),
    ).fetchall()
    assert [(r["status"], int(r["cycle"])) for r in rows] == [("completed", 1), ("closed", 2), ("active", 3)]


def test_lead_active_in_another_campaign_is_allowed_independent_enrollment(setup):
    """Actual behavior: same lead/contact can be actively enrolled in another campaign.
    enroll_contact scopes uniqueness by (campaign, dot_number, contact_email, active)."""
    db = setup["db"]
    ws = setup["ws"]
    wsid = setup["wsid"]
    cid1 = setup["cid"]
    cid2 = ws.create_campaign(db, wsid, "Other Campaign", "recruiting", "stan@truckprovider.com")
    db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid2,))
    db.execute("UPDATE campaigns SET active=1 WHERE id=?", (cid2,))
    db.commit()

    r1 = ws.enroll_contact(db, cid1, "DOT-SHARED", "shared@synthetic.example.com", "stan@truckprovider.com", sequence_id=None)
    r2 = ws.enroll_contact(db, cid2, "DOT-SHARED", "shared@synthetic.example.com", "stan@truckprovider.com", sequence_id=None)
    db.commit()

    assert r1["created"] is True
    assert r2["created"] is True
    assert int(r1["enrollment_id"]) != int(r2["enrollment_id"])

    rows = db.execute(
        "SELECT campaign_id, dot_number, status FROM enrollments WHERE dot_number=? ORDER BY campaign_id",
        ("DOT-SHARED",),
    ).fetchall()
    assert [(int(r["campaign_id"]), r["dot_number"], r["status"]) for r in rows] == [
        (cid1, "DOT-SHARED", "active"),
        (int(cid2), "DOT-SHARED", "active"),
    ]


def test_paused_enrollments_count_toward_fill_audience_tranche_not_enrollment_limit(setup):
    """Actual behavior: paused enrollments DO count toward fill_audience tranche sizing/remaining
    (it counts all enrollments for campaign, all statuses). enrollment_limit is not consulted by fill_audience.
    Gap: paused rows consume tranche capacity; enrollment_limit is not enforced on this path."""
    db = setup["db"]
    cid = setup["cid"]
    wsid = setup["wsid"]

    # make enrollment_limit irrelevant but set it to show it's not the mechanism
    db.execute("UPDATE campaigns SET enrollment_limit=1 WHERE id=?", (cid,))
    # create paused enrollment rows directly
    db.execute(
        "INSERT INTO enrollments(workspace_id,campaign_id,dot_number,contact_email,status,sequence_id,enrolled_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (wsid, cid, "DOTP1", "p1@synthetic.example.com", "paused", None, "2026-01-01", "2026-01-01"),
    )
    db.execute(
        "INSERT INTO enrollments(workspace_id,campaign_id,dot_number,contact_email,status,sequence_id,enrolled_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (wsid, cid, "DOTP2", "p2@synthetic.example.com", "paused", None, "2026-01-01", "2026-01-01"),
    )
    db.commit()

    # fake FMCSA leads table in attached schema context
    db.execute("ATTACH DATABASE ':memory:' AS fmcsa")
    db.execute("CREATE TABLE fmcsa.leads(dot_number TEXT, email_address TEXT, power_units INTEGER)")
    for n in range(10):
        db.execute("INSERT INTO fmcsa.leads(dot_number,email_address,power_units) VALUES(?,?,?)", (f"FD{n}", f"fd{n}@synthetic.example.com", 100-n))
    db.commit()

    # tranche = min(max(200, cap*30), max_rows) => min(200,5)=5; already=2 paused (counted) => remaining 3
    import app.workspace_api as wapi
    res = wapi.fill_audience(db, cid, wsid, min_trucks=1, max_rows=5)
    assert res["tranche"] == 5
    assert res["inserted"] == 3  # only remaining after paused rows counted
    assert res["total_enrolled"] == 5  # 2 paused + 3 inserted
