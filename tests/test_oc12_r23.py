"""Round-23 proof lane: clamp/edge behavior and access edges on recently merged code."""
import json
import sqlite3
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import clock, ses


def _settings(**overrides):
    base = {
        "send_window_start": "08:00",
        "send_window_end": "18:00",
        "send_weekdays_only": "0",
    }
    base.update(overrides)
    return base


def test_first_touch_share_edge_values_and_malformed_clamp(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    conn = ses.connect()
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")

    cases = [
        ("0", 0.0),
        ("0.0", 0.0),
        ("1", 1.0),
        ("1.0", 1.0),
        ("-1", 0.0),
        ("-0.25", 0.0),
        ("1.5", 1.0),
        ("999", 1.0),
        ("not-a-number", 0.5),  # malformed -> default
        ("", 0.5),              # empty -> default
    ]
    for raw, expected in cases:
        conn.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES('first_touch_share',?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (raw, "2026-01-01T00:00:00Z"),
        )
        conn.commit()
        assert ses.first_touch_share(conn) == expected
    conn.close()


def test_cyber2027_content_denies_cross_workspace_and_unauthenticated(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))

    import app.google_auth as ga
    import app.workspaces as ws
    from app.main import app
    from app import cyber2027 as c27

    with TestClient(app):
        pass
    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="owner@truckprovider.com")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2,'Cybersecurity','cybersecurity','2026-12-27T00:00:00')")
    seed.execute("INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(3,'Other','other','2026-12-27T00:00:00')")
    # user is a member of OTHER workspace only, not cybersecurity
    seed.execute("INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(3,'other@truckprovider.com','owner','2026-12-27T00:00:00')")
    c27.ensure_cyber2027_schema(seed)
    seed.execute(
        """INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (c27.PROGRAM_KEY, "I1A", "intro", "A", 1, json.dumps(["s"]), "body", "", "h", "2026-12-27T00:00:00Z"),
    )
    seed.commit()
    seed.close()

    client = TestClient(app)

    monkeypatch.setattr(ga, "current_email", lambda req: "other@truckprovider.com")
    denied = client.get("/api/cyber2027/content")
    assert denied.status_code == 403
    assert "cybersecurity workspace" in denied.json()["detail"].lower()

    monkeypatch.setattr(ga, "current_email", lambda req: None)
    unauth = client.get("/api/cyber2027/content")
    assert unauth.status_code == 401
    assert "authentication required" in unauth.json()["detail"].lower()


def test_send_and_recipient_window_exact_edges_with_pinned_clock():
    # Pin clock so window evaluation is deterministic (send_window_open uses app.clock.now_utc).
    settings = _settings()
    try:
        clock.clock_override = datetime(2026, 6, 10, 13, 0, 0)  # Wed 13:00:00 UTC = 08:00:00 CDT
        assert ses.send_window_open(settings) is True  # exact start boundary (08:00 local)

        clock.clock_override = datetime(2026, 6, 10, 12, 59, 0)  # 07:59 CDT
        assert ses.send_window_open(settings) is False  # one minute before start

        clock.clock_override = datetime(2026, 6, 10, 23, 0, 0)  # 18:00 CDT
        assert ses.send_window_open(settings) is True  # exact end boundary

        clock.clock_override = datetime(2026, 6, 10, 23, 1, 0)  # 18:01 CDT
        assert ses.send_window_open(settings) is False  # one minute after end

        # recipient_window for unknown state falls back to global window; known state uses recipient TZ.
        clock.clock_override = datetime(2026, 6, 10, 13, 0, 0)  # 08:00 CDT (TX), 09:00 EDT (NY)
        open_now, next_open = ses.recipient_window(settings, "TX")
        assert open_now is True
        assert next_open is None

        open_now, next_open = ses.recipient_window(settings, "")
        assert open_now is True  # fallback to global Chicago window
        assert next_open is None

        clock.clock_override = datetime(2026, 6, 10, 12, 59, 0)  # 07:59 CDT, before TX opens
        open_now, next_open = ses.recipient_window(settings, "TX")
        assert open_now is False
        assert next_open is not None
        assert next_open.tzinfo.key == "America/Chicago"
        assert (next_open.hour, next_open.minute) == (8, 0)

        clock.clock_override = datetime(2026, 6, 10, 12, 30, 0)  # 07:30 CDT / 08:30 EDT
        open_now, next_open = ses.recipient_window(settings, "NY")
        assert open_now is True  # NY already open in its local time
        assert next_open is None
    finally:
        clock.clock_override = None
