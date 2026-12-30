"""Spec scenario 40: reporting date ranges — period filtering must actually bound queries."""
import sqlite3
from app import ses


def _db(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE sent_messages(id INTEGER PRIMARY KEY, dot_number TEXT, template_id INTEGER, recipient TEXT, subject TEXT, status TEXT, created_at TEXT, opened_at TEXT, open_count INTEGER, clicked_at TEXT, replied_at TEXT, bounced_at TEXT, bot_open INTEGER, bot_click INTEGER)")
    conn.execute("CREATE TABLE templates(id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO templates VALUES(1,'t1')")
    # one send today-ish, one 10 days ago, one 40 days ago
    conn.execute("INSERT INTO sent_messages(dot_number,template_id,recipient,status,created_at) VALUES('a',1,'a@x.com','sent',datetime('now','-1 hours'))")
    conn.execute("INSERT INTO sent_messages(dot_number,template_id,recipient,status,created_at) VALUES('b',1,'b@x.com','sent',datetime('now','-10 days'))")
    conn.execute("INSERT INTO sent_messages(dot_number,template_id,recipient,status,created_at) VALUES('c',1,'c@x.com','sent',datetime('now','-40 days'))")
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE send_queue(id INTEGER PRIMARY KEY, status TEXT, scheduled_at TEXT)")
    conn.execute("CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, classification TEXT, body TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT)")
    conn.commit()
    conn.close()
    return db


def test_period_since_bounds():
    # narrower windows must produce later cutoffs than wider ones
    assert ses._period_since("today") > ses._period_since("last7")
    assert ses._period_since("last7") > ses._period_since("all")
    assert ses._period_since("month") <= ses._period_since("today")


def test_period_strings_are_valid_iso():
    for p in ("today", "yesterday", "last7", "week", "month", "all"):
        v = ses._period_since(p)
        assert isinstance(v, str) and len(v) >= 10, f"{p} produced invalid cutoff {v!r}"


def test_period_since_last30():
    import app.ses as ses
    from datetime import date, timedelta
    assert ses._period_since("last30") == (date.today() - timedelta(days=30)).isoformat() + "T00:00:00Z"
    # ordering sanity: last30 is the oldest rolling window short of all-time
    assert ses._period_since("last30") < ses._period_since("last7")
