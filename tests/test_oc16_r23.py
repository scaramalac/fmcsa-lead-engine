"""Round-23 proofs (OC-16): real behavior pins for recent merged code.

Covers gaps not pinned by existing tests:
- first_touch_share edge/clamp behavior (0.0, 1.0, negative, >1, malformed, empty)
- enrollment-liveness invariant at send time (paused/cancelled, deleted, unverifiable table)
- cyber2027 content endpoint access denial (unauthenticated / cross-workspace non-member)
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401 - disposable DB harness


def _conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _pin_settings(db):
    for k, v in [
        ("first_touch_share", "0.5"),
        ("postal_address", "123 Main St"),
        ("sender_email", "t@example.test"),
        ("sender_name", "T"),
    ]:
        db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, "2026-01-01"))
    db.commit()


def _seed_queue_row(db, *, row_id=1, dot="D1", recipient="d1@example.test", enrollment_id=None, status="pending"):
    cols = {r[1] for r in db.execute("PRAGMA table_info(send_queue)").fetchall()}
    base = {
        "id": row_id, "dot_number": dot, "template_id": None, "sequence_id": None, "step_order": 1,
        "recipient": recipient, "subject": "sub", "body": "Body", "status": status,
        "scheduled_at": "2020-01-01T00:00:00Z", "attempts": 0, "error": "",
        "created_at": "2026-01-01", "updated_at": "2026-01-01",
        "logical_id": f"ls_r23_{row_id}", "sender_account_id": None, "campaign_id": None, "enrollment_id": enrollment_id,
    }
    use = {k: v for k, v in base.items() if k in cols}
    names = ",".join(use.keys())
    marks = ",".join("?" for _ in use)
    db.execute(f"INSERT INTO send_queue({names}) VALUES({marks})", tuple(use.values()))
    db.commit()


def _stub_send_path(monkeypatch, ses):
    calls = []
    monkeypatch.setattr(ses, "send_email", lambda *a, **kw: calls.append(kw) or "mid")
    monkeypatch.setattr(ses, "ses_client", lambda settings: object())
    monkeypatch.setattr(ses, "validate_domain_for_sending", lambda conn, domain: (True, ""))
    monkeypatch.setattr(ses, "recipient_valid", lambda email: True)
    monkeypatch.setattr(ses, "hour_pace_allowance", lambda *a, **k: 9999)
    monkeypatch.setattr(ses, "sends_this_hour", lambda *a, **k: 0)
    monkeypatch.setattr(ses, "hourly_send_budget", lambda *a, **k: 9999)
    monkeypatch.setattr(ses, "sent_today", lambda *a, **k: 0)
    monkeypatch.setattr(ses, "account_sent_today", lambda *a, **k: 0)
    monkeypatch.setattr(ses, "account_throttled", lambda *a, **k: False)
    monkeypatch.setattr(ses, "effective_daily_cap", lambda account: 9999)
    monkeypatch.setattr(ses, "dispatch_decision", lambda *a, **k: {"allow": True})
    monkeypatch.setattr(ses, "is_blocked", lambda *a, **k: False)
    monkeypatch.setattr(ses, "is_filing_agent", lambda *a, **k: False)
    monkeypatch.setattr(ses, "shared_carrier_count", lambda *a, **k: 0)
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda conn: True)
    monkeypatch.setattr(ses, "next_claimable_id", lambda conn, ts_now: conn.execute("SELECT id FROM send_queue WHERE status='pending' ORDER BY id LIMIT 1").fetchone()[0])
    monkeypatch.setattr(ses, "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})
    return calls


def test_first_touch_share_edge_values_clamped(env):
    """Pin actual clamp/default behavior (not the flow already covered)."""
    ses = env["ses"]
    db = _conn(env)
    _pin_settings(db)

    cases = [
        ("0.0", 0.0),
        ("0", 0.0),
        ("1.0", 1.0),
        ("1", 1.0),
        ("-0.25", 0.0),   # negative clamps to 0.0
        ("2", 1.0),        # over-1 clamps to 1.0
        ("1.5", 1.0),
        ("not-a-number", 0.5),  # malformed -> default 0.5
        ("", 0.5),         # empty string treated as falsy -> default 0.5
        ("   ", 0.5),      # whitespace float() fails -> default 0.5
    ]
    for raw, expected in cases:
        db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share',?,?)", (raw, "2026-01-01"))
        db.commit()
        got = ses.first_touch_share(db)
        assert got == expected, (raw, got)
        assert 0.0 <= got <= 1.0
    db.close()


def test_enrollment_liveness_paused_cancelled_deleted_and_unverifiable(env, monkeypatch):
    """Queue row tied to enrollment must never dispatch when enrollment is not active/missing/unverifiable."""
    ses = env["ses"]
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")

    # paused enrollment -> cancelled at send time
    db = _conn(env)
    _pin_settings(db)
    db.execute("CREATE TABLE IF NOT EXISTS enrollments(id INTEGER PRIMARY KEY, status TEXT)")
    db.execute("INSERT INTO enrollments(id,status) VALUES(10,'paused')")
    _seed_queue_row(db, row_id=1, enrollment_id=10)
    calls = _stub_send_path(monkeypatch, ses)
    out = ses.process_send_queue(1)
    row = db.execute("SELECT status,error FROM send_queue WHERE id=1").fetchone()
    assert out["processed"] == 1
    assert out["items"][0]["status"] == "cancelled"
    assert "enrollment" in (out["items"][0].get("note") or "")
    assert row["status"] == "cancelled"
    assert row["error"] == "enrollment missing or inactive at send time"
    assert calls == []
    db.close()

    # cancelled enrollment
    db = _conn(env)
    _pin_settings(db)
    db.execute("CREATE TABLE IF NOT EXISTS enrollments(id INTEGER PRIMARY KEY, status TEXT)")
    db.execute("INSERT INTO enrollments(id,status) VALUES(11,'cancelled')")
    _seed_queue_row(db, row_id=2, enrollment_id=11)
    calls = _stub_send_path(monkeypatch, ses)
    out = ses.process_send_queue(1)
    row = db.execute("SELECT status,error FROM send_queue WHERE id=2").fetchone()
    assert out["items"][0]["status"] == "cancelled"
    assert row["error"] == "enrollment missing or inactive at send time"
    assert calls == []
    db.close()

    # deleted enrollment entirely (row references missing id)
    db = _conn(env)
    _pin_settings(db)
    db.execute("CREATE TABLE IF NOT EXISTS enrollments(id INTEGER PRIMARY KEY, status TEXT)")
    # no enrollment row inserted
    _seed_queue_row(db, row_id=3, enrollment_id=999)
    calls = _stub_send_path(monkeypatch, ses)
    out = ses.process_send_queue(1)
    row = db.execute("SELECT status,error FROM send_queue WHERE id=3").fetchone()
    assert out["items"][0]["status"] == "cancelled"
    assert row["error"] == "enrollment missing or inactive at send time"
    assert calls == []
    db.close()

    # unverifiable: enrollments table missing while queue row references enrollment_id
    db = _conn(env)
    _pin_settings(db)
    db.execute("DROP TABLE IF EXISTS enrollments")
    db.commit()
    assert db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='enrollments'").fetchone() is None
    _seed_queue_row(db, row_id=4, enrollment_id=77)
    calls = _stub_send_path(monkeypatch, ses)
    out = ses.process_send_queue(1)
    row = db.execute("SELECT status,error FROM send_queue WHERE id=4").fetchone()
    assert out["items"][0]["status"] == "cancelled"
    assert row["error"] == "enrollment unverifiable at send time"
    assert "unverifiable" in (out["items"][0].get("note") or "")
    assert calls == []
    db.close()


def test_cyber2027_content_endpoint_denies_unauthenticated_and_cross_workspace(monkeypatch, tmp_path):
    """Content endpoint is read-only but tenant-scoped to cybersecurity workspace."""
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    import app.google_auth as ga
    import app.workspaces as ws

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app
    with TestClient(app):
        pass

    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    # cross-workspace user: member of ws1 only, no membership in cybersecurity ws2
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(1, 'Truck Provider', 'truck-provider', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(1, 'other@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()

    client = TestClient(app)

    # unauthenticated -> 401
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 401, r.text[:200]
    assert r.json()["detail"] == "authentication required"

    # authenticated but no cybersecurity-workspace membership -> 403
    monkeypatch.setattr(ga, "current_email", lambda req: "other@truckprovider.com")
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 403, r.text[:200]
    assert "cybersecurity workspace" in r.json()["detail"]

    # authorized cyber workspace member can still read (control)
    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 200, r.text[:200]
    assert r.json()["records"] == []
