"""Round-23 proof lane (OC-9): real behavior pins on recent merged code.

Covers:
- sequence save path persists step ordering/delay (and replaces on update) via API
- first_touch_share clamp edges (0.0/1.0/negative/>1/malformed)
- enrollment-liveness at send time: deleted or status-flipped enrollment blocks dispatch
- send/recipient window exact edges with pinned clock_override
"""
import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import app.clock as clock
from test_lifecycle_e2e import env  # noqa: F401
from test_fair_scheduling import _seed_link, _qrow, _now_z
from test_review import grant_synthetic_permission


def _db(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def _policy_conn(**settings):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    for k, v in settings.items():
        conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?, ?, '')", (k, str(v)))
    return conn


def test_sequence_save_persists_order_and_delay_and_replaces_steps(env, monkeypatch):
    # /api/sequences is a global-admin content mutation; monkeypatch the guard and admin auth.
    import app.outreach as outreach
    import app.google_auth as ga
    from app.main import app

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", str(env["odb"]))
    monkeypatch.setattr(ga, "current_email", lambda req: "admin@example.test")
    monkeypatch.setattr(outreach, "_enforce_content_mutation", lambda conn, request, workspace_id: None)

    client = TestClient(app)
    payload = {
        "name": "r23-seq",
        "description": "proof",
        "active": 1,
        "steps": [
            {"channel": "email", "delay_days": 0, "template_id": None, "instructions": "first"},
            {"channel": "email", "delay_days": 5, "template_id": None, "instructions": "second"},
            {"channel": "sms", "delay_days": 2, "template_id": None, "instructions": "third"},
        ],
    }
    r = client.post("/api/sequences", json=payload)
    assert r.status_code == 200, r.text[:300]
    seq_id = r.json()["id"]

    db = _db(env)
    rows = db.execute(
        "SELECT step_order, delay_days, channel, instructions FROM sequence_steps WHERE sequence_id=? ORDER BY step_order",
        (seq_id,),
    ).fetchall()
    assert [(r["step_order"], r["delay_days"], r["channel"], r["instructions"]) for r in rows] == [
        (1, 0, "email", "first"),
        (2, 5, "email", "second"),
        (3, 2, "sms", "third"),
    ]

    # Update replaces steps (delete+insert) and preserves new ordering/delays.
    payload2 = {
        "id": seq_id,
        "name": "r23-seq-updated",
        "description": "updated",
        "active": 1,
        "steps": [
            {"channel": "email", "delay_days": 7, "template_id": None, "instructions": "only"},
            {"channel": "call", "delay_days": 1, "template_id": None, "instructions": "second-new"},
        ],
    }
    r2 = client.post("/api/sequences", json=payload2)
    assert r2.status_code == 200, r2.text[:300]
    assert r2.json()["id"] == seq_id
    rows2 = db.execute(
        "SELECT step_order, delay_days, channel, instructions FROM sequence_steps WHERE sequence_id=? ORDER BY step_order",
        (seq_id,),
    ).fetchall()
    seq_row = db.execute("SELECT name, description FROM sequences WHERE id=?", (seq_id,)).fetchone()
    db.close()
    assert [(r["step_order"], r["delay_days"], r["channel"], r["instructions"]) for r in rows2] == [
        (1, 7, "email", "only"),
        (2, 1, "call", "second-new"),
    ]
    assert seq_row["name"] == "r23-seq-updated"
    assert seq_row["description"] == "updated"


def test_first_touch_share_edge_values_clamped(env):
    s = env["ses"]
    from app.workspaces import ensure_workspace_schema

    # malformed/non-numeric falls back to default 0.5
    db = s.connect()
    ensure_workspace_schema(db)
    db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share','not-a-number','2001-01-01')")
    db.commit()
    assert s.first_touch_share(db) == 0.5
    db.close()

    # negative clamps to 0.0 (disables guarantee)
    db = s.connect()
    ensure_workspace_schema(db)
    db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share','-3','2001-01-01')")
    db.commit()
    assert s.first_touch_share(db) == 0.0
    db.close()

    # over-1 clamps to 1.0
    db = s.connect()
    ensure_workspace_schema(db)
    db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share','9.7','2001-01-01')")
    db.commit()
    assert s.first_touch_share(db) == 1.0
    db.close()

    # exact boundaries preserved
    db = s.connect()
    ensure_workspace_schema(db)
    db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share','0.0','2001-01-01')")
    db.commit()
    assert s.first_touch_share(db) == 0.0
    db.execute("UPDATE settings SET value='1.0' WHERE key='first_touch_share'")
    db.commit()
    assert s.first_touch_share(db) == 1.0
    db.close()


def test_process_send_queue_blocks_deleted_or_inactive_enrollment(env, monkeypatch):
    """Enrollment-liveness invariant: queued row must not dispatch when enrollment is deleted
    or flipped to non-active mid-queue. Pins actual cancelled/error behavior."""
    ses = env["ses"]
    monkeypatch.setattr(ses, "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})

    called = []
    monkeypatch.setattr(ses, "ses_client", lambda settings: type("C", (), {"send_email": lambda self, **kw: called.append(kw) or {"MessageId": "m"}})())

    # deleted enrollment row (table exists, row gone) -> cancelled, never handed to provider
    db = _db(env)
    db.execute("CREATE TABLE IF NOT EXISTS enrollments(id INTEGER PRIMARY KEY, campaign_id INTEGER, dot_number TEXT, contact_email TEXT, status TEXT, step INTEGER, sequence_id INTEGER, enrolled_at TEXT, updated_at TEXT)")
    db.execute("INSERT INTO sender_accounts(label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,provider) VALUES('t','from@example.com','From','u','p','',200,1,'2026-01-01','ses')")
    db.execute("INSERT INTO enrollments(id,campaign_id,dot_number,contact_email,status,step,sequence_id,enrolled_at,updated_at) VALUES(999999,1,'D1','d1@example.com','active',1,1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,step_order,enrollment_id) VALUES('D1','d1@example.com','s','b','pending','2000-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',1,999999)")
    db.execute("DELETE FROM enrollments WHERE id=999999")
    db.execute("UPDATE outreach_leads SET status='follow_up' WHERE dot_number='D1'")
    db.commit()
    db.close()
    grant_synthetic_permission(_db(env), "d1@example.com")

    out = ses.process_send_queue(1)
    assert out["processed"] == 1
    db = _db(env)
    row = db.execute("SELECT status, error FROM send_queue WHERE dot_number='D1'").fetchone()
    db.close()
    assert row["status"] == "cancelled"
    assert row["error"] == "enrollment missing or inactive at send time"
    assert called == []

    # flipped to paused mid-queue -> same invariant (non-active status)
    db = _db(env)
    db.execute("INSERT OR REPLACE INTO enrollments(id,campaign_id,dot_number,contact_email,status,step,sequence_id,enrolled_at,updated_at) VALUES(77,1,'D2','d2@example.com','paused',1,1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,step_order,enrollment_id) VALUES('D2','d2@example.com','s','b','pending','2000-01-01T00:00:00Z',0,'','2026-01-01','2026-01-01',1,77)")
    db.commit()
    db.close()
    grant_synthetic_permission(_db(env), "d2@example.com")
    out2 = ses.process_send_queue(1)
    assert out2["processed"] == 1
    db = _db(env)
    row2 = db.execute("SELECT status, error FROM send_queue WHERE dot_number='D2'").fetchone()
    enr = db.execute("SELECT status FROM enrollments WHERE id=77").fetchone()
    db.close()
    assert enr["status"] == "paused"
    assert row2["status"] == "cancelled"
    assert row2["error"] == "enrollment missing or inactive at send time"
    assert called == []


def test_send_and_recipient_window_exact_edges_with_pinned_clock():
    from app.ses import send_window_open, recipient_window

    settings = {"send_window_start": "08:00", "send_window_end": "18:00", "send_weekdays_only": "0"}
    try:
        # exact open boundary (Chicago local)
        clock.clock_override = datetime(2026, 12, 28, 14, 0, 0, tzinfo=timezone.utc)  # 08:00 CST
        assert send_window_open(settings) is True
        ok, nxt = recipient_window(settings, "IL")
        assert ok is True and nxt is None

        # one minute before open
        clock.clock_override = datetime(2026, 12, 28, 13, 59, 0, tzinfo=timezone.utc)  # 07:59 CST
        assert send_window_open(settings) is False
        ok, nxt = recipient_window(settings, "IL")
        assert ok is False
        assert nxt is not None
        assert nxt.hour == 8 and nxt.minute == 0

        # exact close boundary is still considered open by current <= end comparison
        clock.clock_override = datetime(2026, 12, 29, 0, 0, 0, tzinfo=timezone.utc)  # 18:00 CST
        assert send_window_open(settings) is True

        # one minute after close
        clock.clock_override = datetime(2026, 12, 29, 0, 1, 0, tzinfo=timezone.utc)  # 18:01 CST
        assert send_window_open(settings) is False
        ok, nxt = recipient_window(settings, "IL")
        assert ok is False
        assert nxt is not None
        # next open is next day 08:00 local
        assert nxt.hour == 8 and nxt.minute == 0
        assert nxt.day == 29
    finally:
        clock.clock_override = None
