"""Analytics tenant scoping: per_step/totals/per_day must never aggregate another
workspace's sends. Regression proof for the OC-1-discovered leak. Synthetic fixtures."""
import sqlite3
import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401


def test_analytics_scoped_per_workspace(env):
    db = sqlite3.connect(str(env["odb"]), timeout=15)
    db.row_factory = sqlite3.Row
    import app.workspaces as ws
    now = ws.now_iso()
    sid1 = db.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()["id"]
    db.execute("UPDATE sender_accounts SET workspace_id=1, enabled=1 WHERE id=?", (sid1,))
    db.execute("INSERT INTO workspaces(name,slug,brand_label,configured,status,created_at,updated_at) VALUES('Other WS','other-ws','Other',1,'active',?,?)", (now, now))
    ws2 = db.execute("SELECT id FROM workspaces WHERE slug='other-ws'").fetchone()["id"]
    db.execute("INSERT INTO sender_accounts(sender_email,sender_name,workspace_id,warmup_enabled,ramp_start,enabled,created_at) VALUES('other@sender.example.com','Other',?,0,'',1,?)", (ws2, now))
    sid2 = db.execute("SELECT id FROM sender_accounts WHERE sender_email='other@sender.example.com'").fetchone()["id"]
    for i in range(3):
        db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id,step_order) VALUES(?,?,?,?,?,?,?,1)",
                   (f"A{i}", f"a{i}@x.test", "s", "b", "sent", "2026-12-01T10:00:00Z", sid1))
    for i in range(7):
        db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,sender_account_id,step_order) VALUES(?,?,?,?,?,?,?,1)",
                   (f"B{i}", f"b{i}@x.test", "s", "b", "sent", "2026-12-01T10:00:00Z", sid2))
    db.commit()

    from app.main import app
    client = TestClient(app)
    r1 = client.get("/api/ses/analytics?period=all&workspace=1").json()
    step1 = [s for s in r1.get("per_step", []) if s["step_order"] == 1]
    assert step1 and step1[0]["sent"] == 3, f"ws1 must see only its own 3, got {step1}"
    assert int(r1["totals"]["sent"]) == 3

    r2 = client.get(f"/api/ses/analytics?period=all&workspace={ws2}").json()
    step2 = [s for s in r2.get("per_step", []) if s["step_order"] == 1]
    assert step2 and step2[0]["sent"] == 7, f"ws2 must see its own 7, got {step2}"
    assert int(r2["totals"]["sent"]) == 7
    db.close()
