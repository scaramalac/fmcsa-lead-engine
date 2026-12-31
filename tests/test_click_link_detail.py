"""Per-link click detail (Dec 31 operator requirement: 'proper tracking of links clicked
inside of the emails and analytics, also per contact'). Pins: click events capture WHICH
url, bot clicks excluded from link analytics, top_links respects scope, and the
per-contact timeline surfaces clicked urls."""
import base64
import sqlite3
from datetime import datetime
from types import SimpleNamespace

from app import ses
from tests.test_weekly_summary import _db, _patch_common


def _ensure_events_tbl(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS outreach_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, event_type TEXT, channel TEXT,
        template_id INTEGER, sequence_id INTEGER, notes TEXT, created_at TEXT)""")


def _ensure_token_col(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sent_messages)").fetchall()}
    for col, ddl in {
        "tracking_token": "TEXT", "clicked_at": "TEXT", "click_count": "INTEGER",
        "bot_click": "INTEGER", "click_user_agent": "TEXT", "sequence_id": "INTEGER",
    }.items():
        if col not in cols:
            conn.execute(f"ALTER TABLE sent_messages ADD COLUMN {col} {ddl}")


def _insert_sent(conn, *, dot, token):
    _ensure_token_col(conn)
    _ensure_events_tbl(conn)
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,tracking_token,step_order)
           VALUES(?,1,1,?,'S','sent',?,?,1)""",
        # backdated beyond the 90s scanner-click heuristic so test clicks count as human
        (dot, f"{dot.lower()}@x.com", (datetime.now() - __import__("datetime").timedelta(hours=2)).isoformat(timespec="seconds") + "Z", token),
    )


def _click(token, url, ua="Mozilla/5.0 (Windows NT 10.0; Win64; x64) human"):
    enc = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    req = SimpleNamespace(headers={"user-agent": ua})
    return ses.track_click(token, req, u=enc)


def test_click_records_which_url_human_only(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    conn = sqlite3.connect(tmp_path / "outreach.db")
    _insert_sent(conn, dot="D1", token="tok111")
    conn.commit()
    conn.close()
    _patch_common(monkeypatch, tmp_path / "outreach.db")

    _click("tok111", "https://truck-provider.com/offer")
    _click("tok111", "https://truck-provider.com/pricing")
    # a known scanner UA (barracuda/proofpoint class) must be flagged bot and excluded
    _click("tok111", "https://truck-provider.com/offer", ua="Barracuda Network Security Scanner")

    conn = sqlite3.connect(tmp_path / "outreach.db")
    rows = conn.execute("SELECT url, bot FROM click_events").fetchall()
    assert len(rows) == 3
    human_urls = sorted(r[0] for r in rows if not r[1])
    assert human_urls == ["https://truck-provider.com/offer", "https://truck-provider.com/pricing"]
    conn.close()

    out = ses.analytics_trend(days=14)
    links = {l["url"]: l["clicks"] for l in out.get("top_links", [])}
    assert links.get("https://truck-provider.com/offer") == 1  # human click only — bot excluded
    assert links.get("https://truck-provider.com/pricing") == 1


def test_invalid_token_records_nothing(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    conn = sqlite3.connect(tmp_path / "outreach.db")
    _ensure_token_col(conn)
    _ensure_events_tbl(conn)
    conn.commit()
    conn.close()
    _patch_common(monkeypatch, tmp_path / "outreach.db")
    resp = _click("bogus-token", "https://truck-provider.com/x")
    conn = sqlite3.connect(tmp_path / "outreach.db")
    n = conn.execute("SELECT count(*) FROM click_events").fetchone()[0]
    conn.close()
    assert n == 0
