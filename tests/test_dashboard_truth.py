"""Dashboard truth (Dec 31 operator complaint: 'info on dashboard is incorrect, not true
all time, need to filter by date'). Pins analytics_trend period-bounded totals and
human click counting."""
import sqlite3
from datetime import datetime, timedelta, date

from app import ses
from tests.test_weekly_summary import _db, _patch_common


def _insert(conn, *, dot, created_at, clicked_at=None, bot_click=0, opened_at=None, status="sent"):
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,clicked_at,bot_click,step_order)
           VALUES(?,1,1,?,'S',?,?,?,1,?,?,1)""",
        (dot, f"{dot.lower()}@x.com", status, created_at, opened_at, clicked_at, bot_click),
    )


def _iso(d):
    return datetime(d.year, d.month, d.day).isoformat(timespec="seconds") + "Z"


def test_period_today_bounds_totals(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    conn = sqlite3.connect(tmp_path / "outreach.db")
    today = date.today()
    week_ago = (datetime.combine(today, datetime.min.time()) - timedelta(days=7)).isoformat(timespec="seconds") + "Z"
    _insert(conn, dot="OLD1", created_at=week_ago)
    _insert(conn, dot="NEW1", created_at=datetime.now().isoformat(timespec="seconds") + "Z")
    conn.commit()
    conn.close()
    _patch_common(monkeypatch, tmp_path / "outreach.db")
    out_all = ses.analytics_trend(days=14)
    assert out_all["totals"]["sent"] == 2  # all-time default sees both
    out_today = ses.analytics_trend(days=14, period="today")
    assert out_today["totals"]["sent"] == 1  # bounded view sees only today's
    out_yest = ses.analytics_trend(days=14, period="yesterday")
    assert out_yest["totals"]["sent"] == 0


def test_clicks_counted_human_only(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    conn = sqlite3.connect(tmp_path / "outreach.db")
    now = datetime.now().isoformat(timespec="seconds") + "Z"
    _insert(conn, dot="C1", created_at=now, clicked_at=now)
    _insert(conn, dot="C2", created_at=now, clicked_at=now, bot_click=1)  # bot — excluded
    _insert(conn, dot="C3", created_at=now)  # no click
    conn.commit()
    conn.close()
    _patch_common(monkeypatch, tmp_path / "outreach.db")
    out = ses.analytics_trend(days=14, period="today")
    assert out["totals"]["clicked"] == 1
    assert out["totals"]["click_rate"] == round(100.0 / 3, 2)


def test_custom_range_bounds(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    conn = sqlite3.connect(tmp_path / "outreach.db")
    today = date.today()
    ten_ago = (datetime.combine(today, datetime.min.time()) - timedelta(days=10)).isoformat(timespec="seconds") + "Z"
    five_ago = (datetime.combine(today, datetime.min.time()) - timedelta(days=5)).isoformat(timespec="seconds") + "Z"
    now = datetime.now().isoformat(timespec="seconds") + "Z"
    _insert(conn, dot="D10", created_at=ten_ago)
    _insert(conn, dot="D5", created_at=five_ago)
    _insert(conn, dot="D0", created_at=now)
    conn.commit()
    conn.close()
    _patch_common(monkeypatch, tmp_path / "outreach.db")
    start = (today - timedelta(days=7)).isoformat()
    end = (today - timedelta(days=1)).isoformat()
    out = ses.analytics_trend(days=14, period="custom", start=start, end=end)
    assert out["totals"]["sent"] == 1  # only the 5-days-ago send falls in the window
