"""intraday pace redistribution — operator directive jan 1: missed hours must be made up in
the remaining window so the full daily capacity always goes out."""
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.ses import intraday_pace_state, ensure_sender_accounts


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.execute(
        "CREATE TABLE sender_accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT, sender_email TEXT, sender_name TEXT, smtp_username TEXT, app_password TEXT, reply_to TEXT, daily_limit INTEGER, enabled INTEGER DEFAULT 1, created_at TEXT, warmup_enabled INTEGER DEFAULT 0, ramp_start TEXT, provider TEXT)"
    )
    conn.execute("CREATE TABLE send_attempts (id INTEGER PRIMARY KEY, queue_id INTEGER, sender_account_id INTEGER, started_at TEXT, finished_at TEXT, outcome TEXT, error TEXT, provider_message_id TEXT)")
    conn.execute("CREATE TABLE sent_messages (id INTEGER PRIMARY KEY, sender_account_id INTEGER, status TEXT, created_at TEXT, provider_message_id TEXT)")
    conn.execute(
        "INSERT INTO sender_accounts(label, sender_email, daily_limit, enabled, created_at) VALUES ('a','a@x.com',100,1,'2026-01-01'),('b','b@x.com',100,1,'2026-01-01')"
    )
    conn.commit()
    return conn


def _fake_now(monkeypatch, ct_hhmm):
    ct = ZoneInfo("America/Chicago")
    today = datetime.now(ct).date()
    h, m = (int(x) for x in ct_hhmm.split(":"))
    fake_ct = datetime(today.year, today.month, today.day, h, m, tzinfo=ct)
    fake_utc = fake_ct.astimezone(timezone.utc).replace(tzinfo=None)

    class _FakeDT:
        @staticmethod
        def now(tz=None):
            return fake_utc

    import app.clock
    monkeypatch.setattr(app.clock, "now_utc", lambda: fake_utc)
    return fake_utc


def _settings():
    # include a realistic global daily limit: parse_daily_limit's missing-key default is a
    # conservative 20 (system-wide doctrine), which would legitimately clamp the 200-cap
    # fixture and make the assertions test the wrong thing.
    return {"send_window_start": "07:00", "send_window_end": "19:00", "daily_limit": "5000"}


def test_on_pace_scale_is_one(monkeypatch):
    conn = _conn()
    # halfway through the 12h window (13:00 CT), half the capacity (100 of 200) sent
    _fake_now(monkeypatch, "13:00")
    start, end = _business_bounds_ct()
    # insert 100 accepted capacity-usage rows — mimic via sent_messages legacy rows
    conn.executemany(
        "INSERT INTO sent_messages(sender_account_id,status,created_at,provider_message_id) VALUES (?,?,?,?)",
        [(1, "sent", _ts_after(start, 1 + i), f"m{i}") for i in range(100)],
    )
    conn.commit()
    st = intraday_pace_state(conn, _settings())
    assert st["scale"] == pytest.approx(1.0, abs=0.05)
    assert st["deficit"] < 5


def test_missed_morning_scales_up(monkeypatch):
    conn = _conn()
    # halfway through the window, NOTHING sent — the rest of the day must run at 2x
    _fake_now(monkeypatch, "13:00")
    st = intraday_pace_state(conn, _settings())
    assert st["scale"] == pytest.approx(2.0, abs=0.1)
    assert st["deficit"] == pytest.approx(100, abs=2)


def test_scale_bounded_at_4x(monkeypatch):
    conn = _conn()
    # 90% through the window with nothing sent — ratio would be 10x, must clamp
    _fake_now(monkeypatch, "17:48")
    st = intraday_pace_state(conn, _settings())
    assert st["scale"] == 4.0


def test_before_window_scale_one(monkeypatch):
    conn = _conn()
    _fake_now(monkeypatch, "06:00")
    st = intraday_pace_state(conn, _settings())
    assert st["scale"] == 1.0


def test_after_window_scale_one(monkeypatch):
    conn = _conn()
    _fake_now(monkeypatch, "20:00")
    st = intraday_pace_state(conn, _settings())
    assert st["scale"] == 1.0


def test_ahead_of_pace_never_throttles(monkeypatch):
    conn = _conn()
    _fake_now(monkeypatch, "13:00")
    start, end = _business_bounds_ct()
    # 180 of 200 sent by mid-window — way ahead. scale must stay 1.0 (idle capacity is the
    # enemy, not early sends — operator directive).
    conn.executemany(
        "INSERT INTO sent_messages(sender_account_id,status,created_at,provider_message_id) VALUES (?,?,?,?)",
        [(1, "sent", _ts_after(start, 1 + (i % 60)), f"x{i}") for i in range(180)],
    )
    conn.commit()
    st = intraday_pace_state(conn, _settings())
    assert st["scale"] == 1.0


def _business_bounds_ct():
    """insert rows using the same string bounds the production counter uses — sqlite
    timestamp comparisons are lexicographic, so format fidelity matters."""
    from app.ses import business_day_bounds_utc
    s, e = business_day_bounds_utc()
    return s, e


def _ts_after(start_str, minutes):
    base = datetime.fromisoformat(start_str.replace("Z", ""))
    return (base + timedelta(minutes=minutes)).isoformat() + "Z"
