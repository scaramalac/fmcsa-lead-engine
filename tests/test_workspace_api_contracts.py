"""Workspace API contract proofs (round 2).

Pins:
- response envelope stability for workspace-scoped list endpoints
- 403 vs 404 semantics for cross-tenant access
- pagination/ordering stability
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    sqlite3.connect(str(fdb)).close()

    import app.workspace_api as wapi
    import app.workspaces as ws

    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(out))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(fdb))

    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    seed.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, active INTEGER DEFAULT 0)")
    seed.execute(
        """CREATE TABLE IF NOT EXISTS sender_accounts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT DEFAULT '', sender_email TEXT NOT NULL,
        sender_name TEXT DEFAULT '', smtp_username TEXT DEFAULT '', app_password TEXT DEFAULT '',
        reply_to TEXT DEFAULT '', daily_limit INTEGER DEFAULT 40, enabled INTEGER DEFAULT 1,
        workspace_id INTEGER, warmup_enabled INTEGER NOT NULL DEFAULT 0, ramp_start TEXT NOT NULL DEFAULT '',
        created_at TEXT)"""
    )
    seed.execute(
        """CREATE TABLE IF NOT EXISTS send_queue(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, template_id INTEGER, sequence_id INTEGER,
        step_order INTEGER, recipient TEXT, subject TEXT, body TEXT, status TEXT, scheduled_at TEXT,
        attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', created_at TEXT, updated_at TEXT,
        logical_id TEXT, sender_account_id INTEGER, campaign_id INTEGER)"""
    )
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.commit()
    seed.close()

    import app.google_auth as ga

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app

    return TestClient(app), str(out)


def _ids(out):
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    tp = conn.execute("SELECT id FROM workspaces WHERE slug='truck-provider'").fetchone()["id"]
    cy = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()["id"]
    conn.close()
    return int(tp), int(cy)


def _seed_campaign(out, campaign_id, workspace_id, *, with_membership=False):
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    if with_membership:
        conn.execute(
            "INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,'stan@truckprovider.com','owner','2026-01-01')",
            (workspace_id,),
        )
    conn.execute("INSERT OR IGNORE INTO campaigns(id,name,active) VALUES(?,?,0)", (campaign_id, f"camp-{campaign_id}"))
    conn.execute(
        "INSERT OR IGNORE INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,created_at,updated_at) VALUES(?,?,'active','2026-01-01','2026-01-01')",
        (campaign_id, workspace_id),
    )
    conn.commit()
    conn.close()


def test_list_workspaces_envelope_stable(env):
    client, _out = env
    r = client.get("/api/workspaces")
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"workspaces", "actor"}
    assert body["actor"] == "stan@truckprovider.com"
    assert isinstance(body["workspaces"], list)
    assert body["workspaces"], "bootstrapped owner should see at least one workspace"
    ws0 = body["workspaces"][0]
    for key in ("id", "slug", "name", "brand_label", "status", "visual_color", "configured", "postal_address", "signature_block", "role", "campaigns"):
        assert key in ws0
    assert isinstance(ws0["campaigns"], list)


def test_list_senders_envelope_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    conn = sqlite3.connect(out)
    conn.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,reply_to,daily_limit,enabled,workspace_id,warmup_enabled,ramp_start,created_at) VALUES('L','a@tp.example.com','A','a@tp.example.com',40,1,?,0,'','2026-01-01')",
        (tp,),
    )
    conn.commit()
    conn.close()

    r = client.get(f"/api/workspaces/{tp}/senders")
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"senders"}
    assert len(body["senders"]) == 1
    row = body["senders"][0]
    for key in ("id", "label", "sender_email", "sender_name", "reply_to", "daily_limit", "enabled", "ramp_start", "created_at", "effective_cap"):
        assert key in row
    assert "app_password" not in row
    assert "smtp_username" not in row


def test_enrollments_envelope_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    _seed_campaign(out, 5, tp)
    conn = sqlite3.connect(out)
    conn.execute(
        "INSERT INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,status,step,enrolled_at,updated_at) VALUES(5,?,'111','a@example.com','active',0,'2026-01-01','2026-01-01')",
        (tp,),
    )
    conn.commit()
    conn.close()

    r = client.get("/api/campaigns/5/enrollments")
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"campaign_id", "counts", "enrollments"}
    assert body["campaign_id"] == 5
    assert body["counts"] == {"active": 1}
    assert len(body["enrollments"]) == 1
    row = body["enrollments"][0]
    for key in ("id", "dot_number", "contact_email", "status", "step", "cycle", "next_follow_up", "enrolled_at", "sequence_id"):
        assert key in row


def test_outbox_envelope_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    _seed_campaign(out, 6, tp)
    conn = sqlite3.connect(out)
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,campaign_id) VALUES('d1','x@example.com','s','b','pending','2001-01-01','2001-01-01','2001-01-01',1,6)"
    )
    conn.commit()
    conn.close()

    r = client.get(f"/api/outbox?workspace={tp}")
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"workspace_id", "sent_today", "counts", "upcoming", "uncertain"}
    assert body["workspace_id"] == tp
    assert isinstance(body["sent_today"], int)
    assert body["counts"].get("pending") == 1
    assert isinstance(body["uncertain"], list)
    row = body["upcoming"][0]
    for key in ("id", "dot_number", "recipient", "subject", "status", "scheduled_at", "attempts", "step_order", "campaign_id", "error", "campaign_name", "lifecycle"):
        assert key in row


def test_audit_log_envelope_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    # generate an audit entry via a real mutation
    r = client.post(f"/api/workspaces/{tp}/tags", json={"email": "x@example.com", "tag": "fleet"})
    assert r.status_code == 200

    r = client.get(f"/api/workspaces/{tp}/audit-log")
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"entries"}
    assert isinstance(body["entries"], list)
    assert body["entries"]
    entry = body["entries"][0]
    for key in ("id", "ts", "actor_email", "workspace_id", "action", "entity", "entity_id", "detail"):
        assert key in entry


def test_tags_envelope_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    from app.tags import ensure_tags_schema
    ensure_tags_schema(conn)
    conn.execute("INSERT INTO contact_tags(workspace_id,email,tag) VALUES(?,?,?)", (tp, "a@example.com", "vip"))
    conn.commit()
    conn.close()

    r = client.get(f"/api/workspaces/{tp}/tags")
    assert r.status_code == 200
    assert set(r.json().keys()) == {"tags"}
    assert r.json()["tags"] == [{"tag": "vip", "uses": 1, "contacts": 1}]

    r = client.get(f"/api/workspaces/{tp}/tags", params={"email_addr": "a@example.com"})
    assert r.status_code == 200
    assert r.json() == {"email": "a@example.com", "tags": ["vip"]}

    r = client.get(f"/api/workspaces/{tp}/tags", params={"tag": "vip"})
    assert r.status_code == 200
    assert r.json() == {"tag": "vip", "emails": ["a@example.com"]}


def test_assignments_envelope_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    conn = sqlite3.connect(out)
    conn.row_factory = sqlite3.Row
    from app.assignments import ensure_assignments_schema
    ensure_assignments_schema(conn)
    conn.execute(
        "INSERT INTO thread_assignments(workspace_id,thread_key,assignee_email,assigned_by,status,updated_at) VALUES(?,?,?,?, 'open','2026-01-01')",
        (tp, "lead@example.com", "stan@truckprovider.com", "stan@truckprovider.com"),
    )
    conn.commit()
    conn.close()

    r = client.get(f"/api/workspaces/{tp}/assignments")
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"assignments"}
    assert isinstance(body["assignments"], dict)
    assert "lead@example.com" in body["assignments"]


def test_cross_tenant_workspace_scoped_lists_403(env):
    client, out = env
    _tp, cy = _ids(out)
    # stan is NOT a member of cybersecurity workspace
    for path in (
        f"/api/workspaces/{cy}/senders",
        f"/api/workspaces/{cy}/readiness",
        f"/api/workspaces/{cy}/tags",
        f"/api/workspaces/{cy}/assignments",
        f"/api/workspaces/{cy}/audit-log",
    ):
        r = client.get(path)
        assert r.status_code == 403, (path, r.status_code, r.text[:120])


def test_cross_tenant_enrollments_403_not_404(env):
    client, out = env
    _tp, cy = _ids(out)
    _seed_campaign(out, 77, cy, with_membership=False)  # exists in other workspace
    r = client.get("/api/campaigns/77/enrollments")
    assert r.status_code == 403
    # nonexistent campaign is 404 (contrast: existence is not leaked by wrong-status here,
    # but the resource truly missing returns 404)
    r2 = client.get("/api/campaigns/999999/enrollments")
    assert r2.status_code == 404


def test_cross_tenant_campaign_context_403_not_404(env):
    client, out = env
    _tp, cy = _ids(out)
    _seed_campaign(out, 78, cy, with_membership=False)
    r = client.get("/api/campaigns/78/context")
    assert r.status_code == 403
    r2 = client.get("/api/campaigns/999999/context")
    assert r2.status_code == 404


def test_cross_tenant_outbox_403(env):
    client, out = env
    _tp, cy = _ids(out)
    # no membership in cyber -> forbidden
    r = client.get(f"/api/outbox?workspace={cy}")
    assert r.status_code == 403


def test_enrollments_ordering_and_limit_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    _seed_campaign(out, 5, tp)
    conn = sqlite3.connect(out)
    rows = [
        (5, tp, "300", "c@example.com", "active", 0, "2026-01-03", "2026-01-03"),
        (5, tp, "100", "a@example.com", "active", 0, "2026-01-01", "2026-01-01"),
        (5, tp, "200", "b@example.com", "active", 0, "2026-01-02", "2026-01-02"),
    ]
    conn.executemany(
        "INSERT INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,status,step,enrolled_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()

    r = client.get("/api/campaigns/5/enrollments?limit=2")
    assert r.status_code == 200
    body = r.json()
    assert [e["dot_number"] for e in body["enrollments"]] == ["100", "200"]
    assert body["counts"]["active"] == 3  # counts reflect full campaign, not page


def test_outbox_ordering_and_limit_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    _seed_campaign(out, 6, tp)
    conn = sqlite3.connect(out)
    # insert out of order; scheduled_at drives ordering
    for dot, sched in [("d3", "2001-01-03T00:00:00Z"), ("d1", "2001-01-01T00:00:00Z"), ("d2", "2001-01-02T00:00:00Z")]:
        conn.execute(
            "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,campaign_id) VALUES(?,?,?,?, 'pending',?,'2001-01-01','2001-01-01',1,6)",
            (dot, f"{dot}@example.com", "s", "b", sched),
        )
    conn.commit()
    conn.close()

    r = client.get(f"/api/outbox?workspace={tp}&limit=2")
    assert r.status_code == 200
    body = r.json()
    assert [u["dot_number"] for u in body["upcoming"]] == ["d1", "d2"]


def test_senders_ordering_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    conn = sqlite3.connect(out)
    # insert higher id first by inserting then another; ids auto-increment in order
    conn.execute("INSERT INTO sender_accounts(label,sender_email,workspace_id,daily_limit,enabled,created_at) VALUES('b','b@tp.example.com',?,40,1,'2026-01-01')", (tp,))
    conn.execute("INSERT INTO sender_accounts(label,sender_email,workspace_id,daily_limit,enabled,created_at) VALUES('a','a@tp.example.com',?,40,1,'2026-01-01')", (tp,))
    conn.commit()
    conn.close()

    r = client.get(f"/api/workspaces/{tp}/senders")
    assert r.status_code == 200
    ids = [s["id"] for s in r.json()["senders"]]
    emails = [s["sender_email"] for s in r.json()["senders"]]
    assert ids == sorted(ids)
    assert emails == ["b@tp.example.com", "a@tp.example.com"]


def test_audit_log_ordering_and_limit_stable(env):
    client, out = env
    tp, _cy = _ids(out)
    # generate several audit entries
    for t in ["alpha", "beta", "gamma"]:
        rr = client.post(f"/api/workspaces/{tp}/tags", json={"email": f"{t}@example.com", "tag": t})
        assert rr.status_code == 200

    r = client.get(f"/api/workspaces/{tp}/audit-log?limit=2")
    assert r.status_code == 200
    body = r.json()
    assert len(body["entries"]) == 2
    # newest first (id DESC)
    ids = [e["id"] for e in body["entries"]]
    assert ids == sorted(ids, reverse=True)
    assert body["entries"][0]["detail"]  # detail present
