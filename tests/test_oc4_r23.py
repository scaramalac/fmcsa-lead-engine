import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import app.clock as clock
import app.ses as ses
from app.outreach import init_outreach_db


def _env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    # process_send_queue requires FMCSA db file to exist
    sqlite3.connect(str(fdb)).close()
    monkeypatch.setenv("OUTREACH_DB_PATH", str(odb))
    monkeypatch.setenv("FMCSA_DB_PATH", str(fdb))
    init_outreach_db()
    conn = sqlite3.connect(str(odb))
    conn.row_factory = sqlite3.Row
    ses.ensure_sender_accounts(conn, {})
    conn.commit()
    conn.close()
    return str(odb), str(fdb)


def _db(odb):
    conn = sqlite3.connect(odb)
    conn.row_factory = sqlite3.Row
    ses.ensure_sender_accounts(conn, {})
    return conn


def _seed_queue(conn):
    conn.execute(
        """INSERT INTO send_queue(id,dot_number,template_id,sequence_id,step_order,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,campaign_id,enrollment_id,sender_account_id)
           VALUES(1,'DOT1',1,1,1,'a@example.com','s','b','pending','2001-01-01T00:00:00Z',0,'','2001-01-01T00:00:00Z','2001-01-01T00:00:00Z',10,77,1)"""
    )
    conn.commit()


def test_first_touch_share_edge_values_pin_clamp_behavior(tmp_path, monkeypatch):
    odb, _ = _env(tmp_path, monkeypatch)
    conn = _db(odb)
    # default when unset
    assert ses.first_touch_share(conn) == 0.5

    cases = {
        "0": 0.0,
        "0.0": 0.0,
        "1": 1.0,
        "1.0": 1.0,
        "-1": 0.0,
        "-0.25": 0.0,
        "2": 1.0,
        "1.5": 1.0,
        "0.25": 0.25,
        "": 0.5,          # empty string falls back to default
        "not-a-number": 0.5,  # malformed -> default
        None: 0.5,
    }
    for raw, expected in cases.items():
        if raw is None:
            conn.execute("DELETE FROM settings WHERE key='first_touch_share'")
        else:
            conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('first_touch_share',?,?)", (raw, "2026-01-01T00:00:00Z"))
        conn.commit()
        got = ses.first_touch_share(conn)
        assert got == expected, (raw, got, expected)
        assert 0.0 <= got <= 1.0
    conn.close()


def test_enrollment_liveness_deleted_and_flipped_mid_queue(tmp_path, monkeypatch):
    """process_send_queue must never dispatch a row whose linked enrollment is gone or not active."""
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        clock.clock_override = datetime(2026, 1, 15, 16, 0, 0)  # inside window, weekday
        conn = _db(odb)
        # real enabled sender so queue selection can proceed to liveness check
        conn.execute("""INSERT INTO sender_accounts(label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,warmup_enabled,ramp_start,smtp_host,smtp_port,imap_host,imap_port,provider)
                        VALUES('t','t@example.com','T','u','p','t@example.com',100,1,'2026-01-01',0,'2026-01-01','h',587,'ih',993,'smtp')""")
        conn.execute("CREATE TABLE IF NOT EXISTS enrollments(id INTEGER PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO enrollments(id,status) VALUES(77,'active')")
        _seed_queue(conn)

        # minimize unrelated gates so we reach enrollment-liveness check
        monkeypatch.setattr(ses, "send_window_open", lambda *a, **k: True)
        monkeypatch.setattr(ses, "hour_pace_allowance", lambda *a, **k: 999)
        monkeypatch.setattr(ses, "is_blocked", lambda *a, **k: False)
        if hasattr(ses, "suppression_reason"):
            monkeypatch.setattr(ses, "suppression_reason", lambda *a, **k: None)

        # flipped mid-queue: paused
        conn.execute("UPDATE enrollments SET status='paused' WHERE id=77")
        conn.commit()
        out = ses.process_send_queue(max_items=1)
        row = conn.execute("SELECT status,error FROM send_queue WHERE id=1").fetchone()
        assert out["processed"] == 1
        assert out["items"][0]["status"] == "cancelled"
        assert "enrollment missing or inactive at send time" == (row["error"] or "")
        assert "send aborted" in out["items"][0]["note"]
        assert row["status"] == "cancelled"

        # deleted entirely
        conn.execute("UPDATE send_queue SET status='pending', error='', attempts=0, updated_at='2001-01-01T00:00:00Z'")
        conn.execute("DELETE FROM enrollments WHERE id=77")
        conn.commit()
        out2 = ses.process_send_queue(max_items=1)
        row2 = conn.execute("SELECT status,error FROM send_queue WHERE id=1").fetchone()
        assert out2["items"][0]["status"] == "cancelled"
        assert (row2["error"] or "") == "enrollment missing or inactive at send time"
        assert row2["status"] == "cancelled"

        # flipped to terminal/other non-active status
        conn.execute("UPDATE send_queue SET status='pending', error='', attempts=0, updated_at='2001-01-01T00:00:00Z'")
        conn.execute("INSERT INTO enrollments(id,status) VALUES(77,'completed')")
        conn.commit()
        out3 = ses.process_send_queue(max_items=1)
        row3 = conn.execute("SELECT status,error FROM send_queue WHERE id=1").fetchone()
        assert out3["items"][0]["status"] == "cancelled"
        assert (row3["error"] or "") == "enrollment missing or inactive at send time"
        assert row3["status"] == "cancelled"
        conn.close()
    finally:
        clock.clock_override = old


def test_send_window_and_recipient_window_exact_edges_with_pinned_clock(tmp_path, monkeypatch):
    odb, _ = _env(tmp_path, monkeypatch)
    old = clock.clock_override
    try:
        conn = _db(odb)
        settings = {"send_window_start": "08:00", "send_window_end": "18:00", "send_weekdays_only": "1"}

        # Chicago business window (send_window_open): minute-granular, end-minute inclusive.
        clock.clock_override = datetime(2026, 1, 5, 14, 0, 0)  # Mon 08:00:00 CST
        assert ses.send_window_open(settings) is True
        clock.clock_override = datetime(2026, 1, 5, 13, 59, 59)  # Mon 07:59:59 CST
        assert ses.send_window_open(settings) is False
        clock.clock_override = datetime(2026, 1, 6, 0, 0, 0)  # Mon 18:00:00 CST (end minute inclusive)
        assert ses.send_window_open(settings) is True
        clock.clock_override = datetime(2026, 1, 6, 0, 0, 59)  # still 18:00 CST minute
        assert ses.send_window_open(settings) is True
        clock.clock_override = datetime(2026, 1, 6, 0, 1, 0)  # Mon 18:01:00 CST
        assert ses.send_window_open(settings) is False
        clock.clock_override = datetime(2026, 1, 10, 16, 0, 0)  # Sat
        assert ses.send_window_open(settings) is False

        # recipient_window uses recipient state timezone; unknown state resolves to America/Chicago fallback.
        clock.clock_override = datetime(2026, 1, 5, 14, 0, 0)  # 08:00 CST / 09:00 EST
        ok, nxt = ses.recipient_window(settings, "TX")
        assert ok is True and nxt is None
        ok2, nxt2 = ses.recipient_window(settings, "NY")  # 09:00 EST, inside
        assert ok2 is True and nxt2 is None

        clock.clock_override = datetime(2026, 1, 5, 13, 30, 0)  # 07:30 CST / 08:30 EST
        ok3, nxt3 = ses.recipient_window(settings, "TX")  # before TX open
        assert ok3 is False
        assert nxt3 == datetime(2026, 1, 5, 8, 0, tzinfo=ZoneInfo("America/Chicago"))
        ok4, nxt4 = ses.recipient_window(settings, "NY")  # already open in NY
        assert ok4 is True and nxt4 is None

        # Unknown state -> falls back to Chicago timezone/window result (not None/None).
        ok5, nxt5 = ses.recipient_window(settings, "ZZ")
        assert ok5 is False
        assert nxt5 == datetime(2026, 1, 5, 8, 0, tzinfo=ZoneInfo("America/Chicago"))
        assert ses.recipient_tz("ZZ").key == "America/Chicago"
        conn.close()
    finally:
        clock.clock_override = old


def test_cyber2027_content_endpoint_cross_workspace_denied(tmp_path, monkeypatch):
    """Content endpoint is read-only but workspace-scoped: non-cyber user is denied."""
    from fastapi.testclient import TestClient
    import app.google_auth as ga
    from app.main import app
    import app.workspaces as ws

    odb, _ = _env(tmp_path, monkeypatch)
    conn = _db(odb)
    # minimal campaigns table required by workspace schema bootstrap
    conn.execute("CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY, name TEXT)")
    conn.commit()
    ws.ensure_workspace_schema(conn)
    ws.bootstrap_base_workspaces(conn, operator_email="stan@truckprovider.com")
    conn.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(3, 'Other Workspace', 'other', '2026-12-27T00:00:00')")
    conn.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(3, 'other@example.com', 'owner', '2026-12-27T00:00:00')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(ga, "current_email", lambda req: "other@example.com")
    client = TestClient(app)
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 403
    assert "cybersecurity workspace" in r.json().get("detail", "").lower()

    # unauthenticated also denied
    monkeypatch.setattr(ga, "current_email", lambda req: "")
    client2 = TestClient(app)
    r2 = client2.get("/api/cyber2027/content")
    assert r2.status_code == 401
