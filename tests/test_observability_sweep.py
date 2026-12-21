"""Observability sweep — proactive operational alerts (spec phase 15)."""
import sqlite3
from datetime import datetime, timedelta
from app.ses import observability_sweep, iso_z


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE send_queue(id INTEGER PRIMARY KEY, status TEXT, scheduled_at TEXT)")
    conn.execute("CREATE TABLE sent_messages(id INTEGER PRIMARY KEY, status TEXT, created_at TEXT, bounced_at TEXT)")
    conn.execute("CREATE TABLE outreach_events(id INTEGER PRIMARY KEY, dot_number TEXT, event_type TEXT, channel TEXT, notes TEXT, created_at TEXT)")
    conn.execute("INSERT INTO settings VALUES('send_window_start','0')")
    conn.execute("INSERT INTO settings VALUES('send_window_end','23')")
    return conn


def test_queue_stuck_fires_when_starved():
    conn = _conn()
    old = iso_z(datetime.utcnow() - timedelta(hours=3))
    for _ in range(25):
        conn.execute("INSERT INTO send_queue(status,scheduled_at) VALUES('pending',?)", (old,))
    conn.commit()
    out = observability_sweep(conn)
    assert out["alerts"] >= 1
    ev = conn.execute("SELECT notes FROM outreach_events WHERE event_type='obs_alert' AND notes LIKE 'queue_stuck%'").fetchone()
    assert ev is not None
    conn.close()


def test_queue_stuck_silent_when_flowing():
    conn = _conn()
    old = iso_z(datetime.utcnow() - timedelta(hours=3))
    for _ in range(25):
        conn.execute("INSERT INTO send_queue(status,scheduled_at) VALUES('pending',?)", (old,))
    conn.execute("INSERT INTO sent_messages(status,created_at) VALUES('sent',?)", (iso_z(datetime.utcnow()),))
    conn.commit()
    out = observability_sweep(conn)
    assert out["alerts"] == 0
    conn.close()


def test_bounce_early_warning():
    conn = _conn()
    recent = iso_z(datetime.utcnow() - timedelta(hours=5))
    for i in range(100):
        bounced = recent if i < 3 else None  # 3% bounce — above 2% warn, below 5%
        conn.execute("INSERT INTO sent_messages(status,created_at,bounced_at) VALUES('sent',?,?)", (recent, bounced))
    conn.commit()
    out = observability_sweep(conn)
    assert out["alerts"] >= 1
    ev = conn.execute("SELECT notes FROM outreach_events WHERE notes LIKE 'bounce_early_warning%'").fetchone()
    assert ev is not None
    conn.close()


def test_dedupe_within_6h():
    conn = _conn()
    old = iso_z(datetime.utcnow() - timedelta(hours=3))
    for _ in range(25):
        conn.execute("INSERT INTO send_queue(status,scheduled_at) VALUES('pending',?)", (old,))
    conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES('','obs_alert','system','queue_stuck: prior',?)", (iso_z(datetime.utcnow() - timedelta(hours=1)),))
    conn.commit()
    out = observability_sweep(conn)
    assert out["alerts"] == 0  # already alerted recently — no spam
    conn.close()
