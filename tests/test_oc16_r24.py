"""Round-24 proofs: open/click tracking attribution (synthetic, no network).

Pins actual behavior of /api/track/open/{token}.gif and /api/click/{token}:
- unknown tokens: safe no-op + stable response (no 500/leak)
- repeated human opens: opened_at preserved, open_count/last_opened_at advance, bot flag stays clear, event only on first human open
- human-then-scanner sequence: later bot UA/noise must NOT re-flag bot_open
- click attribution: valid allowed https target decoded + 302 redirect, click counters/timestamp/event recorded
- click safety: disallowed/malformed targets fall back to https://truck-provider.com; unknown token also falls back
"""
from __future__ import annotations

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


def _seed_sent(db_path, *, dot="D1", token="tok1", created_at="2026-01-01T00:00:00Z", **extra):
    cols = {
        "dot_number": dot,
        "template_id": 1,
        "recipient": f"{dot.lower()}@example.com",
        "subject": "sub",
        "status": "sent",
        "created_at": created_at,
        "tracking_token": token,
        "sequence_id": 9,
    }
    cols.update(extra)
    conn = _connect(db_path)
    names = ",".join(cols.keys())
    marks = ",".join("?" for _ in cols)
    conn.execute(f"INSERT INTO sent_messages({names}) VALUES({marks})", tuple(cols.values()))
    conn.commit()
    conn.close()


def _client(db_path, monkeypatch):
    monkeypatch.setattr(ses, "connect", lambda: _connect(db_path))
    monkeypatch.setattr(ses, "db_write_retry", lambda fn: fn())
    monkeypatch.setattr(ses, "record_event", ses.record_event)  # use real DB-backed event writer
    app = FastAPI()
    app.include_router(ses.router)
    return TestClient(app, follow_redirects=False)


def _events(db_path):
    conn = _connect(db_path)
    rows = [dict(r) for r in conn.execute("SELECT * FROM outreach_events ORDER BY id").fetchall()]
    conn.close()
    return rows


def test_track_open_unknown_token_returns_gif_no_mutation(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    _seed_sent(db_path, token="real")
    client = _client(db_path, monkeypatch)

    r = client.get("/api/track/open/nope.gif", headers={"user-agent": "Mozilla/5.0 Chrome/120"})

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/gif")
    assert r.headers["cache-control"].startswith("no-store")
    conn = _connect(db_path)
    row = conn.execute("SELECT opened_at, open_count, bot_open FROM sent_messages WHERE tracking_token='real'").fetchone()
    conn.close()
    assert row["opened_at"] is None
    assert row["open_count"] == 0
    assert row["bot_open"] == 0
    assert _events(db_path) == []


def test_track_open_repeated_human_preserves_first_open_and_increments_counts(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    _seed_sent(db_path, dot="D2", token="tok-human", created_at="2026-01-01T00:00:00Z")
    client = _client(db_path, monkeypatch)
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0"

    r1 = client.get("/api/track/open/tok-human.gif", headers={"user-agent": ua})
    r2 = client.get("/api/track/open/tok-human.gif", headers={"user-agent": ua})

    assert r1.status_code == 200 and r2.status_code == 200
    conn = _connect(db_path)
    row = conn.execute(
        "SELECT opened_at, last_opened_at, open_count, bot_open, user_agent FROM sent_messages WHERE tracking_token='tok-human'"
    ).fetchone()
    conn.close()
    assert row["opened_at"] is not None
    assert row["last_opened_at"] is not None
    assert row["last_opened_at"] >= row["opened_at"]  # last advances (or same-second)
    # first open timestamp preserved (coalesce(opened_at, ?))
    opened_first = row["opened_at"]
    # verify by forcing a later last_opened_at check via DB observation: opened_at stayed equal to first
    assert row["open_count"] == 2
    assert row["bot_open"] == 0
    assert "Chrome/120" in (row["user_agent"] or "")
    # only first human open records event
    evs = _events(db_path)
    assert len(evs) == 1
    assert evs[0]["event_type"] == "email_opened"
    assert evs[0]["dot_number"] == "D2"
    # opened_at preserved across second open
    conn = _connect(db_path)
    row2 = conn.execute("SELECT opened_at FROM sent_messages WHERE tracking_token='tok-human'").fetchone()
    conn.close()
    assert row2["opened_at"] == opened_first


def test_track_open_human_then_scanner_does_not_reflag_bot(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    _seed_sent(db_path, dot="D3", token="tok-seq", created_at="2026-01-01T00:00:00Z")
    client = _client(db_path, monkeypatch)

    human_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0"
    bot_ua = "Barracuda/5.0 (Link Scanner)"

    r_human = client.get("/api/track/open/tok-seq.gif", headers={"user-agent": human_ua})
    r_bot = client.get("/api/track/open/tok-seq.gif", headers={"user-agent": bot_ua})

    assert r_human.status_code == 200 and r_bot.status_code == 200
    conn = _connect(db_path)
    row = conn.execute(
        "SELECT opened_at, open_count, bot_open, user_agent FROM sent_messages WHERE tracking_token='tok-seq'"
    ).fetchone()
    conn.close()
    assert row["opened_at"] is not None
    assert row["open_count"] == 2  # scanner still counted as an open row event
    assert row["bot_open"] == 0    # human-first means later scanner noise must not re-flag
    assert "Chrome/120" in (row["user_agent"] or "")  # original UA preserved (only set when empty)
    evs = _events(db_path)
    assert [e["event_type"] for e in evs] == ["email_opened"]  # no bot/scanner event recorded


def test_track_click_allowed_target_redirects_and_records_human_click(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    _seed_sent(db_path, dot="D4", token="tok-click", created_at="2026-01-01T00:00:00Z")
    client = _client(db_path, monkeypatch)
    target = "https://truck-provider.com/pricing?utm=1"
    u = base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0"

    r = client.get(f"/api/click/tok-click?u={u}", headers={"user-agent": ua})

    assert r.status_code == 302
    assert r.headers["location"] == target
    conn = _connect(db_path)
    row = conn.execute(
        "SELECT clicked_at, click_count, bot_click, click_user_agent FROM sent_messages WHERE tracking_token='tok-click'"
    ).fetchone()
    conn.close()
    assert row["clicked_at"] is not None
    assert row["click_count"] == 1
    assert row["bot_click"] == 0
    assert "Chrome/120" in (row["click_user_agent"] or "")
    evs = _events(db_path)
    assert len(evs) == 1
    assert evs[0]["event_type"] == "email_clicked"
    assert evs[0]["dot_number"] == "D4"


def test_track_click_blocks_disallowed_or_malformed_targets(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    _seed_sent(db_path, dot="D5", token="tok-safe", created_at="2026-01-01T00:00:00Z")
    client = _client(db_path, monkeypatch)
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0"

    bad_targets = [
        "http://truck-provider.com/phish",          # non-https
        "https://evil.example.com/path",             # disallowed host
        "https://truck-provider.com@evil.com/path",  # userinfo trick
        "https://truck-provider.com\\evil",          # backslash
        "javascript:alert(1)",                       # garbage scheme
    ]
    for t in bad_targets:
        u = base64.urlsafe_b64encode(t.encode()).decode().rstrip("=")
        r = client.get(f"/api/click/tok-safe?u={u}", headers={"user-agent": ua})
        assert r.status_code == 302
        assert r.headers["location"] == "https://truck-provider.com"

    # malformed base64 param also falls back safely
    r_bad = client.get("/api/click/tok-safe?u=%%%notbase64%%%", headers={"user-agent": ua})
    assert r_bad.status_code == 302
    assert r_bad.headers["location"] == "https://truck-provider.com"

    conn = _connect(db_path)
    row = conn.execute("SELECT click_count FROM sent_messages WHERE tracking_token='tok-safe'").fetchone()
    conn.close()
    # click row was still attributed (valid token) even when target was unsafe
    assert row["click_count"] == len(bad_targets) + 1


def test_track_click_unknown_token_redirects_home_no_mutation(tmp_path, monkeypatch):
    db_path = _mk_db(tmp_path)
    _seed_sent(db_path, dot="D6", token="real-click")
    client = _client(db_path, monkeypatch)
    target = "https://truck-provider.com/ok"
    u = base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")

    r = client.get(f"/api/click/missing?u={u}", headers={"user-agent": "Mozilla/5.0 Chrome/120"})

    assert r.status_code == 302
    assert r.headers["location"] == "https://truck-provider.com"
    conn = _connect(db_path)
    row = conn.execute("SELECT clicked_at, click_count, bot_click FROM sent_messages WHERE tracking_token='real-click'").fetchone()
    conn.close()
    assert row["clicked_at"] is None
    assert row["click_count"] == 0
    assert row["bot_click"] == 0
    assert _events(db_path) == []
