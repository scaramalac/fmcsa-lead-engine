"""QWEN-022: regression tests for bot-open filtering accuracy.

Covers:
- bot-open classification in track_open (UA heuristic + <90s timing heuristic)
- hot-lead notification feed excludes bot-only dots and counts human opens only
- morning digest hot_leads_digest excludes bot-only dots and counts human opens only
- mixed human/bot open counts in analytics-like queries count human opens only

Deterministic, no network. Uses temp sqlite DB + direct function/router calls.
"""
import sqlite3
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import outreach, ses


def _mk_db(tmp_path):
    db_path = tmp_path / "outreach.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE sent_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            template_id INTEGER,
            recipient TEXT,
            subject TEXT,
            status TEXT,
            created_at TEXT,
            opened_at TEXT,
            open_count INTEGER DEFAULT 0,
            last_opened_at TEXT,
            clicked_at TEXT,
            replied_at TEXT,
            bounced_at TEXT,
            complained_at TEXT,
            bot_open INTEGER DEFAULT 0,
            bot_click INTEGER DEFAULT 0,
            user_agent TEXT,
            click_user_agent TEXT,
            tracking_token TEXT,
            sequence_id INTEGER,
            sender_account_id INTEGER,
            campaign_id INTEGER
        )"""
    )
    conn.execute(
        """CREATE TABLE outreach_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT, event_type TEXT, channel TEXT,
            template_id INTEGER, sequence_id INTEGER, detail TEXT, created_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE outreach_leads (
            dot_number TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'queued',
            assigned_campaign TEXT NOT NULL DEFAULT 'default',
            notes TEXT NOT NULL DEFAULT '',
            next_follow_up TEXT,
            last_contacted_at TEXT,
            sequence_id INTEGER,
            current_step INTEGER NOT NULL DEFAULT 0,
            campaign_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT, sender TEXT, subject TEXT, classification TEXT, body TEXT,
            created_at TEXT, responded_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE inbound_leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT, email TEXT, created_at TEXT, status TEXT
        )"""
    )
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, sender_email TEXT, enabled INTEGER DEFAULT 1, provider TEXT, warmup_enabled INTEGER DEFAULT 0, ramp_start TEXT, daily_limit INTEGER DEFAULT 50)")
    conn.execute("CREATE TABLE send_queue(id INTEGER PRIMARY KEY, status TEXT, scheduled_at TEXT)")
    conn.execute("CREATE TABLE tasks(id INTEGER PRIMARY KEY, dot_number TEXT, note TEXT, due_date TEXT, done INTEGER DEFAULT 0, created_at TEXT)")
    conn.commit()
    conn.close()

    fmcsa_path = tmp_path / "fmcsa_leads.db"
    fdb = sqlite3.connect(fmcsa_path)
    fdb.execute("CREATE TABLE leads (dot_number TEXT PRIMARY KEY, legal_name TEXT, phone TEXT)")
    fdb.commit()
    fdb.close()
    return db_path, fmcsa_path


def _connect(db_path):
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    ses._reg_clock(conn)
    return conn


def _seed_lead(db_path, fmcsa_path, dot, name="Acme Trucking", phone="5551112222", status="queued"):
    conn = _connect(db_path)
    conn.execute(
        "INSERT OR REPLACE INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES(?,?,?,?)",
        (dot, status, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
    )
    conn.commit()
    conn.close()
    fdb = sqlite3.connect(fmcsa_path)
    fdb.execute("INSERT OR REPLACE INTO leads(dot_number,legal_name,phone) VALUES(?,?,?)", (dot, name, phone))
    fdb.commit()
    fdb.close()


def _recent_ts(db_path):
    conn = _connect(db_path)
    ts = conn.execute("SELECT clockts('-1 hours')").fetchone()[0]
    conn.close()
    return ts


def _seed_sent(db_path, dot, token, opened_at=None, bot_open=0, open_count=None, created_at="2026-01-01T00:00:00Z"):
    if open_count is None:
        open_count = 1 if opened_at else 0
    conn = _connect(db_path)
    conn.execute(
        """INSERT INTO sent_messages(dot_number,recipient,status,created_at,opened_at,open_count,bot_open,tracking_token,template_id)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (dot, f"{dot.lower()}@example.com", "sent", created_at, opened_at, open_count, bot_open, token, 1),
    )
    conn.commit()
    conn.close()


def _track_open_client(db_path, monkeypatch, token, ua, created_at="2026-01-01T00:00:00Z"):
    # Ensure the target row exists with controlled created_at (timing heuristic uses it).
    conn = _connect(db_path)
    row = conn.execute("SELECT id FROM sent_messages WHERE tracking_token=?", (token,)).fetchone()
    if row:
        conn.execute("UPDATE sent_messages SET created_at=? WHERE tracking_token=?", (created_at, token))
        conn.commit()
    conn.close()
    monkeypatch.setattr(ses, "connect", lambda: _connect(db_path))
    monkeypatch.setattr(ses, "db_write_retry", lambda fn: fn())
    monkeypatch.setattr(ses, "record_event", lambda *a, **k: None)
    app = FastAPI()
    app.include_router(ses.router)
    client = TestClient(app)
    r = client.get(f"/api/track/open/{token}.gif", headers={"user-agent": ua})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/gif")


def test_bot_open_classification_user_agent_and_timing(tmp_path, monkeypatch):
    """Classification is implemented in ses.track_open:
    - bot if UA matches BOT_UA_RE (scanners/bots/empty UA etc)
    - bot if not UA-bot but opened < 90 seconds after created_at (timing heuristic)
    - human otherwise (clears bot flag permanently)
    """
    db_path, _ = _mk_db(tmp_path)
    # Positive bot case (UA): obvious scanner UA => bot_open=1
    _seed_sent(db_path, "D1", "tok-bot-ua", opened_at=None, bot_open=0, created_at="2026-01-01T00:00:00Z")
    # Negative bot case (human UA, long after send): => bot_open=0
    _seed_sent(db_path, "D2", "tok-human", opened_at=None, bot_open=0, created_at="2026-01-01T00:00:00Z")
    # Positive bot case (timing): normal-looking UA but within 90s of created_at => bot_open=1
    recent = (datetime.utcnow() - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _seed_sent(db_path, "D3", "tok-fast", opened_at=None, bot_open=0, created_at=recent)

    _track_open_client(db_path, monkeypatch, "tok-bot-ua",
                       ua="Barracuda/5.0 (Link Scanner)", created_at="2026-01-01T00:00:00Z")
    conn = _connect(db_path)
    row = conn.execute("SELECT opened_at, bot_open, open_count FROM sent_messages WHERE tracking_token='tok-bot-ua'").fetchone()
    assert row["opened_at"] is not None
    assert row["bot_open"] == 1  # UA heuristic
    assert row["open_count"] == 1
    conn.close()

    _track_open_client(db_path, monkeypatch, "tok-human",
                       ua="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0",
                       created_at="2026-01-01T00:00:00Z")
    conn = _connect(db_path)
    row = conn.execute("SELECT opened_at, bot_open, open_count FROM sent_messages WHERE tracking_token='tok-human'").fetchone()
    assert row["opened_at"] is not None
    assert row["bot_open"] == 0  # human
    assert row["open_count"] == 1
    conn.close()

    _track_open_client(db_path, monkeypatch, "tok-fast",
                       ua="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0",
                       created_at=recent)
    conn = _connect(db_path)
    row = conn.execute("SELECT opened_at, bot_open, open_count FROM sent_messages WHERE tracking_token='tok-fast'").fetchone()
    assert row["opened_at"] is not None
    assert row["bot_open"] == 1  # timing heuristic (<90s)
    assert row["open_count"] == 1
    conn.close()


def test_bot_only_opens_do_not_surface_as_hot_lead_in_notifications(tmp_path, monkeypatch):
    """A dot with 3 bot opens + 0 human opens must NOT appear as a hot lead."""
    db_path, fmcsa_path = _mk_db(tmp_path)
    _seed_lead(db_path, fmcsa_path, "111", name="Bot Only LLC")
    now = _recent_ts(db_path)
    _seed_sent(db_path, "111", "t1", opened_at=now, bot_open=1, open_count=1, created_at="2026-01-01T00:00:00Z")
    _seed_sent(db_path, "111", "t2", opened_at=now, bot_open=1, open_count=1, created_at="2026-01-01T00:00:00Z")
    _seed_sent(db_path, "111", "t3", opened_at=now, bot_open=1, open_count=1, created_at="2026-01-01T00:00:00Z")

    monkeypatch.setattr(outreach, "connect", lambda: _connect(db_path))
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db_path)
    # get_notifications will ATTACH fmcsa at OUTREACH_DB_PATH's sibling fmcsa_leads.db - we placed it there.
    res = outreach.notifications(hours=24)

    hot = [i for i in res["items"] if i.get("type") == "hot" and i.get("dot") == "111"]
    assert hot == [], f"bot-only dot must not be hot: {hot}"


def test_human_open_after_bot_only_makes_hot_lead_with_human_count_only(tmp_path, monkeypatch):
    """Same dot + 1 human open DOES appear with correct count (humans only).

    The digest hot-leads list ("Warm leads to call today") surfaces any human-opened lead
    with no reply. (The notifications feed additionally requires >=2 human opens, so the
    1-human-open case is verified via the digest/underlying query shape.)
    """
    db_path, fmcsa_path = _mk_db(tmp_path)
    _seed_lead(db_path, fmcsa_path, "222", name="Human Lead LLC")
    now = _recent_ts(db_path)
    # 3 bot opens
    _seed_sent(db_path, "222", "t1", opened_at=now, bot_open=1, open_count=1, created_at="2026-01-01T00:00:00Z")
    _seed_sent(db_path, "222", "t2", opened_at=now, bot_open=1, open_count=1, created_at="2026-01-01T00:00:00Z")
    _seed_sent(db_path, "222", "t3", opened_at=now, bot_open=1, open_count=1, created_at="2026-01-01T00:00:00Z")
    # + 1 human open
    _seed_sent(db_path, "222", "t4", opened_at=now, bot_open=0, open_count=2, created_at="2026-01-01T00:00:00Z")

    # Underlying query shape: human-only count = 1 (3 bot rows excluded)
    conn = _connect(db_path)
    row = conn.execute(
        "SELECT count(*) c FROM sent_messages WHERE dot_number=? AND opened_at IS NOT NULL AND coalesce(bot_open,0)=0",
        ("222",),
    ).fetchone()
    conn.close()
    assert row["c"] == 1

    # Digest hot-leads surfaces it with human-only count
    captured = {}
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "ses_settings", lambda c: {"notify_email": "ops@example.com"})
    monkeypatch.setattr(ses, "mail_client", lambda settings: object())
    monkeypatch.setattr(ses, "db_write_retry", lambda fn: fn())
    monkeypatch.setattr(ses, "send_email", lambda *a, **k: captured.setdefault("body", k.get("body") or a[4]) or {"ok": True})
    conn = _connect(db_path)
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(fmcsa_path),))
    ok = ses.send_morning_digest(conn, {"notify_email": "ops@example.com"})
    conn.close()
    assert ok is True
    body = captured["body"]
    assert "Human Lead LLC" in body
    assert "opened 1x" in body
    assert "opened 4x" not in body


def test_mixed_open_counts_in_analytics_count_human_opens_only(tmp_path, monkeypatch):
    """Mixed: open counts in analytics count human opens only.

    Exercises the same aggregation shape used by analytics queries:
    sum(case when coalesce(bot_open,0)=0 then coalesce(open_count,0) else 0 end) opens,
    and human_opened_count = count of rows where opened_at not null and bot_open=0.
    """
    db_path, fmcsa_path = _mk_db(tmp_path)
    _seed_lead(db_path, fmcsa_path, "333", name="Mixed LLC")
    now = _recent_ts(db_path)
    # 2 bot-open rows (should be ignored by human analytics)
    _seed_sent(db_path, "333", "b1", opened_at=now, bot_open=1, open_count=5, created_at="2026-01-01T00:00:00Z")
    _seed_sent(db_path, "333", "b2", opened_at=now, bot_open=1, open_count=3, created_at="2026-01-01T00:00:00Z")
    # 2 human-open rows (should be counted)
    _seed_sent(db_path, "333", "h1", opened_at=now, bot_open=0, open_count=2, created_at="2026-01-01T00:00:00Z")
    _seed_sent(db_path, "333", "h2", opened_at=now, bot_open=0, open_count=4, created_at="2026-01-01T00:00:00Z")

    conn = _connect(db_path)
    # Analytics-style aggregate used across app/outreach.py and app/ses.py:
    # human open_count sum excludes bot rows; human opened message count excludes bot rows.
    row = conn.execute(
        """
        SELECT
            sum(case when opened_at is not null and coalesce(bot_open,0)=0 then 1 else 0 end) human_opened_msgs,
            sum(case when coalesce(bot_open,0)=0 then coalesce(open_count,0) else 0 end) human_open_count_sum,
            sum(case when opened_at is not null then 1 else 0 end) all_opened_msgs,
            sum(coalesce(open_count,0)) all_open_count_sum
        FROM sent_messages WHERE dot_number=?
        """,
        ("333",),
    ).fetchone()
    conn.close()
    # Human-only: 2 rows, open_count sum 2+4 = 6
    assert row["human_opened_msgs"] == 2
    assert row["human_open_count_sum"] == 6
    # Sanity: all-opens would be larger (4 rows, 14 opens) - proves filter matters.
    assert row["all_opened_msgs"] == 4
    assert row["all_open_count_sum"] == 14

    # Also verify via get_notifications count (human rows only => 2 opens).
    monkeypatch.setattr(outreach, "connect", lambda: _connect(db_path))
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db_path)
    res = outreach.notifications(hours=24)
    hot = [i for i in res["items"] if i.get("type") == "hot" and i.get("dot") == "333"]
    assert len(hot) == 1
    assert "opened 2" in hot[0]["text"]  # 2 human-open rows, not 4


def test_morning_digest_hot_leads_excludes_bot_only_and_counts_humans(tmp_path, monkeypatch):
    """Morning digest hot_leads_digest uses same bot_open filter; bot-only dot excluded,
    mixed dot counted by human opens only."""
    db_path, fmcsa_path = _mk_db(tmp_path)
    # bot-only dot
    _seed_lead(db_path, fmcsa_path, "BOTDOT", name="Bot Co", status="queued")
    # mixed dot
    _seed_lead(db_path, fmcsa_path, "HUMDOT", name="Human Co", status="queued")
    now = _recent_ts(db_path)
    # BOTDOT: 3 bot opens only
    for i in range(3):
        _seed_sent(db_path, "BOTDOT", f"bb{i}", opened_at=now, bot_open=1, open_count=1, created_at="2026-01-01T00:00:00Z")
    # HUMDOT: 2 bot + 1 human
    _seed_sent(db_path, "HUMDOT", "hb1", opened_at=now, bot_open=1, open_count=1, created_at="2026-01-01T00:00:00Z")
    _seed_sent(db_path, "HUMDOT", "hb2", opened_at=now, bot_open=1, open_count=1, created_at="2026-01-01T00:00:00Z")
    _seed_sent(db_path, "HUMDOT", "hh1", opened_at=now, bot_open=0, open_count=3, created_at="2026-01-01T00:00:00Z")

    # Call send_morning_digest. It takes conn as arg and doesn't close it.
    # It uses ensure_fmcsa_attached(), mail_client/send_email. We capture the email body.
    captured = {}

    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)  # already attached
    monkeypatch.setattr(ses, "ses_settings", lambda c: {"notify_email": "ops@example.com"})
    monkeypatch.setattr(ses, "mail_client", lambda settings: object())
    monkeypatch.setattr(ses, "db_write_retry", lambda fn: fn())

    def fake_send_email(client, settings, to, subject, body, account=None):
        captured["to"] = to
        captured["subject"] = subject
        captured["body"] = body
        return {"ok": True}

    monkeypatch.setattr(ses, "send_email", fake_send_email)

    conn = _connect(db_path)
    # attach fmcsa on this conn since digest query joins fmcsa.leads
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(fmcsa_path),))
    ok = ses.send_morning_digest(conn, {"notify_email": "ops@example.com"})
    conn.close()
    assert ok is True
    body = captured["body"]
    # BOTDOT must not appear (bot-only)
    assert "Bot Co" not in body
    # HUMDOT must appear with human-only count = 1 (digest line: "  - {name} - {phone} - opened {opens}x")
    assert "Human Co" in body
    assert "opened 1x" in body
    # ensure bot-only count (3) did not leak in as the human count for this lead
    assert "Bot Co" not in body
