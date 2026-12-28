"""QWEN round-20: analytics aggregation conservation proofs (extends existing coverage).

Pins UNCOVERED actual behaviors in ses.ses_analytics:
- funnel stage counts never exceed sent counts across aggregate surfaces/filter combos
  (per_template/per_subject/per_domain_type/per_variant/per_identity/per_domain/per_day/per_week/per_step/per_hour/per_state + totals)
- weekly rollup sums exactly match daily rows for the overlapping window (per_day is last-14-days;
  per_week rows whose days fall within that window conserve)
- per-step attribution conserves opened/replied/bounced to totals (extends existing sent/replied-only coverage)

Synthetic only, no network.
"""
import sqlite3
from datetime import datetime, timedelta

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


def _patch_common(monkeypatch, db):
    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)


def _seed_accounts(conn):
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(2,'b@ws2.com',1,'ses',2)")


def _insert_sent(conn, *, dot, sender_account_id=1, template_id=1, step_order=1, created_at, recipient=None, subject="Subj", opened_at=None, replied_at=None, bounced_at=None, clicked_at=None, bot_open=0, bot_click=0, status="sent", body="hello", body_hash="h1"):
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,clicked_at,replied_at,bounced_at,bot_open,bot_click,step_order,body,body_hash)
           VALUES(?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?)""",
        (dot, template_id, sender_account_id, recipient or f"{dot.lower()}@corp.example.com", subject, status, created_at, opened_at, clicked_at, replied_at, bounced_at, bot_open, bot_click, step_order, body, body_hash),
    )


def _assert_funnel_bounds(rows, *, label):
    # every aggregate row: opened/replied/bounced/clicked (when present) must never exceed sent
    for r in rows:
        sent = int(r.get("sent") or 0)
        opened = int(r.get("opened") or 0)
        replied = int(r.get("replied") or 0)
        bounced = int(r.get("bounced") or 0)
        clicked = int(r.get("clicked") or 0)
        assert sent >= 0, (label, r)
        assert 0 <= opened <= sent, (label, "opened>sent", r)
        assert 0 <= replied <= sent, (label, "replied>sent", r)
        assert 0 <= bounced <= sent, (label, "bounced>sent", r)
        assert 0 <= clicked <= sent, (label, "clicked>sent", r)


def test_funnel_totals_never_exceed_sent_across_filter_combinations(tmp_path, monkeypatch):
    """No aggregate surface may report opened/replied/bounced/clicked above sent (any filter/workspace)."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    conn.execute("INSERT INTO templates(id,name) VALUES(1,'T1')")
    conn.execute("INSERT INTO templates(id,name) VALUES(2,'T2')")
    now = datetime.utcnow()
    rows = [
        # ws1 mix: human open, bot open, reply, bounce, click, gmail/corp, different steps/subjects/templates
        dict(dot="A1", sender_account_id=1, template_id=1, step_order=1, created_at=(now - timedelta(days=1)).isoformat(timespec="seconds") + "Z",
             recipient="a1@gmail.com", subject="S1", opened_at=(now - timedelta(days=1, hours=-1)).isoformat(timespec="seconds") + "Z",
             replied_at=(now - timedelta(days=1, hours=-2)).isoformat(timespec="seconds") + "Z", clicked_at=(now - timedelta(days=1, hours=-1)).isoformat(timespec="seconds") + "Z"),
        dict(dot="A2", sender_account_id=1, template_id=1, step_order=2, created_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z",
             recipient="a2@yahoo.com", subject="S1", opened_at=(now - timedelta(days=2, hours=-1)).isoformat(timespec="seconds") + "Z", bot_open=1),
        dict(dot="A3", sender_account_id=1, template_id=2, step_order=1, created_at=(now - timedelta(days=3)).isoformat(timespec="seconds") + "Z",
             recipient="a3@corp.com", subject="S2", bounced_at=(now - timedelta(days=3, hours=-1)).isoformat(timespec="seconds") + "Z"),
        dict(dot="A4", sender_account_id=1, template_id=2, step_order=3, created_at=(now - timedelta(days=10)).isoformat(timespec="seconds") + "Z",
             recipient="a4@outlook.com", subject="S2"),
        # ws2 rows (must not leak / must also be internally consistent)
        dict(dot="B1", sender_account_id=2, template_id=1, step_order=1, created_at=(now - timedelta(days=1)).isoformat(timespec="seconds") + "Z",
             recipient="b1@gmail.com", subject="S1", opened_at=(now - timedelta(days=1, hours=-1)).isoformat(timespec="seconds") + "Z"),
        dict(dot="B2", sender_account_id=2, template_id=2, step_order=2, created_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z",
             recipient="b2@corp.com", subject="S3", replied_at=(now - timedelta(days=2, hours=-2)).isoformat(timespec="seconds") + "Z"),
    ]
    for r in rows:
        _insert_sent(conn, **r)
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)

    for period in ("all", "last7", "last30"):
        for workspace in ("", "1", "2"):
            res = ses.ses_analytics(period=period, workspace=workspace)
            totals = res.get("totals") or {}
            _assert_funnel_bounds([totals], label=f"totals:{period}:{workspace}")
            for key in ("per_template", "per_subject", "per_domain_type", "per_variant", "per_identity", "per_domain", "per_day", "per_week", "per_step", "per_hour", "per_state"):
                _assert_funnel_bounds(res.get(key) or [], label=f"{key}:{period}:{workspace}")
            # Note: per_step is not period-filtered and excludes step_order>=90 by actual SQL,
            # while totals is period-filtered and does not exclude step>=90. So sums are not
            # asserted equal here across periods; see dedicated per-step conservation test.


def test_weekly_rollup_sums_match_daily_rows_for_overlapping_window(tmp_path, monkeypatch):
    """per_day is last-14-days; per_week is all-time (limit 8). For days in the overlap,
    sum(daily.sent/opened/replied/bounced) grouped by ISO-like week key == that week's rollup.
    """
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    conn.execute("INSERT INTO templates(id,name) VALUES(1,'T1')")
    now = datetime.utcnow()
    # place rows within last 12 days so they appear in per_day (14d window) and per_week
    fixtures = [
        # day 1
        (now - timedelta(days=1), False, False, False),
        (now - timedelta(days=1), True, False, False),
        # day 2
        (now - timedelta(days=2), True, True, False),
        # day 8 (different week bucket usually)
        (now - timedelta(days=8), False, False, True),
        (now - timedelta(days=8), False, True, False),
        # day 9
        (now - timedelta(days=9), True, False, False),
    ]
    for i, (dt, opened, replied, bounced) in enumerate(fixtures):
        ts = dt.isoformat(timespec="seconds") + "Z"
        _insert_sent(conn, dot=f"D{i}", template_id=1, step_order=1 + (i % 2), created_at=ts,
                     recipient=f"d{i}@corp.example.com", subject="S",
                     opened_at=(dt + timedelta(hours=1)).isoformat(timespec="seconds") + "Z" if opened else None,
                     replied_at=(dt + timedelta(hours=2)).isoformat(timespec="seconds") + "Z" if replied else None,
                     bounced_at=(dt + timedelta(hours=3)).isoformat(timespec="seconds") + "Z" if bounced else None)
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)
    res = ses.ses_analytics(period="all", workspace="")
    per_day = res["per_day"]
    per_week = {r["week"]: r for r in res["per_week"]}

    # recompute expected week rollup from the daily rows using same SQLite strftime key
    conn = _connect(db)
    # aggregate all per_day rows by week key
    from collections import defaultdict
    agg = defaultdict(lambda: {"sent": 0, "opened": 0, "replied": 0, "bounced": 0})
    for day_row in per_day:
        week_key = conn.execute("SELECT strftime('%Y-W%W', ?)", (day_row["day"],)).fetchone()[0]
        agg[week_key]["sent"] += int(day_row["sent"] or 0)
        agg[week_key]["opened"] += int(day_row["opened"] or 0)
        agg[week_key]["replied"] += int(day_row["replied"] or 0)
        agg[week_key]["bounced"] += int(day_row["bounced"] or 0)
    conn.close()

    assert agg, "expected daily rows in 14-day window"
    for week_key, sums in agg.items():
        assert week_key in per_week, f"week {week_key} present in daily rollup but missing from per_week"
        wk = per_week[week_key]
        assert int(wk["sent"]) == sums["sent"]
        assert int(wk["opened"]) == sums["opened"]
        assert int(wk["replied"]) == sums["replied"]
        assert int(wk["bounced"]) == sums["bounced"]
        # also rate denominator consistency
        assert float(wk["open_rate"]) == round(100.0 * sums["opened"] / sums["sent"], 1) if sums["sent"] else float(wk["open_rate"]) == 0.0


def test_per_step_attribution_sums_match_totals_for_all_counters(tmp_path, monkeypatch):
    """Extends step-attribution coverage: opened/replied/bounced sums across per_step equal totals (same window)."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_accounts(conn)
    conn.execute("INSERT INTO templates(id,name) VALUES(1,'T1')")
    now = datetime.utcnow()
    rows = [
        # step 1: 2 sent, 1 opened (human), 1 replied, 0 bounced
        dict(dot="S1a", step_order=1, created_at=(now - timedelta(days=5)).isoformat(timespec="seconds") + "Z", opened_at=(now - timedelta(days=5, hours=-1)).isoformat(timespec="seconds") + "Z", replied_at=(now - timedelta(days=4)).isoformat(timespec="seconds") + "Z"),
        dict(dot="S1b", step_order=1, created_at=(now - timedelta(days=4)).isoformat(timespec="seconds") + "Z"),
        # step 2: 1 sent, 0 human opened (bot), 0 replied, 1 bounced
        dict(dot="S2a", step_order=2, created_at=(now - timedelta(days=3)).isoformat(timespec="seconds") + "Z", opened_at=(now - timedelta(days=3, hours=-1)).isoformat(timespec="seconds") + "Z", bot_open=1, bounced_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z"),
        # step 0/manual: 1 sent, 1 opened, 0 replied, 0 bounced
        dict(dot="S0a", step_order=0, created_at=(now - timedelta(days=2)).isoformat(timespec="seconds") + "Z", opened_at=(now - timedelta(days=2, hours=-1)).isoformat(timespec="seconds") + "Z"),
    ]
    for r in rows:
        _insert_sent(conn, sender_account_id=1, template_id=1, **r)
    conn.commit()
    conn.close()

    _patch_common(monkeypatch, db)
    res = ses.ses_analytics(period="all", workspace="")
    per_step = res["per_step"]
    totals = res["totals"]

    assert sum(int(r["sent"]) for r in per_step) == int(totals["sent"]) == 4
    assert sum(int(r["opened"]) for r in per_step) == int(totals["opened"]) == 2  # bot excluded
    assert sum(int(r["replied"]) for r in per_step) == int(totals["replied"]) == 1
    assert sum(int(r["bounced"]) for r in per_step) == int(totals["bounced"]) == 1
    # per-step counts also never exceed sent (local invariant)
    _assert_funnel_bounds(per_step, label="per_step")
    _assert_funnel_bounds([totals], label="totals")
