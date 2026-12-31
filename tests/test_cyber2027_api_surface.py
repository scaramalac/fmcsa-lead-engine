"""Cyber2027 operator-surface API proofs (OC-9).

Pins status aggregation scoping, approval-key rejection, preview dry-run no-write,
enrollment canonical dedupe, and release-blocker approval transitions.
"""
import json
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import cyber2027 as c27


@pytest.fixture(autouse=True)
def _post_warmup_policy_mode(monkeypatch):
    """These modules pin behavior under the standard post-warmup fleet policy
    (15+ band) they were written for. The warmup band itself — 10-14 eligible,
    15+ held-deferred, recheck never size-gated — is pinned explicitly in
    tests/test_cyber2027_warmup_band.py (operator directive Dec 31)."""
    monkeypatch.setattr(c27, "warmup_is_active", lambda conn, on_date=None: False)
from tests.test_cyber2027 import _manifest


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    import app.google_auth as ga

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app

    with TestClient(app):
        pass
    import app.workspaces as ws

    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute(
        "INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')"
    )
    seed.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')"
    )
    seed.execute(
        "INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(3, 'Other Workspace', 'other', '2026-12-27T00:00:00')"
    )
    seed.commit()
    seed.close()
    return TestClient(app), str(out)


def _registry(tmp_path, monkeypatch, rows):
    reg_path = str(tmp_path / "fmcsa.db")
    reg = sqlite3.connect(reg_path)
    reg.execute(
        "CREATE TABLE leads (dot_number TEXT, legal_name TEXT, email_address TEXT, truck_units INTEGER,"
        " power_units INTEGER, usdot_status TEXT, carrier_operation TEXT, authority_status TEXT,"
        " authority_type TEXT, cargo_types TEXT, mcs150_date TEXT, phy_state TEXT, phy_country TEXT, classdef TEXT)"
    )
    for r in rows:
        reg.execute("INSERT INTO leads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", r)
    reg.commit()
    reg.close()
    monkeypatch.setenv("FMCSA_DB_PATH", reg_path)


def _seed_business(conn, *, wsid, dot, legal, email, status="active", arm="A", phase=None):
    now = "2026-12-27T00:00:00Z"
    key = c27.canonical_business_key(legal, "1 Main", "Dallas", "TX")
    cur = conn.execute(
        """INSERT INTO cyber2027_business(workspace_id, canonical_key, dot_number, legal_name, email, arm,
           permission_evidence, status, eligibility_json, source, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            wsid,
            key,
            dot,
            legal,
            email,
            arm,
            "doc",
            status,
            json.dumps({"verdict": "eligible" if status == "active" else status, "reasons": [], "evidence": {}}),
            "test",
            now,
            now,
        ),
    )
    biz_id = cur.lastrowid
    if phase:
        conn.execute(
            "INSERT INTO cyber2027_series(business_id, phase, intro_step, acceptances_json, newsletter_issue, updated_at) VALUES(?,?,?,?,?,?)",
            (biz_id, phase, 1, "[]", 1, now),
        )
    return biz_id


def test_status_aggregation_exact_and_workspace_scoped(env):
    client, db = env
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    c27.ensure_cyber2027_schema(conn)
    # cyber workspace (id 2) synthetic series
    _seed_business(conn, wsid=2, dot="1001", legal="Alpha Carrier LLC", email="a@x.test", status="active", arm="A", phase="intro")
    _seed_business(conn, wsid=2, dot="1002", legal="Beta Carrier LLC", email="b@x.test", status="active", arm="B", phase="newsletter")
    _seed_business(conn, wsid=2, dot="1003", legal="Gamma Carrier LLC", email="g@x.test", status="held", arm="")
    _seed_business(conn, wsid=2, dot="1004", legal="Delta Carrier LLC", email="d@x.test", status="excluded", arm="")
    # different workspace seeded differently - must not leak into cyber status
    _seed_business(conn, wsid=3, dot="9001", legal="Foreign One LLC", email="f1@x.test", status="active", arm="A", phase="intro")
    _seed_business(conn, wsid=3, dot="9002", legal="Foreign Two LLC", email="f2@x.test", status="active", arm="B", phase="intro")
    _seed_business(conn, wsid=3, dot="9003", legal="Foreign Three LLC", email="f3@x.test", status="excluded", arm="")
    # pending queue row only for cyber series
    cyber_series_id = conn.execute(
        "SELECT s.id FROM cyber2027_series s JOIN cyber2027_business b ON b.id=s.business_id WHERE b.workspace_id=2 ORDER BY s.id LIMIT 1"
    ).fetchone()["id"]
    foreign_series_id = conn.execute(
        "SELECT s.id FROM cyber2027_series s JOIN cyber2027_business b ON b.id=s.business_id WHERE b.workspace_id=3 ORDER BY s.id LIMIT 1"
    ).fetchone()["id"]
    conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,cyber2027_series_id)
           VALUES('1001','a@x.test','s','b','pending','2026-12-27T00:00:00Z',0,'','2026-12-27T00:00:00Z','2026-12-27T00:00:00Z',?)""",
        (cyber_series_id,),
    )
    conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,cyber2027_series_id)
           VALUES('9001','f1@x.test','s','b','pending','2026-12-27T00:00:00Z',0,'','2026-12-27T00:00:00Z','2026-12-27T00:00:00Z',?)""",
        (foreign_series_id,),
    )
    conn.commit()
    conn.close()

    r = client.get("/api/cyber2027/status")
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["business_counts"] == {"active": 2, "held": 1, "excluded": 1}
    assert body["series_phases"] == {"intro": 1, "newsletter": 1}
    assert body["pending_queue_rows"] == 1
    assert body["content_records"] == 0
    assert body["content_complete"] is False


def test_approvals_reject_unknown_keys(env):
    client, db = env
    r = client.post(
        "/api/cyber2027/approvals",
        json={"bogus_key": True, "c3_pricing_confirmed": True, "__proto__": True},
    )
    assert r.status_code == 200, r.text[:300]
    approvals = r.json()["approvals"]
    assert approvals["c3_pricing_confirmed"] is True
    assert "bogus_key" not in approvals
    assert "__proto__" not in approvals

    conn = sqlite3.connect(db)
    row = conn.execute("SELECT value FROM settings WHERE key='cyber2027_content_approvals'").fetchone()
    conn.close()
    stored = json.loads(row[0])
    assert stored == {"c3_pricing_confirmed": True}


def test_preview_dry_run_evaluates_and_writes_nothing(env, tmp_path, monkeypatch):
    client, db = env
    _registry(
        tmp_path,
        monkeypatch,
        [
            ("555001", "Small Carrier LLC", "small@example.org", 10, 10, "active", "interstate", "active", "common", "general freight", "2026-06-01", "IL", "US", "AUTHORIZED FOR HIRE - PROPERTY"),
            ("555002", "Big Carrier LLC", "big@example.org", 55, 60, "active", "interstate", "active", "common", "general freight", "2026-06-01", "IL", "US", "AUTHORIZED FOR HIRE - PROPERTY"),
            ("555003", "Held Carrier LLC", "held@example.org", None, None, "active", "interstate", "active", "common", "general freight", "2026-06-01", "IL", "US", "AUTHORIZED FOR HIRE - PROPERTY"),
        ],
    )

    conn = sqlite3.connect(db)
    c27.ensure_cyber2027_schema(conn)
    tables = [
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
    ]
    before = {t: conn.execute(f"SELECT count(*) FROM [{t}]").fetchone()[0] for t in tables}
    conn.close()

    r = client.post("/api/cyber2027/preview", json={"dot_numbers": ["555001", "555002", "555003", "999999"]})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["counts"] == {"eligible": 1, "excluded": 1, "held": 2}
    assert [x["dot_number"] for x in body["eligible"]] == ["555002"]
    assert body["eligible"][0]["arm"] in ("A", "B")
    assert [x["dot_number"] for x in body["excluded"]] == ["555001"]
    assert "below 15 trucks" in " ".join(body["excluded"][0]["reasons"]).lower()
    held_dots = {x["dot_number"] for x in body["held"]}
    assert held_dots == {"555003", "999999"}

    conn = sqlite3.connect(db)
    after = {t: conn.execute(f"SELECT count(*) FROM [{t}]").fetchone()[0] for t in tables}
    conn.close()
    assert after == before


def test_enroll_refuses_second_enrollment_for_same_canonical_business(env, tmp_path, monkeypatch):
    client, _ = env
    _registry(
        tmp_path,
        monkeypatch,
        [
            ("555010", "Same Biz LLC", "same1@example.org", 55, 60, "active", "interstate", "active", "common", "general freight", "2026-06-01", "TX", "US", "AUTHORIZED FOR HIRE - PROPERTY"),
            ("555011", "Same Biz LLC", "same2@example.org", 70, 72, "active", "interstate", "active", "common", "general freight", "2026-06-01", "TX", "US", "AUTHORIZED FOR HIRE - PROPERTY"),
        ],
    )
    p = {"dot_number": "555010", "permission_evidence": "signed engagement letter 2026-12-27"}
    r1 = client.post("/api/cyber2027/enroll", json=p)
    assert r1.status_code == 200, r1.text[:300]
    assert r1.json().get("outcome") == "enrolled"

    r2 = client.post(
        "/api/cyber2027/enroll",
        json={"dot_number": "555011", "permission_evidence": "signed engagement letter 2026-12-27"},
    )
    assert r2.status_code == 200, r2.text[:300]
    body = r2.json()
    assert body.get("outcome") == "duplicate"
    assert body.get("ok") is False
    assert "deduped" in (body.get("note") or "").lower()


def test_release_blockers_reflect_approval_transitions_both_directions(env):
    client, _ = env
    # unapproved -> blockers present
    blockers = c27.content_release_blockers("C3A", {})
    assert blockers
    assert any("pricing unconfirmed" in b for b in blockers)

    r1 = client.post("/api/cyber2027/approvals", json={"c3_pricing_confirmed": True})
    assert r1.status_code == 200
    approvals = r1.json()["approvals"]
    assert c27.content_release_blockers("C3A", approvals) == []
    assert c27.content_release_blockers("C3B", approvals) == []

    panel = client.get("/api/cyber2027/panel").json()
    assert "C3A" not in panel["release_blockers"]
    assert "C3B" not in panel["release_blockers"]

    # transition back -> blockers return
    r2 = client.post("/api/cyber2027/approvals", json={"c3_pricing_confirmed": False})
    assert r2.status_code == 200
    approvals2 = r2.json()["approvals"]
    blocked_again = c27.content_release_blockers("C3A", approvals2)
    assert blocked_again
    assert any("pricing unconfirmed" in b for b in blocked_again)

    panel2 = client.get("/api/cyber2027/panel").json()
    assert "C3A" in panel2["release_blockers"]
    assert "C3B" in panel2["release_blockers"]


def test_content_endpoint_returns_imported_records(env):
    """The copy viewer endpoint: all imported records read-only, ordered, viewer-scoped.
    Internal notes ARE included — they are operator guidance by design (the outgoing-render
    isolation is proven separately in test_cyber2027.py)."""
    client, db_path = env
    import sqlite3 as sq
    conn = sq.connect(db_path)
    conn.row_factory = sq.Row
    from app import cyber2027 as c27
    c27.ensure_cyber2027_schema(conn)
    conn.execute(
        "INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (c27.PROGRAM_KEY, "I1A", "intro", "A", 1, '["s1","s2"]', "body text", "note for operators", "sha", "2026-12-28T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (c27.PROGRAM_KEY, "N1A", "newsletter", "A", 0, '["n1"]', "nl body", "", "sha", "2026-12-28T00:00:00Z"),
    )
    conn.commit()
    conn.close()
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 200, r.text[:200]
    recs = r.json()["records"]
    assert len(recs) == 2
    ids = {x["content_id"] for x in recs}
    assert ids == {"I1A", "N1A"}
    intro = next(x for x in recs if x["content_id"] == "I1A")
    assert intro["subjects"] == ["s1", "s2"]
    assert intro["body"] == "body text"
    assert intro["internal_note"] == "note for operators"
    assert intro["step"] == 1 and intro["arm"] == "A" and intro["kind"] == "intro"


def test_content_endpoint_empty_before_import(env):
    client, _ = env
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 200
    assert r.json()["records"] == []


def test_content_endpoint_survives_corrupted_subjects_json(env):
    """OC-7 round-23 finding: one row with malformed subjects_json must not 500 the whole
    copy viewer — the row degrades to empty subjects, other rows serve normally."""
    client, db_path = env
    import sqlite3 as sq
    conn = sq.connect(db_path)
    conn.row_factory = sq.Row
    from app import cyber2027 as c27
    c27.ensure_cyber2027_schema(conn)
    conn.execute(
        "INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (c27.PROGRAM_KEY, "BROKEN", "intro", "A", 1, "not-json{{{", "body", "", "sha", "2026-12-28T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (c27.PROGRAM_KEY, "HEALTHY", "intro", "A", 2, '["fine"]', "body2", "", "sha", "2026-12-28T00:00:00Z"),
    )
    conn.commit()
    conn.close()
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 200, "one corrupted row must never crash the endpoint"
    recs = {x["content_id"]: x for x in r.json()["records"]}
    assert recs["BROKEN"]["subjects"] == []
    assert recs["HEALTHY"]["subjects"] == ["fine"]
