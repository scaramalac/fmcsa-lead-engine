"""QWEN-067: operator weekly-summary correctness proofs.

Pins ACTUAL behavior of period_stats, analytics_trend, and per_week (ses_analytics):
- timezone-correct bucketing: period_stats/analytics_trend use local-midnight boundaries
  (offset_hours from local-vs-UTC) not UTC-naive midnight.
- conservation proof: sum of per_week buckets == unbucketed totals for same window (all-time, <=8 weeks).
- empty windows render zero rows/zeros honestly (no errors, no divide-by-zero).
- workspace-scoped counts never include foreign rows (two-workspace fixture).
- reply-rate denominators: zero-sent windows never divide-by-zero.

Synthetic only, no network.
"""
import sqlite3
from datetime import date, datetime, timedelta

from app import ses


def _db(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", tmp_path / "fmcsa.db", raising=False)
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE sent_messages(
            id INTEGER PRIMARY KEY,
            dot_number TEXT,
            template_id INTEGER,
            sender_account_id INTEGER,
            recipient TEXT,
            subject TEXT,
            status TEXT,
            created_at TEXT,
            opened_at TEXT,
            open_count INTEGER DEFAULT 0,
            clicked_at TEXT,
            replied_at TEXT,
            bounced_at TEXT,
            complained_at TEXT,
            bot_open INTEGER DEFAULT 0,
            bot_click INTEGER DEFAULT 0,
            step_order INTEGER DEFAULT 1,
            body_hash TEXT,
            body TEXT
        );
        CREATE TABLE templates(id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE send_queue(id INTEGER PRIMARY KEY, status TEXT, scheduled_at TEXT, sender_account_id INTEGER);
        CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, classification TEXT, body TEXT, created_at TEXT, account_email TEXT);
        CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT);
        CREATE TABLE inbound_leads(id INTEGER PRIMARY KEY, status TEXT, created_at TEXT);
        CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, sender_email TEXT, enabled INTEGER DEFAULT 1, provider TEXT, workspace_id INTEGER, daily_limit INTEGER DEFAULT 50);
        CREATE TABLE blacklist_checks(id INTEGER PRIMARY KEY, domain TEXT, list_name TEXT, listed INTEGER DEFAULT 0);
        CREATE TABLE signed_carriers(id INTEGER PRIMARY KEY, weekly_gross REAL DEFAULT 0);
        CREATE TABLE placement_probes(id INTEGER PRIMARY KEY);
        """
    )
    conn.commit()
    conn.close()
    return db


def _connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ses._reg_clock(conn)
    return conn


def _seed_accounts(conn):
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(2,'b@ws2.com',1,'ses',2)")


def _local_offset_hours():
    # Same formula as production code (app/ses.py period_stats/analytics_trend).
    return round((datetime.now() - datetime.utcnow()).total_seconds() / 3600)


def _insert_sent(conn, *, dot, sender_account_id=1, created_at, opened_at=None, replied_at=None, bounced_at=None, bot_open=0, status="sent"):
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bounced_at,bot_open,bot_click,step_order)
           VALUES(?,1,?,?,'S',?,?,?,1,?,?,?,0,1)""",
        (dot, sender_account_id, f"{dot.lower()}@x.com", status, created_at, opened_at, replied_at, bounced_at, bot_open),
    )


def _patch_common(monkeypatch, db):
    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)


def test_period_stats_uses_local_midnight_not_utc_naive(tmp_path, monkeypatch):
    """period_stats('today') boundary is local midnight (offset formula), not UTC midnight."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    today = date.today()
    off = _local_offset_hours()
    local_midnight_utc = datetime(today.year, today.month, today.day) - timedelta(hours=off)
    just_before_local_midnight = (local_midnight_utc - timedelta(minutes=30)).isoformat(timespec="seconds") + "Z"
    just_after_local_midnight = (local_midnight_utc + timedelta(minutes=30)).isoformat(timespec="seconds") + "Z"

    # before local midnight -> should NOT be in today's bucket
    _insert_sent(conn, dot="BEFORE", created_at=just_before_local_midnight)
    # after local midnight -> should be in today's bucket
    _insert_sent(conn, dot="AFTER", created_at=just_after_local_midnight)
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)
    res = ses.period_stats(period="today", workspace="")
    # Only AFTER should count
    assert int(res.get("sent") or 0) == 1


def test_analytics_trend_uses_local_midnight_not_utc_naive(tmp_path, monkeypatch):
    """analytics_trend daily buckets use local-midnight boundaries (offset formula), not UTC-naive."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    today = date.today()
    off = _local_offset_hours()
    local_midnight_utc = datetime(today.year, today.month, today.day) - timedelta(hours=off)
    just_before_local_midnight = (local_midnight_utc - timedelta(minutes=30)).isoformat(timespec="seconds") + "Z"
    just_after_local_midnight = (local_midnight_utc + timedelta(minutes=30)).isoformat(timespec="seconds") + "Z"

    _insert_sent(conn, dot="BEFORE", created_at=just_before_local_midnight)
    _insert_sent(conn, dot="AFTER", created_at=just_after_local_midnight)
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)
    res = ses.analytics_trend(days=7, workspace="")
    days = {d["date"]: d for d in res["days"]}
    assert days[today.isoformat()]["sent"] == 1
    # the "before" row falls on previous local day
    prev = (today - timedelta(days=1)).isoformat()
    assert days[prev]["sent"] == 1


def test_per_week_conservation_sum_equals_unbucketed_totals(tmp_path, monkeypatch):
    """Sum of per_week buckets equals unbucketed totals for same window (all-time, data within 8 weeks)."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    # 6 messages across 3 weeks (all within last 8 weeks so LIMIT 8 includes them)
    base = datetime.utcnow() - timedelta(days=20)
    rows = [
        ("A1", base.isoformat(timespec="seconds") + "Z", (base + timedelta(hours=1)).isoformat(timespec="seconds") + "Z", None, 0),
        ("A2", (base + timedelta(days=1)).isoformat(timespec="seconds") + "Z", None, (base + timedelta(days=1, hours=2)).isoformat(timespec="seconds") + "Z", 0),
        ("B1", (base + timedelta(days=7)).isoformat(timespec="seconds") + "Z", (base + timedelta(days=7, hours=1)).isoformat(timespec="seconds") + "Z", None, 1),  # bot open
        ("B2", (base + timedelta(days=8)).isoformat(timespec="seconds") + "Z", None, None, 0),
        ("C1", (base + timedelta(days=14)).isoformat(timespec="seconds") + "Z", None, None, 0),
        ("C2", (base + timedelta(days=15)).isoformat(timespec="seconds") + "Z", (base + timedelta(days=15, hours=1)).isoformat(timespec="seconds") + "Z", (base + timedelta(days=15, hours=2)).isoformat(timespec="seconds") + "Z", 0),
    ]
    for dot, created, opened, replied, bot in rows:
        _insert_sent(conn, dot=dot, created_at=created, opened_at=opened, replied_at=replied, bot_open=bot)
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)
    res = ses.ses_analytics(period="all", workspace="")
    per_week = res["per_week"]
    totals = res["totals"]

    # Conservation: sum of buckets == unbucketed totals (same source rows, no window filter, <=8 weeks)
    assert sum(int(r["sent"]) for r in per_week) == int(totals["sent"])
    assert sum(int(r["opened"]) for r in per_week) == int(totals["opened"])
    assert sum(int(r["replied"]) for r in per_week) == int(totals["replied"])
    assert sum(int(r["bounced"]) for r in per_week) == int(totals["bounced"])
    # sanity: expected totals
    assert int(totals["sent"]) == 6
    assert int(totals["opened"]) == 2  # A1 human, B1 bot excluded, C2 human
    assert int(totals["replied"]) == 2  # A2, C2
    assert int(totals["bounced"]) == 0


def test_empty_windows_zero_honest_no_errors(tmp_path, monkeypatch):
    """Empty windows render zeros/empty rows honestly, not errors."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)

    ps = ses.period_stats(period="all", workspace="")
    assert int(ps.get("sent") or 0) == 0
    assert int(ps.get("replied") or 0) == 0
    assert int(ps.get("bounced") or 0) == 0
    assert int(ps.get("opened") or 0) == 0
    assert int(ps.get("clicked") or 0) == 0

    trend = ses.analytics_trend(days=7, workspace="")
    assert len(trend["days"]) == 7
    assert all(d["sent"] == 0 and d["opened"] == 0 and d["replies"] == 0 and d["bounced"] == 0 for d in trend["days"])
    assert trend["totals"]["sent"] == 0
    assert trend["totals"]["open_rate"] == 0
    assert trend["totals"]["reply_rate"] == 0
    assert trend["totals"]["bounce_rate"] == 0
    assert trend["totals"]["positive_rate"] == 0

    res = ses.ses_analytics(period="all", workspace="")
    assert res["per_week"] == []
    # totals are zeroed
    assert int((res["totals"] or {}).get("sent") or 0) == 0


def test_workspace_scoped_counts_never_include_foreign_rows(tmp_path, monkeypatch):
    """Workspace-scoped counts never include foreign rows (synthetic two-workspace fixture)."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    now = datetime.utcnow()
    # ws1: 2 sent, 1 opened, 1 replied
    _insert_sent(conn, dot="W1A", sender_account_id=1, created_at=(now - timedelta(days=1)).isoformat(timespec="seconds") + "Z",
                 opened_at=(now - timedelta(days=1, hours=-1)).isoformat(timespec="seconds") + "Z",
                 replied_at=(now - timedelta(days=1, hours=-2)).isoformat(timespec="seconds") + "Z")
    _insert_sent(conn, dot="W1B", sender_account_id=1, created_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z")
    # ws2: 5 sent (should not leak)
    for i in range(5):
        _insert_sent(conn, dot=f"W2{i}", sender_account_id=2, created_at=(now - timedelta(days=1)).isoformat(timespec="seconds") + "Z",
                     opened_at=(now - timedelta(days=1, hours=-1)).isoformat(timespec="seconds") + "Z")
    # replies scoped by account_email
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at,account_email) VALUES('W1A','positive','y',?,'a@ws1.com')",
                 ((now - timedelta(days=1)).isoformat(timespec="seconds") + "Z",))
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at,account_email) VALUES('W2X','positive','y',?,'b@ws2.com')",
                 ((now - timedelta(days=1)).isoformat(timespec="seconds") + "Z",))
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)

    # analytics_trend workspace 1
    trend1 = ses.analytics_trend(days=7, workspace="1")
    assert sum(d["sent"] for d in trend1["days"]) == 2
    assert sum(d["opened"] for d in trend1["days"]) == 1
    assert sum(d["replies"] for d in trend1["days"]) == 1
    assert trend1["totals"]["sent"] == 2
    assert trend1["totals"]["positive"] == 1

    trend2 = ses.analytics_trend(days=7, workspace="2")
    assert sum(d["sent"] for d in trend2["days"]) == 5
    assert trend2["totals"]["sent"] == 5
    assert trend2["totals"]["positive"] == 1  # only ws2 reply

    # per_week via ses_analytics workspace 1
    a1 = ses.ses_analytics(period="all", workspace="1")
    assert int(a1["totals"]["sent"]) == 2
    assert sum(int(r["sent"]) for r in a1["per_week"]) == 2
    # workspace 2
    a2 = ses.ses_analytics(period="all", workspace="2")
    assert int(a2["totals"]["sent"]) == 5
    assert sum(int(r["sent"]) for r in a2["per_week"]) == 5


def test_zero_sent_denominators_no_divide_by_zero(tmp_path, monkeypatch):
    """Zero-sent windows never divide-by-zero; rates are 0."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)

    # period_stats on empty
    ps = ses.period_stats(period="today", workspace="")
    assert int(ps.get("sent") or 0) == 0
    # no exception; opened/clicked zero
    assert int(ps.get("opened") or 0) == 0

    # analytics_trend on empty
    trend = ses.analytics_trend(days=7, workspace="")
    assert trend["totals"]["open_rate"] == 0
    assert trend["totals"]["reply_rate"] == 0
    assert trend["totals"]["bounce_rate"] == 0
    assert trend["totals"]["positive_rate"] == 0

    # per_week: no rows => no rate computation blowup; also exercise via ses_analytics which computes rates
    res = ses.ses_analytics(period="all", workspace="")
    assert res["per_week"] == []

    # Now a window where sent exists but zero opened/replied should give 0.0 rates (not divide by zero)
    conn = _connect(db)
    _insert_sent(conn, dot="Z1", created_at=(datetime.utcnow() - timedelta(days=1)).isoformat(timespec="seconds") + "Z")
    conn.commit()
    conn.close()
    _patch_common(monkeypatch, db)
    res2 = ses.ses_analytics(period="all", workspace="")
    assert len(res2["per_week"]) >= 1
    wk = res2["per_week"][0]
    assert int(wk["sent"]) == 1
    assert float(wk["open_rate"]) == 0.0
    assert float(wk["reply_rate"]) == 0.0
