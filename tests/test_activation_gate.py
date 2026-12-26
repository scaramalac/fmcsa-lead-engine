"""Regression tests: workspace activation gate (QWEN-049).

Covers workspace activation requirements (app.workspace_api.workspace_activate_api):
- postal identity required before activation
- at least one assigned sender required before activation
- gate failures produce honest operator-facing reasons (gaps), never silent no-ops
- empty-email/whitespace sender defense: unassigned/blank sender does not satisfy sender requirement
- already-active workspace unaffected by gate re-evaluation (remains active/configured)

Synthetic fixtures only; disposable DB; no network.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


@pytest.fixture()
def setup(env, monkeypatch):
    import app.outreach as outreach
    import app.ses as ses
    import app.workspace_api as wapi
    import app.google_auth as ga
    from app import workspaces as ws

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", env["odb"])
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", env["fdb"])
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", env["odb"], raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", env["fdb"], raising=False)
    monkeypatch.setattr(wapi, "OUTREACH_DB_PATH", str(env["odb"]))
    monkeypatch.setattr(wapi, "FMCSA_DB_PATH", str(env["fdb"]))
    monkeypatch.setattr(ga, "current_email", lambda req: "owner@example.test")

    db = _conn(env)
    ws.ensure_workspace_schema(db)
    ids = ws.bootstrap_base_workspaces(db, operator_email="owner@example.test")
    wsid = ids["truck-provider"]
    # start from an unconfigured workspace with NO postal and NO senders
    db.execute("UPDATE workspaces SET configured=0, status='disabled', postal_address='' WHERE id=?", (wsid,))
    db.execute("DELETE FROM sender_accounts WHERE workspace_id=?", (wsid,))
    # clear global postal fallback so postal gate is deterministic
    db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('postal_address','',datetime('now'))")
    db.commit()

    from app.main import app
    client = TestClient(app)
    yield {"db": db, "client": client, "wsid": wsid}
    db.close()


def _activate(client, wsid):
    return client.post(f"/api/workspaces/{wsid}/activate")


def test_postal_identity_required_before_activation(setup):
    db = setup["db"]
    wsid = setup["wsid"]
    # satisfy sender requirement only
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,created_at) VALUES('a@sender.test','A',?,0,'',0,'2026-01-01')", (wsid,))
    db.commit()

    r = _activate(setup["client"], wsid)
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["ok"] is False
    assert body["activated"] is False
    gaps = body.get("gaps") or []
    keys = {g.get("key") for g in gaps}
    assert "postal" in keys, f"expected postal gap, got {gaps}"
    assert any("postal" in (g.get("detail") or "").lower() for g in gaps)
    # never a silent no-op: workspace remains disabled/unconfigured
    wsrow = db.execute("SELECT status, configured FROM workspaces WHERE id=?", (wsid,)).fetchone()
    assert wsrow["status"] == "disabled"
    assert int(wsrow["configured"] or 0) == 0


def test_sender_required_before_activation(setup):
    db = setup["db"]
    wsid = setup["wsid"]
    # satisfy postal requirement only
    db.execute("UPDATE workspaces SET postal_address='123 Main St, Austin, TX 78701' WHERE id=?", (wsid,))
    db.commit()

    r = _activate(setup["client"], wsid)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False and body["activated"] is False
    gaps = body.get("gaps") or []
    keys = {g.get("key") for g in gaps}
    assert "senders" in keys, f"expected senders gap, got {gaps}"
    assert any("sending mailbox" in (g.get("detail") or "").lower() or "sender" in (g.get("detail") or "").lower() for g in gaps)
    wsrow = db.execute("SELECT status, configured FROM workspaces WHERE id=?", (wsid,)).fetchone()
    assert wsrow["status"] == "disabled"
    assert int(wsrow["configured"] or 0) == 0


def test_gate_failures_are_honest_and_not_silent_noops(setup):
    db = setup["db"]
    wsid = setup["wsid"]
    # neither postal nor sender present
    r = _activate(setup["client"], wsid)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["activated"] is False
    gaps = body.get("gaps") or []
    keys = {g.get("key") for g in gaps}
    assert keys == {"senders", "postal"}
    # explicit reasons present (operator-facing)
    for g in gaps:
        assert g.get("key")
        assert isinstance(g.get("detail"), str) and g["detail"].strip()
    # no state mutation
    wsrow = db.execute("SELECT status, configured, postal_address FROM workspaces WHERE id=?", (wsid,)).fetchone()
    assert wsrow["status"] == "disabled"
    assert int(wsrow["configured"] or 0) == 0
    assert (wsrow["postal_address"] or "") == ""


@pytest.mark.xfail(strict=True, reason="CONFIRMED defect: workspace_activate_api counts sender rows without validating sender_email is non-empty/usable — empty/whitespace sender rows satisfy the gate; fix required in app/workspace_api.py (tenant-isolation/activation surface)")
def test_empty_email_sender_defense_blocks_activation(setup):
    """A sender row with empty/whitespace email must NOT satisfy the sender requirement."""
    db = setup["db"]
    wsid = setup["wsid"]
    db.execute("UPDATE workspaces SET postal_address='123 Main St, Austin, TX 78701' WHERE id=?", (wsid,))
    # insert sender-like rows with empty/whitespace email (defense case)
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,created_at) VALUES('','Empty',?,0,'',0,'2026-01-01')", (wsid,))
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,created_at) VALUES('   ','Blank',?,0,'',0,'2026-01-01')", (wsid,))
    db.commit()

    r = _activate(setup["client"], wsid)
    assert r.status_code == 200
    body = r.json()
    # honest expected behavior: no valid sender identity => must not activate
    assert body["ok"] is False, f"empty-email sender rows must not satisfy sender gate: {body}"
    assert body["activated"] is False, f"empty-email sender rows must not satisfy sender gate: {body}"
    keys = {g.get("key") for g in (body.get("gaps") or [])}
    assert "senders" in keys, f"expected senders gap, got {body.get('gaps')}"
    wsrow = db.execute("SELECT status, configured FROM workspaces WHERE id=?", (wsid,)).fetchone()
    assert wsrow["status"] == "disabled"
    assert int(wsrow["configured"] or 0) == 0


def test_successful_activation_and_already_active_unaffected(setup):
    db = setup["db"]
    wsid = setup["wsid"]
    db.execute("UPDATE workspaces SET postal_address='123 Main St, Austin, TX 78701' WHERE id=?", (wsid,))
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,created_at) VALUES('real@sender.test','Real',?,0,'',0,'2026-01-01')", (wsid,))
    db.commit()

    r = _activate(setup["client"], wsid)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["activated"] is True
    assert body["status"] == "active"

    wsrow = db.execute("SELECT status, configured, postal_address FROM workspaces WHERE id=?", (wsid,)).fetchone()
    assert wsrow["status"] == "active"
    assert int(wsrow["configured"] or 0) == 1
    assert wsrow["postal_address"] == "123 Main St, Austin, TX 78701"

    # re-evaluate: remove sender and postal would fail gate for a disabled ws, but an already-active
    # workspace should remain active/configured (gate is an activation action, not a demotion sweep).
    db.execute("DELETE FROM sender_accounts WHERE workspace_id=?", (wsid,))
    db.execute("UPDATE workspaces SET postal_address='' WHERE id=?", (wsid,))
    db.commit()

    r2 = _activate(setup["client"], wsid)
    assert r2.status_code == 200
    body2 = r2.json()
    # activation endpoint may report already-active or re-activate; either way state must not be demoted
    wsrow2 = db.execute("SELECT status, configured FROM workspaces WHERE id=?", (wsid,)).fetchone()
    assert wsrow2["status"] == "active", f"already-active workspace must not be demoted by gate re-evaluation: {body2}"
    assert int(wsrow2["configured"] or 0) == 1, f"already-active workspace must remain configured: {body2}"
