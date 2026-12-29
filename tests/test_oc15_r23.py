"""Round 23 proof lane (test-only, synthetic fixtures).

Covers unpinned edges in recently merged production code:
- first_touch_share clamp/parse behavior (0,1,negative,>1,malformed,empty)
- recipient_window exact boundaries + weekdays-only deferral (pinned clock)
- enrollment-liveness invariant at send time (deleted / paused / cancelled enrollment)
- cyber2027 content endpoint denies authenticated non-cyber-workspace member
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import app.clock as clock
from app.ses import first_touch_share, recipient_window
from test_lifecycle_e2e import env  # noqa: F401

CT = ZoneInfo("America/Chicago")
UTC = timezone.utc


def _set_setting(db, key, value):
    db.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (key, str(value), "2026-01-01T00:00:00Z"))
    db.commit()


# ---- 1) first_touch_share edge/clamp behavior (app/ses.py first_touch_share) ----


def test_first_touch_share_edge_values_and_malformed(env):
    s = env["ses"]
    db = s.connect()
    try:
        for raw, expected in [
            ("0", 0.0),
            ("0.0", 0.0),
            ("1", 1.0),
            ("1.0", 1.0),
            ("-1", 0.0),
            ("-0.25", 0.0),
            ("1.5", 1.0),
            ("99", 1.0),
        ]:
            _set_setting(db, "first_touch_share", raw)
            assert first_touch_share(db) == expected

        # malformed / empty fall back to default 0.5 (exception/empty path)
        for raw in ["abc", "", "   "]:
            _set_setting(db, "first_touch_share", raw)
            assert first_touch_share(db) == 0.5

        # missing key uses default 0.5
        db.execute("DELETE FROM settings WHERE key='first_touch_share'")
        db.commit()
        assert first_touch_share(db) == 0.5
    finally:
        db.close()


# ---- 2) recipient_window exact edges (pinned clock) ----


def _window_settings(**overrides):
    s = {"send_window_start": "07:00", "send_window_end": "19:00", "send_weekdays_only": "0"}
    s.update(overrides)
    return s


def test_recipient_window_exact_boundaries_and_weekdays_only(monkeypatch):
    settings = _window_settings()
    try:
        # exactly at open (07:00:00 CT == 12:00:00 UTC summer) -> open
        clock.clock_override = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
        ok, nxt = recipient_window(settings, "IL")
        assert ok is True and nxt is None

        # one second before open -> deferred to 07:00 CT same day
        clock.clock_override = datetime(2026, 6, 1, 11, 59, 59, tzinfo=UTC)
        ok, nxt = recipient_window(settings, "IL")
        assert ok is False
        assert nxt == datetime(2026, 6, 1, 7, 0, tzinfo=CT)

        # exactly at close boundary (19:00:00 CT == 00:00:00 UTC next day) -> treated open by current <= logic
        clock.clock_override = datetime(2026, 6, 2, 0, 0, 0, tzinfo=UTC)
        ok, nxt = recipient_window(settings, "IL")
        assert ok is True and nxt is None

        # one second after close -> deferred to next day open
        clock.clock_override = datetime(2026, 6, 2, 0, 0, 1, tzinfo=UTC)
        ok, nxt = recipient_window(settings, "IL")
        assert ok is False
        assert nxt == datetime(2026, 6, 2, 7, 0, tzinfo=CT)

        # weekdays_only: Saturday defers to Monday open
        wd = _window_settings(send_weekdays_only="1")
        clock.clock_override = datetime(2026, 6, 6, 17, 0, 0, tzinfo=UTC)  # Sat 12:00 CDT
        ok, nxt = recipient_window(wd, "TX")
        assert ok is False
        assert nxt == datetime(2026, 6, 8, 7, 0, tzinfo=CT)
        assert nxt.weekday() == 0
    finally:
        clock.clock_override = None


# ---- 3) enrollment-liveness invariant at send time (process_send_queue) ----


def _patch_dispatch(ses_mod, monkeypatch, calls):
    class Provider:
        def send_email(self, **kw):
            calls.append(kw["Destination"]["ToAddresses"][0])
            return {"MessageId": f"fake-{len(calls)}"}

    monkeypatch.setattr(ses_mod, "mail_client", lambda *a, **k: Provider())
    monkeypatch.setattr(ses_mod, "ses_client", lambda *a, **k: Provider())
    monkeypatch.setattr(ses_mod, "validate_domain_for_sending", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(ses_mod, "recipient_valid", lambda *a, **k: True)
    monkeypatch.setattr(ses_mod, "verify_mailbox", lambda *a, **k: "valid")
    monkeypatch.setattr(ses_mod, "domain_dead_no_mx", lambda *a, **k: False)
    monkeypatch.setattr(ses_mod, "is_blocked", lambda *a, **k: False)
    monkeypatch.setattr(ses_mod, "is_filing_agent", lambda *a, **k: False)
    if hasattr(ses_mod, "suppression_reason"):
        monkeypatch.setattr(ses_mod, "suppression_reason", lambda *a, **k: None)
    monkeypatch.setattr(ses_mod, "shared_carrier_count", lambda *a, **k: 0)
    monkeypatch.setattr(ses_mod, "sent_today", lambda *a, **k: 0)
    monkeypatch.setattr(ses_mod, "sends_this_hour", lambda *a, **k: 0)
    monkeypatch.setattr(ses_mod, "hour_pace_allowance", lambda *a, **k: 999)
    monkeypatch.setattr(ses_mod, "hourly_send_budget", lambda *a, **k: 999)
    monkeypatch.setattr(ses_mod, "daily_send_budget", lambda *a, **k: 999)
    monkeypatch.setattr(ses_mod, "parse_daily_limit", lambda *a, **k: 999)
    monkeypatch.setattr(ses_mod, "recipient_window", lambda *a, **k: (True, None))
    monkeypatch.setattr(ses_mod, "send_notification", lambda *a, **k: True)


def _seed_enrollment_queue(env, monkeypatch, *, enrollment_status=None, delete_enrollment=False):
    s = env["ses"]
    db = s.connect()
    from app.workspaces import ensure_workspace_schema
    ensure_workspace_schema(db)
    # minimal enrollment row
    db.execute(
        """INSERT OR IGNORE INTO enrollments(id,campaign_id,workspace_id,dot_number,contact_email,cycle,status,step,sequence_id,next_follow_up,owner,enrolled_at,closed_at,close_reason,source,updated_at)
           VALUES(9001,1,1,'D1','d1@example.com',1,'active',0,1,NULL,'','2026-01-01T00:00:00Z',NULL,'','test','2026-01-01T00:00:00Z')"""
    )
    db.execute("UPDATE enrollments SET status=? WHERE id=9001", (enrollment_status or "active",))
    if delete_enrollment:
        db.execute("DELETE FROM enrollments WHERE id=9001")
    db.execute("DELETE FROM send_queue")
    cols = {r[1] for r in db.execute("PRAGMA table_info(send_queue)").fetchall()}
    base = {
        "dot_number": "D1", "template_id": 1, "sequence_id": 1, "step_order": 1,
        "recipient": "d1@example.com", "subject": "s", "body": "b", "status": "pending",
        "scheduled_at": "2001-01-01T00:00:00Z", "attempts": 0, "error": "",
        "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
        "logical_id": "lid-enr-9001", "enrollment_id": 9001,
    }
    keys = [k for k in base if k in cols]
    db.execute(f"INSERT INTO send_queue({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [base[k] for k in keys])
    db.execute("UPDATE sender_accounts SET provider='ses', sender_email=COALESCE(NULLIF(sender_email,''),'t@x.com')")
    db.commit()
    calls = []
    _patch_dispatch(s, monkeypatch, calls)
    s.save_settings({
        "sender_email": "t@x.com", "sender_name": "T", "provider": "ses",
        "postal_address": "123 Test St", "public_base_url": "https://example.org",
        "send_window_start": "00:00", "send_window_end": "23:59", "send_weekdays_only": "0",
        "daily_limit": "500",
    })
    # pin clock to a fixed open moment
    import app.clock as clock_mod
    monkeypatch.setattr(clock_mod, "now_utc", lambda: datetime(2026, 6, 2, 15, 0, 0, tzinfo=UTC))
    monkeypatch.setattr(s, "now_iso", lambda: "2026-06-02T15:00:00Z")
    return s, db, calls


def _q(db):
    return db.execute(
        "SELECT status, error FROM send_queue WHERE recipient='d1@example.com' AND enrollment_id=9001 ORDER BY id DESC LIMIT 1"
    ).fetchone()


def test_process_send_queue_cancels_when_enrollment_deleted(env, monkeypatch):
    s, db, calls = _seed_enrollment_queue(env, monkeypatch, delete_enrollment=True)
    try:
        out = s.process_send_queue(1)
        row = _q(db)
        assert calls == []
        assert row["status"] == "cancelled"
        assert "enrollment missing or inactive at send time" in (row["error"] or "")
        assert out["items"][0]["status"] == "cancelled"
    finally:
        db.close()


def test_process_send_queue_cancels_when_enrollment_paused_mid_queue(env, monkeypatch):
    s, db, calls = _seed_enrollment_queue(env, monkeypatch, enrollment_status="paused")
    try:
        out = s.process_send_queue(1)
        row = _q(db)
        assert calls == []
        assert row["status"] == "cancelled"
        assert "enrollment missing or inactive at send time" in (row["error"] or "")
        assert out["items"][0]["status"] == "cancelled"
    finally:
        db.close()


def test_process_send_queue_cancels_when_enrollment_cancelled_mid_queue(env, monkeypatch):
    s, db, calls = _seed_enrollment_queue(env, monkeypatch, enrollment_status="cancelled")
    try:
        s.process_send_queue(1)
        row = _q(db)
        assert calls == []
        assert row["status"] == "cancelled"
        assert "enrollment missing or inactive at send time" in (row["error"] or "")
    finally:
        db.close()


# ---- 4) cyber2027 content endpoint: authenticated non-cyber member denied ----


@pytest.fixture()
def c27_env(tmp_path, monkeypatch):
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
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')")
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')")
    # outsider is a truck-provider member but NOT a cybersecurity workspace member
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(1, 'outsider@truck.example.com', 'owner', '2026-12-27T00:00:00')")
    seed.commit()
    seed.close()
    yield TestClient(app)


def test_cyber2027_content_denies_authenticated_non_cyber_member(c27_env, monkeypatch):
    import app.google_auth as ga
    client = c27_env
    monkeypatch.setattr(ga, "current_email", lambda req: "outsider@truck.example.com")
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 403
    body = r.json()
    assert body.get("detail") == "viewer role required in the cybersecurity workspace"
