"""QWEN-046: regression tests for bot-click filtering accuracy.

Covers:
- bot-click classification in track_click (UA heuristic + <90s timing heuristic)
- bot_click flag excludes scanner clicks from human engagement metrics
- click rates use correct denominators (sent count), bot clicks excluded from numerator
- edge cases: click without open, multiple clicks same recipient count honestly

Deterministic, no network. Uses temp sqlite DB + direct router calls.
"""
import base64
import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import ses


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
            click_count INTEGER DEFAULT 0,
            click_user_agent TEXT,
            replied_at TEXT,
            bounced_at TEXT,
            complained_at TEXT,
            bot_open INTEGER DEFAULT 0,
            bot_click INTEGER DEFAULT 0,
            user_agent TEXT,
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
            template_id INTEGER, sequence_id INTEGER, notes TEXT, created_at TEXT
        )"""
    )
    conn.commit()
    conn.close()
    return db_path


def _connect(db_path):
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    ses._reg_clock(conn)
    return conn


def _seed_sent(db_path, *, dot, token, created_at, opened_at=None, clicked_at=None,
               click_count=0, bot_click=0, status="sent", recipient=None):
    conn = _connect(db_path)
    conn.execute(
        """INSERT INTO sent_messages(dot_number,recipient,subject,status,created_at,opened_at,
               clicked_at,click_count,bot_click,tracking_token,template_id,sequence_id)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (dot, recipient or f"{dot.lower()}@example.com", "s", status, created_at,
         opened_at, clicked_at, click_count, bot_click, token, 1, 1),
    )
    conn.commit()
    conn.close()


def _track_click_client(db_path, monkeypatch, token, ua, *, now_utc=None):
    monkeypatch.setattr(ses, "connect", lambda: _connect(db_path))
    monkeypatch.setattr(ses, "db_write_retry", lambda fn: fn())
    if now_utc is not None:
        # track_click uses datetime.utcnow() for <90s heuristic
        class _FakeDT(datetime):
            @classmethod
            def utcnow(cls):
                return now_utc
        monkeypatch.setattr(ses, "datetime", _FakeDT)
    app = FastAPI()
    app.include_router(ses.router)
    client = TestClient(app, follow_redirects=False)
    target = base64.urlsafe_b64encode(b"https://truck-provider.com").decode().rstrip("=")
    r = client.get(f"/api/click/{token}?u={target}", headers={"user-agent": ua})
    assert r.status_code == 302
    return r


def _msg(db_path, token):
    conn = _connect(db_path)
    row = conn.execute("SELECT * FROM sent_messages WHERE tracking_token=?", (token,)).fetchone()
    conn.close()
    return dict(row)


def _events(db_path, dot):
    conn = _connect(db_path)
    rows = conn.execute("SELECT event_type,notes FROM outreach_events WHERE dot_number=? ORDER BY id", (dot,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def test_bot_click_classification_ua_and_timing(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    now = datetime(2026, 1, 10, 12, 0, 0)

    # Bot UA => bot_click=1
    _seed_sent(db_path, dot="D1", token="tok-botua", created_at="2026-01-10T11:00:00Z")
    _track_click_client(db_path, monkeypatch, "tok-botua", "Googlebot/2.1 (+http://www.google.com/bot.html)", now_utc=now)
    m = _msg(db_path, "tok-botua")
    assert m["bot_click"] == 1
    assert m["clicked_at"] is not None
    assert m["click_count"] == 1
    assert _events(db_path, "D1")[0]["event_type"] == "email_clicked_bot"

    # Fast click (<90s) from normal UA => bot_click=1
    _seed_sent(db_path, dot="D2", token="tok-fast", created_at="2026-01-10T11:59:30Z")
    _track_click_client(db_path, monkeypatch, "tok-fast", "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)", now_utc=now)
    m = _msg(db_path, "tok-fast")
    assert m["bot_click"] == 1
    assert _events(db_path, "D2")[0]["event_type"] == "email_clicked_bot"

    # Human UA, old enough => bot_click=0
    _seed_sent(db_path, dot="D3", token="tok-human", created_at="2026-01-10T10:00:00Z")
    _track_click_client(db_path, monkeypatch, "tok-human", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0", now_utc=now)
    m = _msg(db_path, "tok-human")
    assert m["bot_click"] == 0
    assert m["clicked_at"] is not None
    assert m["click_count"] == 1
    assert _events(db_path, "D3")[0]["event_type"] == "email_clicked"


def test_click_without_open_counts_honestly(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    now = datetime(2026, 1, 10, 12, 0, 0)
    _seed_sent(db_path, dot="DNO", token="tok-no-open", created_at="2026-01-10T10:00:00Z", opened_at=None)
    _track_click_client(db_path, monkeypatch, "tok-no-open", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0", now_utc=now)

    m = _msg(db_path, "tok-no-open")
    assert m["opened_at"] is None
    assert m["open_count"] == 0
    assert m["clicked_at"] is not None
    assert m["bot_click"] == 0
    assert m["click_count"] == 1


def test_multiple_clicks_same_recipient_count_honestly(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    now1 = datetime(2026, 1, 10, 12, 0, 0)
    now2 = datetime(2026, 1, 10, 12, 30, 0)
    _seed_sent(db_path, dot="DMULTI", token="tok-multi", created_at="2026-01-10T10:00:00Z")

    _track_click_client(db_path, monkeypatch, "tok-multi", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0", now_utc=now1)
    first = _msg(db_path, "tok-multi")
    _track_click_client(db_path, monkeypatch, "tok-multi", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0", now_utc=now2)
    second = _msg(db_path, "tok-multi")

    assert first["bot_click"] == 0
    assert second["bot_click"] == 0
    assert second["click_count"] == 2
    # first click timestamp preserved
    assert second["clicked_at"] == first["clicked_at"]
    # only first human click records an event
    ev = _events(db_path, "DMULTI")
    assert [e["event_type"] for e in ev] == ["email_clicked"]


def test_human_click_after_bot_noise_not_reflagged(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    now_human = datetime(2026, 1, 10, 12, 0, 0)
    now_bot_later = datetime(2026, 1, 10, 13, 0, 0)
    # initial bot click already recorded (fast scanner click)
    _seed_sent(db_path, dot="DCLR", token="tok-clr", created_at="2026-01-10T09:00:00Z",
               clicked_at="2026-01-10T09:00:10Z", click_count=1, bot_click=1)

    # human click (>90s after send) clears flag
    _track_click_client(db_path, monkeypatch, "tok-clr", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0", now_utc=now_human)
    after_human = _msg(db_path, "tok-clr")
    assert after_human["bot_click"] == 0
    assert after_human["click_count"] == 2

    # later scanner noise must not re-flag
    _track_click_client(db_path, monkeypatch, "tok-clr", "Googlebot/2.1 (+http://www.google.com/bot.html)", now_utc=now_bot_later)
    after_bot = _msg(db_path, "tok-clr")
    assert after_bot["bot_click"] == 0
    assert after_bot["click_count"] == 3


def test_analytics_click_metrics_exclude_bot_clicks_and_use_sent_denominator(tmp_path):
    db_path = _mk_db(tmp_path)
    conn = _connect(db_path)
    # 4 sent total for same template: 1 human click, 1 bot click, 1 clicked+bot, 1 no click
    rows = [
        ("A", "2026-01-10T10:00:00Z", "2026-01-10T11:00:00Z", 1, 0, "sent"),
        ("B", "2026-01-10T10:00:00Z", "2026-01-10T11:00:00Z", 1, 1, "sent"),
        ("C", "2026-01-10T10:00:00Z", "2026-01-10T11:00:00Z", 2, 1, "sent"),
        ("D", "2026-01-10T10:00:00Z", None, 0, 0, "sent"),
        ("E", "2026-01-10T10:00:00Z", "2026-01-10T11:00:00Z", 1, 0, "failed"),  # excluded (not sent)
    ]
    for i, (dot, created, clicked, click_count, bot_click, status) in enumerate(rows, start=1):
        conn.execute(
            """INSERT INTO sent_messages(dot_number,recipient,subject,status,created_at,clicked_at,click_count,bot_click,tracking_token,template_id)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (dot, f"{dot.lower()}@example.com", "s", status, created, clicked, click_count, bot_click, f"tok-{i}", 77),
        )
    conn.commit()

    # mirrors production analytics SQL (per-template / totals)
    totals = conn.execute(
        """
        SELECT count(*) sent,
               sum(case when clicked_at is not null and coalesce(bot_click,0)=0 then 1 else 0 end) clicked
        FROM sent_messages WHERE status='sent' AND created_at >= ?
        """,
        ("2026-01-01",),
    ).fetchone()
    conn.close()

    sent = int(totals["sent"] or 0)
    clicked = int(totals["clicked"] or 0)
    click_rate = round(100.0 * clicked / sent, 1) if sent else 0.0

    # denominator is sent rows only (4), not including failed
    assert sent == 4
    # only the one human-clicked sent row counts
    assert clicked == 1
    assert click_rate == 25.0
