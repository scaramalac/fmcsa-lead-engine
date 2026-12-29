"""Round-23 proof lane (oc11): real behavior pins on recent merged code.

Covers gaps not duplicated by existing tests:
- first_touch_share clamp/edge parsing + next_claimable_id behavior at 1.0
- /api/cyber2027/content denies an authenticated user with no cyber workspace membership
- process_send_queue enrollment-liveness invariant: missing/deleted enrollment row and
  status flipped mid-queue (paused) must cancel, never dispatch
- recipient_window/send_window_open exact-edge behavior with pinned clock (direct)
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from test_lifecycle_e2e import env  # noqa: F401
from test_fair_scheduling import _seed_link, _qrow, _now_z


def _utc(y, m, d, hh, mm, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=timezone.utc)


def _set_clock(monkeypatch, ses_mod, dt_utc):
    import app.clock as clock_mod
    monkeypatch.setattr(clock_mod, "now_utc", lambda: dt_utc)
    monkeypatch.setattr(ses_mod, "now_iso", lambda: dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"))


def _base_settings():
    return {
        "send_window_start": "07:00",
        "send_window_end": "19:00",
        "send_weekdays_only": "0",
        "sched_we_first_touch": "1",
        "sched_we_followup": "0",
        "sched_wd_first_touch": "1",
        "sched_wd_followup": "1",
    }


# -------- 1) first_touch_share edge/clamp behavior --------

def test_first_touch_share_edge_values_and_clamp(env, monkeypatch):
    s = env["ses"]
    db = s.connect()
    try:
        # exact edges
        db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share','0.0','2001-01-01T00:00:00Z')")
        db.commit()
        assert s.first_touch_share(db) == 0.0
        db.execute("UPDATE settings SET value='1.0' WHERE key='first_touch_share'")
        db.commit()
        assert s.first_touch_share(db) == 1.0
        # over-1 clamps to 1.0
        db.execute("UPDATE settings SET value='1.7' WHERE key='first_touch_share'")
        db.commit()
        assert s.first_touch_share(db) == 1.0
        # negative clamps to 0.0
        db.execute("UPDATE settings SET value='-3' WHERE key='first_touch_share'")
        db.commit()
        assert s.first_touch_share(db) == 0.0
        # malformed/non-numeric falls back to default 0.5 (per implementation)
        db.execute("UPDATE settings SET value='banana' WHERE key='first_touch_share'")
        db.commit()
        assert s.first_touch_share(db) == 0.5
        # empty string treated as default 0.5
        db.execute("UPDATE settings SET value='' WHERE key='first_touch_share'")
        db.commit()
        assert s.first_touch_share(db) == 0.5
    finally:
        db.close()


def test_first_touch_share_one_means_always_prefer_first_touch_when_due(env):
    """share=1.0: even a 99% first-touch day (ratio 0.99 < 1.0) still prefers a due first-touch."""
    s = env["ses"]
    db = s.connect()
    try:
        from app.workspaces import ensure_workspace_schema
        ensure_workspace_schema(db)
        _seed_link(db, 101, 10)
        db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share','1','2001-01-01T00:00:00Z')")
        # 99 first-touch sends, 1 follow-up send => ratio 0.99, below 1.0
        for i in range(99):
            _qrow(db, f"ft{i}", 101, status="sent", step_order=1, updated=_now_z())
        _qrow(db, "fu-sent", 101, status="sent", step_order=3, updated=_now_z())
        ft_row = _qrow(db, "ft-due", 101, step_order=1)
        fu_row = _qrow(db, "fu-due", 101, step_order=4)
        db.commit()
        picked = s.next_claimable_id(db, _now_z())
        assert picked == ft_row
        # and the follow-up is still the one pending besides the chosen ft (sanity)
        assert picked != fu_row
    finally:
        db.close()


# -------- 2) cyber2027 content endpoint cross-workspace denial --------

def test_cyber2027_content_denies_authenticated_non_member(env, monkeypatch):
    """Authenticated but not a member of the cybersecurity workspace => 403 (fail-closed)."""
    import app.google_auth as ga
    # bootstrap cyber workspace/membership for the normal owner so schema exists
    db = sqlite3.connect(str(env["odb"]))
    db.row_factory = sqlite3.Row
    from app import workspaces as ws
    ws.ensure_workspace_schema(db)
    ws.bootstrap_base_workspaces(db, operator_email="owner@x.test")
    db.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    db.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'owner@x.test', 'owner', '2026-12-27T00:00:00')")
    db.commit()
    db.close()

    # authenticated as a different user with NO cyber workspace membership
    monkeypatch.setattr(ga, "current_email", lambda req: "outsider@other.test")
    from app.main import app
    client = TestClient(app)
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 403
    body = r.json()
    assert "detail" in body
    # must not leak content records on denial
    assert "records" not in body


# -------- 3) enrollment-liveness invariant at send time --------

def _seed_send_fixture(s, db, *, dot="D1", recipient="d1@x.test"):
    # minimal lead + queue row shape the worker reads
    db.execute("CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
    db.execute("DELETE FROM send_queue")
    db.execute("DELETE FROM outreach_leads WHERE dot_number=?", (dot,))
    db.execute("INSERT OR REPLACE INTO outreach_leads(dot_number,status,sequence_id,created_at,updated_at) VALUES(?,'queued',1,'2026-01-01','2026-01-01')", (dot,))
    # ensure sender account exists and is usable
    sa = db.execute("SELECT id FROM sender_accounts LIMIT 1").fetchone()
    assert sa is not None
    sid = int(sa["id"])
    db.execute("UPDATE sender_accounts SET provider='ses', sender_email=COALESCE(NULLIF(sender_email,''),'t@x.com'), daily_limit=500, enabled=1 WHERE id=?", (sid,))
    # write settings directly on this connection to avoid cross-connection lock with save_settings()
    for k, v in {
        "sender_email": "t@x.com",
        "provider": "ses",
        "postal_address": "123 Test St",
        "public_base_url": "https://example.org",
        "send_weekdays_only": "0",
        "daily_limit": "500",
    }.items():
        db.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (k, v, "2026-01-01T00:00:00Z"),
        )
    cols = {r[1] for r in db.execute("PRAGMA table_info(send_queue)").fetchall()}
    base = {
        "dot_number": dot, "template_id": 1, "sequence_id": 1, "step_order": 1,
        "recipient": recipient, "subject": "s", "body": "b", "status": "pending",
        "scheduled_at": "2001-01-01T00:00:00Z", "attempts": 0, "error": "",
        "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
        "sender_account_id": sid, "logical_id": f"lid-{dot}-1",
    }
    keys = [k for k in base if k in cols]
    db.execute(f"INSERT INTO send_queue({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [base[k] for k in keys])
    db.commit()
    return db.execute("SELECT id FROM send_queue ORDER BY id DESC LIMIT 1").fetchone()["id"]


def test_process_send_queue_cancels_when_enrollment_deleted_entirely(env, monkeypatch):
    """A queued row referencing an enrollment_id that no longer exists must never dispatch."""
    s = env["ses"]
    db = s.connect()
    try:
        # make sure enrollments table exists in this harness
        from app import workspaces as ws
        ws.ensure_workspace_schema(db)
        db.commit()
        qid = _seed_send_fixture(s, db, dot="DEL1", recipient="del1@x.test")
        # reference a non-existent enrollment
        db.execute("UPDATE send_queue SET enrollment_id=999999 WHERE id=?", (qid,))
        db.commit()

        calls = []

        class Provider:
            def send_email(self, **kw):
                calls.append(kw)
                return {"MessageId": "should-not-send"}

        monkeypatch.setattr(s, "ses_client", lambda *a, **kw: Provider())
        monkeypatch.setattr(s, "mail_client", lambda *a, **kw: Provider())
        monkeypatch.setattr(s, "recipient_valid", lambda *a: True)
        monkeypatch.setattr(s, "validate_domain_for_sending", lambda *a: (True, "ok"))
        monkeypatch.setattr(s, "domain_dead_no_mx", lambda *a: False)
        monkeypatch.setattr(s, "verify_mailbox", lambda *a: "valid")
        monkeypatch.setattr(s, "recipient_window", lambda *a: (True, None))
        monkeypatch.setattr(s, "send_notification", lambda *a, **kw: True)

        out = s.process_send_queue(1)
        row = db.execute("SELECT status, error FROM send_queue WHERE id=?", (qid,)).fetchone()
        assert calls == [], "provider must not be called when enrollment is missing"
        assert row["status"] == "cancelled"
        assert row["error"] == "enrollment missing or inactive at send time"
        assert out["processed"] == 1
        assert out["items"][0]["status"] == "cancelled"
        assert "missing or inactive" in (out["items"][0].get("note") or "")
    finally:
        db.close()


def test_process_send_queue_cancels_when_enrollment_paused_mid_queue(env, monkeypatch):
    """Enrollment status flipped to paused after row queued => dispatch blocked at send time."""
    s = env["ses"]
    db = s.connect()
    try:
        from app import workspaces as ws
        ws.ensure_workspace_schema(db)
        # create a real campaign/enrollment, then pause it
        ids = ws.bootstrap_base_workspaces(db, operator_email="o@x.test")
        wsid = ids["truck-provider"]
        db.execute("UPDATE workspaces SET configured=1, status='active' WHERE id=?", (wsid,))
        cid = ws.create_campaign(db, wsid, "C", "recruiting", "o@x.test")
        db.execute("UPDATE campaign_workspace_link SET lifecycle='active', sending_enabled=1 WHERE campaign_id=?", (cid,))
        res = ws.enroll_contact(db, cid, "DOTP", "paused@x.test", "o@x.test", sequence_id=None)
        eid = int(res["enrollment_id"])
        db.execute("UPDATE enrollments SET status='paused', updated_at='2026-01-02T00:00:00Z' WHERE id=?", (eid,))
        db.commit()

        qid = _seed_send_fixture(s, db, dot="DOTP", recipient="paused@x.test")
        db.execute("UPDATE send_queue SET enrollment_id=?, campaign_id=? WHERE id=?", (eid, cid, qid))
        db.commit()

        calls = []

        class Provider:
            def send_email(self, **kw):
                calls.append(kw)
                return {"MessageId": "should-not-send"}

        monkeypatch.setattr(s, "ses_client", lambda *a, **kw: Provider())
        monkeypatch.setattr(s, "mail_client", lambda *a, **kw: Provider())
        monkeypatch.setattr(s, "recipient_valid", lambda *a: True)
        monkeypatch.setattr(s, "validate_domain_for_sending", lambda *a: (True, "ok"))
        monkeypatch.setattr(s, "domain_dead_no_mx", lambda *a: False)
        monkeypatch.setattr(s, "verify_mailbox", lambda *a: "valid")
        monkeypatch.setattr(s, "recipient_window", lambda *a: (True, None))
        monkeypatch.setattr(s, "send_notification", lambda *a, **kw: True)

        out = s.process_send_queue(1)
        row = db.execute("SELECT status, error, enrollment_id FROM send_queue WHERE id=?", (qid,)).fetchone()
        enr = db.execute("SELECT status FROM enrollments WHERE id=?", (eid,)).fetchone()
        assert enr["status"] == "paused"  # precondition held
        assert calls == [], "paused enrollment must not dispatch"
        assert row["status"] == "cancelled"
        assert row["error"] == "enrollment missing or inactive at send time"
        assert out["items"][0]["status"] == "cancelled"
    finally:
        db.close()


# -------- 4) recipient_window / send_window_open exact edges (pinned clock) --------

def test_send_window_open_exact_boundaries_and_weekend_policy(env, monkeypatch):
    s = env["ses"]
    settings = _base_settings()
    # 07:00:00 CT on a Monday (2026-06-01 is Mon) => open
    _set_clock(monkeypatch, s, _utc(2026, 6, 1, 12, 0, 0))  # 07:00 CDT
    assert s.send_window_open(settings) is True
    # 19:00:00 CT boundary => treated as open (<= end, minute granularity)
    _set_clock(monkeypatch, s, _utc(2026, 6, 2, 0, 0, 0))  # 19:00 CDT
    assert s.send_window_open(settings) is True
    # 06:59:59 CT => closed
    _set_clock(monkeypatch, s, _utc(2026, 6, 1, 11, 59, 59))  # 06:59:59 CDT
    assert s.send_window_open(settings) is False
    # send_window_open compares hour*60+minute only (seconds ignored): 19:00:01 is same
    # minute bucket as 19:00:00 and is therefore still treated as open by this function.
    _set_clock(monkeypatch, s, _utc(2026, 6, 2, 0, 0, 1))  # 19:00:01 CDT
    assert s.send_window_open(settings) is True
    # first minute strictly after end is closed
    _set_clock(monkeypatch, s, _utc(2026, 6, 2, 0, 1, 0))  # 19:01:00 CDT
    assert s.send_window_open(settings) is False
    # weekend with weekdays_only=1 is closed even during window
    weekend_blocked = dict(settings, send_weekdays_only="1")
    _set_clock(monkeypatch, s, _utc(2026, 6, 6, 17, 0, 0))  # Sat 12:00 CDT, inside 07-19
    assert s.send_window_open(weekend_blocked) is False


def test_recipient_window_defers_to_next_business_window_at_close_edge(env, monkeypatch):
    """At exactly 19:00:01 CT (just past close) recipient_window returns (False, next_open_utc)
    and the next open is the following day's 07:00 CT window start."""
    s = env["ses"]
    settings = _base_settings()
    _set_clock(monkeypatch, s, _utc(2026, 6, 2, 0, 0, 1))  # Tue 19:00:01 CDT (just outside)
    ok, defer_until = s.recipient_window(settings, "TX")  # TX => America/Chicago
    assert ok is False
    assert defer_until is not None
    # recipient_window returns a tz-aware datetime (recipient local tz) for the next open
    assert defer_until.tzinfo is not None
    assert defer_until.isoformat() == "2026-06-02T07:00:00-05:00"  # next-day 07:00 CDT
    assert defer_until.astimezone(timezone.utc) == _utc(2026, 6, 2, 12, 0, 0)

    # 06:59:59 CT defers to same-day 07:00:00 CT (not next day)
    _set_clock(monkeypatch, s, _utc(2026, 6, 1, 11, 59, 59))  # Mon 06:59:59 CDT
    ok2, defer2 = s.recipient_window(settings, "TX")
    assert ok2 is False
    assert defer2.isoformat() == "2026-06-01T07:00:00-05:00"
    assert defer2.astimezone(timezone.utc) == _utc(2026, 6, 1, 12, 0, 0)
