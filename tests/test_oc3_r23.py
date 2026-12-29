"""Round-23 proof lane: uncovered edge behaviors (synthetic, deterministic).

Covers:
- first_touch_share clamp/edge behavior (0/1/negative/>1/malformed/empty) pinned to actual clamp+default.
- recipient_window: unknown-state falls back to send_window_open and returns no next_open (edge not covered),
  plus exact boundary/next-open behavior.
- enrollment-liveness invariant at dispatch time (process_send_queue): queued row must NOT dispatch when the
  referenced enrollment is deleted or flipped non-active mid-queue; row is cancelled with reason.
"""
import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import app.clock as clock
from app import ses


UTC = timezone.utc
CHICAGO = ZoneInfo("America/Chicago")


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ses._reg_clock(conn)
    conn.executescript(
        """
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE send_queue(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            template_id INTEGER,
            sequence_id INTEGER,
            step_order INTEGER,
            recipient TEXT,
            subject TEXT,
            body TEXT,
            status TEXT,
            scheduled_at TEXT,
            attempts INTEGER DEFAULT 0,
            error TEXT DEFAULT '',
            created_at TEXT,
            updated_at TEXT,
            logical_id TEXT,
            sender_account_id INTEGER,
            campaign_id INTEGER,
            enrollment_id INTEGER
        );
        CREATE TABLE enrollments(id INTEGER PRIMARY KEY, status TEXT);
        CREATE TABLE sent_messages(id INTEGER PRIMARY KEY, recipient TEXT, status TEXT, sequence_id INTEGER, step_order INTEGER, template_id INTEGER, dot_number TEXT, created_at TEXT);
        CREATE TABLE blocklist(email TEXT, reason TEXT);
        CREATE TABLE suppression_list(email TEXT, reason TEXT);
        """
    )
    return conn


def _set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (key, str(value), "2026-01-01T00:00:00Z"))


def test_first_touch_share_edge_values_clamp_and_malformed_default():
    conn = _conn()

    _set(conn, "first_touch_share", "0")
    assert ses.first_touch_share(conn) == 0.0

    _set(conn, "first_touch_share", "1")
    assert ses.first_touch_share(conn) == 1.0

    _set(conn, "first_touch_share", "1.5")  # over-1 clamps
    assert ses.first_touch_share(conn) == 1.0

    _set(conn, "first_touch_share", "-2")  # negative clamps
    assert ses.first_touch_share(conn) == 0.0

    _set(conn, "first_touch_share", "banana")  # malformed -> default 0.5
    assert ses.first_touch_share(conn) == 0.5

    _set(conn, "first_touch_share", "")  # empty -> default 0.5
    assert ses.first_touch_share(conn) == 0.5


def test_recipient_window_unknown_state_defaults_to_chicago_and_computes_next_open(monkeypatch):
    # Actual behavior: recipient_tz() defaults unknown/empty state to America/Chicago (not None),
    # so recipient_window computes next_open in Chicago rather than falling back to send_window_open.
    settings = {"send_window_start": "08:00", "send_window_end": "18:00", "send_weekdays_only": "1"}
    try:
        # before open on a weekday (Mon 07:59:59 CDT)
        clock.clock_override = datetime(2026, 3, 9, 12, 59, 59, tzinfo=UTC)
        ok, next_open = ses.recipient_window(settings, "ZZ")  # unknown state -> Chicago default
        assert ok is False
        assert next_open == datetime(2026, 3, 9, 8, 0, tzinfo=CHICAGO)

        ok2, next_open2 = ses.recipient_window(settings, "")  # empty -> Chicago default
        assert ok2 is False
        assert next_open2 == datetime(2026, 3, 9, 8, 0, tzinfo=CHICAGO)

        # fallback path only when recipient_tz() returns None (ZoneInfo unavailable) -> no next_open
        monkeypatch.setattr(ses, "recipient_tz", lambda state: None)
        ok3, next_open3 = ses.recipient_window(settings, "ZZ")
        assert ok3 is False
        assert next_open3 is None
    finally:
        clock.clock_override = None


def test_recipient_window_next_open_and_exact_boundaries(monkeypatch):
    settings = {"send_window_start": "08:00", "send_window_end": "18:00", "send_weekdays_only": "1"}
    try:
        # exactly at open boundary (08:00 CDT) -> open
        clock.clock_override = datetime(2026, 3, 9, 13, 0, 0, tzinfo=UTC)
        ok, next_open = ses.recipient_window(settings, "TX")
        assert ok is True
        assert next_open is None

        # exactly at close boundary (18:00 CDT) -> treated as open (<= end)
        clock.clock_override = datetime(2026, 3, 9, 23, 0, 0, tzinfo=UTC)
        ok, next_open = ses.recipient_window(settings, "TX")
        assert ok is True
        assert next_open is None

        # just after close -> closed, next open is next weekday 08:00 local
        clock.clock_override = datetime(2026, 3, 9, 23, 1, 0, tzinfo=UTC)
        ok, next_open = ses.recipient_window(settings, "TX")
        assert ok is False
        assert next_open == datetime(2026, 3, 10, 8, 0, tzinfo=CHICAGO)
    finally:
        clock.clock_override = None


def _seed_dispatch_db(db_path, monkeypatch):
    # Use the app's own schema init so process_send_queue sees all columns/tables it expects.
    import app.outreach as outreach
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db_path)
    outreach.init_outreach_db()
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db_path, raising=False)
    conn = ses.connect()
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('sending_paused','0','2026-01-01T00:00:00Z')")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('daily_send_limit','100','2026-01-01T00:00:00Z')")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('send_window_start','00:00','2026-01-01T00:00:00Z')")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('send_window_end','23:59','2026-01-01T00:00:00Z')")
    conn.commit()
    return conn


def test_process_send_queue_cancels_when_enrollment_deleted_mid_queue(tmp_path, monkeypatch):
    db_path = tmp_path / "outreach.db"
    conn = _seed_dispatch_db(db_path, monkeypatch)
    conn.execute("CREATE TABLE IF NOT EXISTS enrollments(id INTEGER PRIMARY KEY, status TEXT)")
    conn.execute(
        "INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,created_at,updated_at,enrollment_id) "
        "VALUES('D1',1,1,1,'a@example.com','s','b','pending','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z',999)"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db_path, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", tmp_path / "fmcsa.db", raising=False)
    # satisfy process_send_queue FMCSA-exists guard (no real FMCSA needed for this path)
    (tmp_path / "fmcsa.db").write_text("", encoding="utf-8")
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "is_blocked", lambda *a, **k: False)
    monkeypatch.setattr(ses, "recipient_is_suppressed", lambda *a, **k: False)
    monkeypatch.setattr(ses, "daily_send_budget", lambda *a, **k: 100)
    monkeypatch.setattr(ses, "hourly_send_budget", lambda *a, **k: 100)
    monkeypatch.setattr(ses, "hour_pace_allowance", lambda *a, **k: 100)
    monkeypatch.setattr(ses, "sends_this_hour", lambda *a, **k: 0)
    monkeypatch.setattr(ses, "ct_midnight_utc", lambda: "2026-01-01T06:00:00Z")
    monkeypatch.setattr(ses, "send_window_open", lambda *a, **k: True)
    monkeypatch.setattr(ses, "recipient_window", lambda *a, **k: (True, None))
    # bypass claim-selection complexity; this test pins the post-claim enrollment-liveness invariant
    monkeypatch.setattr(ses, "next_claimable_id", lambda conn, ts_now: 1)

    try:
        clock.clock_override = datetime(2026, 1, 2, 15, 0, 0, tzinfo=UTC)  # weekday, inside window
        res = ses.process_send_queue(max_items=1)
    finally:
        clock.clock_override = None

    # must not dispatch: row cancelled because enrollment missing
    assert res["processed"] == 1
    assert res["items"][0]["status"] == "cancelled"
    assert "enrollment" in (res["items"][0].get("note") or "").lower()

    conn2 = sqlite3.connect(db_path)
    conn2.row_factory = sqlite3.Row
    row = conn2.execute("SELECT status, error FROM send_queue WHERE id=1").fetchone()
    conn2.close()
    assert row["status"] == "cancelled"
    assert "enrollment" in (row["error"] or "").lower()


def test_process_send_queue_cancels_when_enrollment_flipped_inactive_mid_queue(tmp_path, monkeypatch):
    db_path = tmp_path / "outreach.db"
    conn = _seed_dispatch_db(db_path, monkeypatch)
    conn.execute("CREATE TABLE IF NOT EXISTS enrollments(id INTEGER PRIMARY KEY, status TEXT)")
    conn.execute("INSERT INTO enrollments(id,status) VALUES(77,'paused')")
    conn.execute(
        "INSERT INTO send_queue(dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,created_at,updated_at,enrollment_id) "
        "VALUES('D2',1,1,1,'b@example.com','s','b','pending','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z',77)"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db_path, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", tmp_path / "fmcsa.db", raising=False)
    # satisfy process_send_queue FMCSA-exists guard (no real FMCSA needed for this path)
    (tmp_path / "fmcsa.db").write_text("", encoding="utf-8")
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "is_blocked", lambda *a, **k: False)
    monkeypatch.setattr(ses, "recipient_is_suppressed", lambda *a, **k: False)
    monkeypatch.setattr(ses, "daily_send_budget", lambda *a, **k: 100)
    monkeypatch.setattr(ses, "hourly_send_budget", lambda *a, **k: 100)
    monkeypatch.setattr(ses, "hour_pace_allowance", lambda *a, **k: 100)
    monkeypatch.setattr(ses, "sends_this_hour", lambda *a, **k: 0)
    monkeypatch.setattr(ses, "ct_midnight_utc", lambda: "2026-01-01T06:00:00Z")
    monkeypatch.setattr(ses, "send_window_open", lambda *a, **k: True)
    monkeypatch.setattr(ses, "recipient_window", lambda *a, **k: (True, None))
    # bypass claim-selection complexity; this test pins the post-claim enrollment-liveness invariant
    monkeypatch.setattr(ses, "next_claimable_id", lambda conn, ts_now: 1)

    try:
        clock.clock_override = datetime(2026, 1, 2, 15, 0, 0, tzinfo=UTC)
        res = ses.process_send_queue(max_items=1)
    finally:
        clock.clock_override = None

    assert res["processed"] == 1
    assert res["items"][0]["status"] == "cancelled"
    note = (res["items"][0].get("note") or "").lower()
    assert "inactive" in note or "enrollment" in note

    conn2 = sqlite3.connect(db_path)
    conn2.row_factory = sqlite3.Row
    row = conn2.execute("SELECT status, error FROM send_queue WHERE id=1").fetchone()
    conn2.close()
    assert row["status"] == "cancelled"
    assert "enrollment" in (row["error"] or "").lower()
