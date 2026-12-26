"""QWEN-039: inbox/reply tenant-isolation regressions (synthetic, no network)."""
import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient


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
    c.close()

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        """CREATE TABLE leads(dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT, company_officer TEXT, docket_number TEXT, email TEXT,
  phone TEXT, cell_phone TEXT, authority_grant_date TEXT)"""
    )
    for dot, email in [("D_SHARED", "shared@x.test"), ("D_TP", "tp@x.test"), ("D_CY", "cy@x.test")]:
        fc.execute(
            "INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status,usdot_status,company_officer,docket_number,email,phone,cell_phone,authority_grant_date) VALUES(?,?,?,?,1,1,'high_confidence','2026-01-01','Active','','','','','','','')",
            (dot, f"{dot} Co", email, "TX"),
        )
    fc.commit()
    fc.close()
    return {"odb": odb, "fdb": fdb, "ses": ses}


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _seed(env):
    import app.workspaces as ws

    db = _conn(env)
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="owner@example.test")
    tp = ids["truck-provider"]
    cy = ids["cybersecurity"]
    db.execute(
        "INSERT INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES(1,'tp','tp@tp.test','TP',100,1,'2026-01-01',0,?)",
        (tp,),
    )
    db.execute(
        "INSERT INTO sender_accounts(id,label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled,workspace_id) VALUES(2,'cy','cy@cy.test','CY',100,1,'2026-01-01',0,?)",
        (cy,),
    )
    # workspace A (truck-provider) reply/thread
    db.execute(
        "INSERT INTO replies(id,dot_number,sender,subject,body,snippet,account_email,created_at,classification) VALUES(101,'D_SHARED','shared@x.test','tp subj','tp body','tp body','tp@tp.test','2026-01-01T10:00:00Z','')"
    )
    # workspace B (cyber) reply/thread - same sender address and same dot_number to probe leakage
    db.execute(
        "INSERT INTO replies(id,dot_number,sender,subject,body,snippet,account_email,created_at,classification) VALUES(202,'D_SHARED','shared@x.test','cy subj','cy body','cy body','cy@cy.test','2026-01-02T10:00:00Z','')"
    )
    # distinct per workspace
    db.execute(
        "INSERT INTO replies(id,dot_number,sender,subject,body,snippet,account_email,created_at,classification) VALUES(103,'D_TP','tp-only@x.test','tp only','tp only body','tp only','tp@tp.test','2026-01-03T10:00:00Z','')"
    )
    db.execute(
        "INSERT INTO replies(id,dot_number,sender,subject,body,snippet,account_email,created_at,classification) VALUES(204,'D_CY','cy-only@x.test','cy only','cy only body','cy only','cy@cy.test','2026-01-04T10:00:00Z','')"
    )
    # sent messages for conversation/detail context
    db.execute(
        "INSERT INTO sent_messages(id,dot_number,recipient,subject,body,status,created_at,sender_account_id) VALUES(1001,'D_SHARED','shared@x.test','out tp','out tp body','sent','2026-01-01T09:00:00Z',1)"
    )
    db.execute(
        "INSERT INTO sent_messages(id,dot_number,recipient,subject,body,status,created_at,sender_account_id) VALUES(1002,'D_SHARED','shared@x.test','out cy','out cy body','sent','2026-01-02T09:00:00Z',2)"
    )
    db.commit()
    db.close()
    return tp, cy


def test_reply_list_isolated_by_workspace_no_cross_tenant_leakage(tmp_path):
    env = _build_env(tmp_path)
    tp, cy = _seed(env)
    ses = env["ses"]

    tp_rows = ses.list_replies(limit=50, workspace=str(tp))["rows"]
    cy_rows = ses.list_replies(limit=50, workspace=str(cy))["rows"]

    tp_ids = {r["id"] for r in tp_rows}
    cy_ids = {r["id"] for r in cy_rows}

    assert tp_ids == {101, 103}
    assert cy_ids == {202, 204}
    assert tp_ids.isdisjoint(cy_ids)
    # shared dot_number / shared sender address must not leak across workspaces
    assert all(r["account_email"] == "tp@tp.test" for r in tp_rows)
    assert all(r["account_email"] == "cy@cy.test" for r in cy_rows)


def test_reply_list_all_scope_is_explicit_aggregate_only(tmp_path):
    # 'all' is the aggregate/operator view; scoped views must remain isolated (guard against accidental default-to-all)
    env = _build_env(tmp_path)
    tp, cy = _seed(env)
    ses = env["ses"]

    all_ids = {r["id"] for r in ses.list_replies(limit=50, workspace="all")["rows"]}
    tp_ids = {r["id"] for r in ses.list_replies(limit=50, workspace=str(tp))["rows"]}
    cy_ids = {r["id"] for r in ses.list_replies(limit=50, workspace=str(cy))["rows"]}

    assert all_ids == {101, 103, 202, 204}
    assert tp_ids == {101, 103}
    assert cy_ids == {202, 204}


def test_legacy_null_workspace_rows_visible_only_to_workspace_1_sender_scope(tmp_path):
    """Legacy NULL-workspace attribution (sender_account_id NULL) is visible only to workspace 1 scope."""
    env = _build_env(tmp_path)
    tp, cy = _seed(env)
    ses = env["ses"]
    db = _conn(env)
    # Legacy sent_message with NULL sender_account_id (predates workspace attribution)
    db.execute(
        "INSERT INTO sent_messages(id,dot_number,recipient,subject,body,status,created_at,sender_account_id) VALUES(2001,'D_SHARED','shared@x.test','legacy out','legacy body','sent','2026-01-05T09:00:00Z',NULL)"
    )
    db.commit()
    db.close()

    db = _conn(env)
    tp_scope_sql, tp_params = ses.workspace_scope(db, str(tp), "sm.sender_account_id")
    cy_scope_sql, cy_params = ses.workspace_scope(db, str(cy), "sm.sender_account_id")
    tp_ids = {r[0] for r in db.execute("SELECT sm.id FROM sent_messages sm WHERE 1=1" + tp_scope_sql, tp_params).fetchall()}
    cy_ids = {r[0] for r in db.execute("SELECT sm.id FROM sent_messages sm WHERE 1=1" + cy_scope_sql, cy_params).fetchall()}
    db.close()

    assert 2001 in tp_ids  # legacy NULL belongs to workspace 1 / truck-provider
    assert 2001 not in cy_ids
    # workspace-owned rows still isolated
    assert 1001 in tp_ids and 1001 not in cy_ids
    assert 1002 in cy_ids and 1002 not in tp_ids


def test_assignment_surfaces_are_workspace_scoped(tmp_path, monkeypatch):
    env = _build_env(tmp_path)
    tp, cy = _seed(env)
    import app.workspace_api as wapi
    import app.google_auth as ga

    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(env["odb"]))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(env["fdb"]))

    # memberships: owner in TP only
    db = _conn(env)
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES (?, 'owner@example.test', 'owner', '2026-01-01')", (tp,))
    db.commit()
    db.close()

    monkeypatch.setattr(ga, "current_email", lambda req: "owner@example.test")
    client = TestClient(__import__("app.main", fromlist=["app"]).app)

    # assign within visible workspace
    r = client.post(f"/api/workspaces/{tp}/assignments", json={"thread_key": "shared@x.test", "assignee": "owner@example.test"})
    assert r.status_code == 200, r.text[:200]
    listed_tp = client.get(f"/api/workspaces/{tp}/assignments")
    assert listed_tp.status_code == 200
    assert "shared@x.test" in (listed_tp.json().get("assignments") or {})

    # workspace B (no membership for this user) must not be readable/mutable
    listed_cy = client.get(f"/api/workspaces/{cy}/assignments")
    assert listed_cy.status_code == 403
    denied = client.post(f"/api/workspaces/{cy}/assignments", json={"thread_key": "shared@x.test", "assignee": "owner@example.test"})
    assert denied.status_code == 403

    # and workspace B's assignment map does not leak into A's
    db = _conn(env)
    db.execute(
        "INSERT INTO thread_assignments(workspace_id, thread_key, assignee_email, assigned_by, status, updated_at) VALUES (?, 'cy-secret@x.test', 'cy@example.test', 'cy@example.test', 'open', '2026-01-01')",
        (cy,),
    )
    db.commit()
    db.close()
    listed_tp2 = client.get(f"/api/workspaces/{tp}/assignments")
    keys = set((listed_tp2.json().get("assignments") or {}).keys())
    assert "cy-secret@x.test" not in keys
    assert "shared@x.test" in keys


def test_thread_detail_conversation_is_workspace_scoped(tmp_path):
    from fastapi import HTTPException

    env = _build_env(tmp_path)
    tp, cy = _seed(env)
    ses = env["ses"]

    # cross-tenant denial, both directions — 404, never a body leak
    with pytest.raises(HTTPException) as exc_a:
        ses.reply_conversation(202, workspace=str(tp))
    assert exc_a.value.status_code == 404
    with pytest.raises(HTTPException) as exc_b:
        ses.reply_conversation(101, workspace=str(cy))
    assert exc_b.value.status_code == 404

    # positive control: owning workspace sees its own thread with full content
    conv_own = ses.reply_conversation(202, workspace=str(cy))
    assert any(m.get("body") == "cy body" for m in conv_own["messages"] if m["direction"] == "in")
    conv_own_tp = ses.reply_conversation(101, workspace=str(tp))
    assert conv_own_tp["reply"]["body"] == "tp body"


def test_conversation_content_never_contains_foreign_tenant_rows(tmp_path):
    """OC-5 adversarial finding: with a shared dot_number, owning-workspace access must
    still never include the OTHER tenant's messages in the thread body."""
    env = _build_env(tmp_path)
    tp, cy = _seed(env)
    ses = env["ses"]

    conv_tp = ses.reply_conversation(101, workspace=str(tp))
    bodies_tp = " ".join(str(m.get("body") or "") for m in conv_tp["messages"])
    assert "tp body" in bodies_tp  # own content present
    assert "cy body" not in bodies_tp, f"workspace-B inbound leaked into workspace-A thread: {bodies_tp[:300]}"
    assert "out cy body" not in bodies_tp, f"workspace-B outbound leaked into workspace-A thread: {bodies_tp[:300]}"

    conv_cy = ses.reply_conversation(202, workspace=str(cy))
    bodies_cy = " ".join(str(m.get("body") or "") for m in conv_cy["messages"])
    assert "cy body" in bodies_cy
    assert "tp body" not in bodies_cy, f"workspace-A inbound leaked into workspace-B thread: {bodies_cy[:300]}"
    assert "out tp body" not in bodies_cy, f"workspace-A outbound leaked into workspace-B thread: {bodies_cy[:300]}"


def test_garbage_workspace_param_fails_closed(tmp_path):
    """OC-5 medium finding: unparseable workspace input must deny, never fall through to aggregate."""
    from fastapi import HTTPException

    env = _build_env(tmp_path)
    _seed(env)
    ses = env["ses"]

    for garbage in ("foo", "1.5x", "0x10", " OR 1=1--"):
        with pytest.raises(HTTPException) as exc:
            ses.reply_conversation(101, workspace=garbage)
        assert exc.value.status_code == 404, f"garbage workspace {garbage!r} must fail closed"
