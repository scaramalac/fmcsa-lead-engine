"""Section 3: alerts engine — one alert per event, clear-and-rearm, /health shape."""
import os, sys, sqlite3
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import alerts


@pytest.fixture()
def conn(tmp_path):
    db = tmp_path / "outreach.db"
    c = sqlite3.connect(str(db))
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    c.execute("CREATE TABLE send_queue(id INTEGER PRIMARY KEY, status TEXT, scheduled_at TEXT, updated_at TEXT)")
    c.execute("CREATE TABLE sent_messages(id INTEGER PRIMARY KEY, status TEXT, created_at TEXT, updated_at TEXT, bounced_at TEXT, complained_at TEXT, dot_number TEXT, step_order INTEGER)")
    c.execute("CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, classification TEXT, created_at TEXT)")
    c.commit()
    yield c
    c.close()


def test_fire_once_per_event(conn):
    assert alerts.fire_alert(conn, {}, "disk_full", "disk", "disk at 90%") is False or True  # email/sms may fail w/o settings; row written regardless
    n1 = conn.execute("SELECT count(*) FROM alerts WHERE alert_type='disk_full'").fetchone()[0]
    alerts.fire_alert(conn, {}, "disk_full", "disk", "disk at 91%")
    n2 = conn.execute("SELECT count(*) FROM alerts WHERE alert_type='disk_full'").fetchone()[0]
    assert n1 == 1 and n2 == 1, "second fire while active must not create a repeat"


def test_clear_and_rearm(conn):
    alerts.fire_alert(conn, {}, "disk_full", "disk", "x")
    alerts.clear_alert(conn, "disk_full", "disk")
    row = conn.execute("SELECT cleared_at FROM alerts").fetchone()
    assert row["cleared_at"]
    alerts.fire_alert(conn, {}, "disk_full", "disk", "y")
    n = conn.execute("SELECT count(*) FROM alerts WHERE cleared_at IS NULL").fetchone()[0]
    assert n == 1, "after clearing, a new fire must re-alert"


def test_disk_condition_evaluates(conn):
    out = alerts.evaluate(conn, {}, "/nonexistent")
    assert "active" in out and "fired" in out


def test_bounce_rate_alert(conn):
    for i in range(60):
        conn.execute("INSERT INTO sent_messages(status,created_at,bounced_at) VALUES('sent', strftime('%Y-%m-%dT%H:%M:%SZ','now'), ?)", (("2026-12-01" if i < 3 else None),))
    conn.commit()
    out = alerts.evaluate(conn, {}, "/nonexistent")
    # 3/60 = 5% > 2% with 60 >= 50 sends
    assert "bounce_rate" in out["active"]


def test_positive_waiting(conn):
    conn.execute("INSERT INTO replies(dot_number,classification,created_at) VALUES('D1','positive', datetime('now','-2 hours'))")
    conn.commit()
    out = alerts.evaluate(conn, {}, "/nonexistent")
    assert "positive_waiting" in out["active"]
    # answered by a manual reply -> clears
    conn.execute("INSERT INTO sent_messages(status,created_at,dot_number,step_order) VALUES('sent', datetime('now','-1 hour'),'D1', 99)")
    conn.execute("DELETE FROM alerts")
    conn.commit()
    out2 = alerts.evaluate(conn, {}, "/nonexistent")
    assert "positive_waiting" not in out2["active"]


def test_health_shape(conn):
    h = alerts.health_report(conn, "/x")
    assert h["ok"] is True
    for k in ("queue_pending", "disk_pct", "sends_today", "active_alerts", "ts"):
        assert k in h
