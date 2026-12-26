"""Observability sweep — proactive operational alerts (spec phase 15)."""
import sqlite3
import pytest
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
    # the stuck-queue detector is INTENTIONALLY silent when the send window is closed —
    # including weekends under the production default send_weekdays_only='1'. tests of the
    # detector must pin the window open or they pass Mon-Fri and fail on weekends.
    conn.execute("INSERT INTO settings VALUES('send_weekdays_only','0')")
    return conn


@pytest.fixture(autouse=True)
def _isolate_registry_path(monkeypatch, tmp_path):
    # the ingest-staleness sweep reads the module-global registry path; tests must not
    # depend on the dev machine's actual (old) registry file
    import app.ses as ses
    fresh = tmp_path / "fmcsa_leads.db"
    fresh.touch()
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fresh, raising=False)
    yield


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


def test_ingest_stale_fires(monkeypatch, tmp_path):
    import app.ses as ses
    import os, time
    old = tmp_path / "fmcsa_leads.db"
    old.touch()
    old_ts = time.time() - 72 * 3600
    os.utime(old, (old_ts, old_ts))
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", old, raising=False)
    conn = _conn()
    conn.execute("INSERT INTO sent_messages(status,created_at) VALUES('sent',?)", (iso_z(datetime.utcnow()),))
    conn.commit()
    out = observability_sweep(conn)
    assert out["alerts"] >= 1
    row = conn.execute("SELECT alert_type FROM alerts WHERE alert_type='ingest_stale'").fetchone()
    assert row is not None, "ingest-stale alert must fire for a 72h-old registry"
    conn.close()
