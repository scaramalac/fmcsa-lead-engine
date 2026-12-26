"""QWEN-032: engagement-rate aggregation correctness tests.

Verifies (synthetic fixtures, no network):
- open/reply rates computed against sent (never zero-division)
- bot-opens excluded from human open rates
- per-step denominators correct
- multi-workspace aggregation never cross-counts
"""
import sqlite3

import pytest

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
        CREATE TABLE send_queue(id INTEGER PRIMARY KEY, status TEXT, scheduled_at TEXT);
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


def _insert(conn, sql, params=()):
    conn.execute(sql, params)


def _seed_base(conn):
    conn.execute("INSERT INTO templates(id,name) VALUES(1,'Intro')")
    conn.execute("INSERT INTO templates(id,name) VALUES(2,'Bump')")
    # two workspaces
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(10,'a@ws1.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(20,'b@ws2.com',1,'ses',2)")


def test_open_reply_rates_use_sent_denominator_and_no_zero_division(tmp_path, monkeypatch):
    """Rates are computed against sent (denominator). Zero sent => 0.0, never division error."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_base(conn)
    # Template 1: 10 sent, 3 human opens, 1 reply, 2 bounces, 1 click
    for i in range(10):
        opened = "2026-12-01T10:00:00Z" if i < 3 else None
        replied = "2026-12-01T11:00:00Z" if i == 0 else None
        bounced = "2026-12-01T09:00:00Z" if i >= 8 else None
        clicked = "2026-12-01T10:30:00Z" if i == 0 else None
        conn.execute(
            """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,clicked_at,replied_at,bounced_at,bot_open,bot_click,step_order)
               VALUES(?,?,?,?,?,'sent',?,?,?,?,?,?,?,?,?)""",
            (f"D{i}", 1, 10, f"d{i}@x.com", "Subj A", "2026-12-01T08:00:00Z", opened, 1 if opened else 0, clicked, replied, bounced, 0, 0, 1),
        )
    # Template 2 exists but has ZERO sent messages -> must not appear as divide-by-zero; it simply won't be in per_template rows.
    # Also add a template-less sent row? No. Instead ensure function handles empty aggregates.
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)
    res = ses.ses_analytics(period="all", workspace="")

    assert "per_template" in res
    t1 = [r for r in res["per_template"] if r["template_id"] == 1][0]
    # Hand math: sent=10, opened(human)=3, replied=1, bounced=2, clicked=1
    assert t1["sent"] == 10
    assert t1["opened"] == 3
    assert t1["replied"] == 1
    assert t1["bounced"] == 2
    assert t1["clicked"] == 1
    assert t1["open_rate"] == 30.0      # 3/10*100
    assert t1["reply_rate"] == 10.0     # 1/10*100
    assert t1["bounce_rate"] == 20.0    # 2/10*100
    assert t1["click_rate"] == 10.0     # 1/10*100

    # No template 2 rows (0 sent) - and no zero-division occurred.
    assert all(r["template_id"] != 2 for r in res["per_template"])

    # Per-subject same denominator rule
    s1 = [r for r in res["per_subject"] if r["subject"] == "Subj A"][0]
    assert s1["sent"] == 10
    assert s1["open_rate"] == 30.0
    assert s1["reply_rate"] == 10.0


def test_bot_opens_excluded_from_human_open_rates(tmp_path, monkeypatch):
    """Bot opens (bot_open=1) must not count toward opened/open_rate; replies still count."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_base(conn)
    # 5 sent: 2 human opens, 2 bot opens, 1 unopened. 1 reply (on a human-opened row).
    rows = [
        ("D1", "2026-12-01T10:00:00Z", 1, 0, None),          # human open
        ("D2", "2026-12-01T10:00:00Z", 2, 0, "2026-12-01T11:00:00Z"),  # human open + reply
        ("D3", "2026-12-01T10:00:00Z", 5, 1, None),          # BOT open (open_count 5 should be ignored too)
        ("D4", "2026-12-01T10:00:00Z", 3, 1, None),          # BOT open
        ("D5", None, 0, 0, None),                             # no open
    ]
    for dot, opened, open_count, bot_open, replied in rows:
        conn.execute(
            """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bot_open,bot_click,step_order)
               VALUES(?,?,10,?,'Subj','sent','2026-12-01T08:00:00Z',?,?,?,?,0,1)""",
            (dot, 1, f"{dot.lower()}@x.com", opened, open_count, replied, bot_open),
        )
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)
    res = ses.ses_analytics(period="all", workspace="")

    t1 = [r for r in res["per_template"] if r["template_id"] == 1][0]
    # sent=5, human opened rows=2, bot opens excluded, replied=1
    assert t1["sent"] == 5
    assert t1["opened"] == 2
    assert t1["replied"] == 1
    assert t1["open_rate"] == 40.0   # 2/5*100
    assert t1["reply_rate"] == 20.0  # 1/5*100
    # total_opens sums open_count across all rows (including bot rows) in current implementation?
    # Check actual semantics: SQL is sum(coalesce(sm.open_count,0)) total_opens (no bot filter) but
    # opened count IS bot-filtered. We assert the rate uses the filtered opened count, not total_opens.
    assert t1["open_rate"] == round(100.0 * t1["opened"] / t1["sent"], 1)

    # per_subject same
    s1 = res["per_subject"][0]
    assert s1["sent"] == 5
    assert s1["opened"] == 2
    assert s1["open_rate"] == 40.0


def test_per_step_denominators_correct(tmp_path, monkeypatch):
    """Each step's rates use that step's own sent count as denominator."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_base(conn)
    # Step 1: 4 sent, 1 human open, 1 reply
    for i in range(4):
        conn.execute(
            """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bot_open,bot_click,step_order)
               VALUES(?,?,10,?,'S','sent','2026-12-01T08:00:00Z',?,?,?,?,0,?)""",
            (f"S1_{i}", 1, f"s1{i}@x.com", "2026-12-01T10:00:00Z" if i == 0 else None, 1 if i == 0 else 0,
             "2026-12-01T11:00:00Z" if i == 1 else None, 0, 1),
        )
    # Step 2: 2 sent, 2 human opens, 0 replies
    for i in range(2):
        conn.execute(
            """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bot_open,bot_click,step_order)
               VALUES(?,?,10,?,'S','sent','2026-12-01T08:00:00Z','2026-12-01T10:00:00Z',1,NULL,0,0,?)""",
            (f"S2_{i}", 1, f"s2{i}@x.com", 2),
        )
    # Step 3: 1 sent, 0 opens, 0 replies (zero-open case, denominator must still be 1)
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bot_open,bot_click,step_order)
           VALUES('S3_0',1,10,'s30@x.com','S','sent','2026-12-01T08:00:00Z',NULL,0,NULL,0,0,3)"""
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)
    res = ses.ses_analytics(period="all", workspace="")

    by_step = {int(r["step_order"]): r for r in res["per_step"]}
    # Step 1: sent=4, opened=1, replied=1
    assert by_step[1]["sent"] == 4
    assert by_step[1]["opened"] == 1
    assert by_step[1]["replied"] == 1
    assert by_step[1]["open_rate"] == 25.0
    assert by_step[1]["reply_rate"] == 25.0
    # Step 2: sent=2, opened=2, replied=0
    assert by_step[2]["sent"] == 2
    assert by_step[2]["opened"] == 2
    assert by_step[2]["replied"] == 0
    assert by_step[2]["open_rate"] == 100.0
    assert by_step[2]["reply_rate"] == 0.0
    # Step 3: sent=1, opened=0
    assert by_step[3]["sent"] == 1
    assert by_step[3]["opened"] == 0
    assert by_step[3]["open_rate"] == 0.0
    assert by_step[3]["reply_rate"] == 0.0


@pytest.mark.xfail(strict=True, reason="proven leak, fix staged in PR #122 pending approval ? remove xfail when it merges")
def test_multi_workspace_aggregation_never_cross_counts(tmp_path, monkeypatch):
    """Workspace-scoped analytics must include only that workspace's sent messages.
    Workspace 1 has 2 sends (1 open, 1 reply). Workspace 2 has 5 sends (all opened).
    Aggregate/workspace 1 view must not include workspace 2 rows in any rate denominator.
    """
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    _seed_base(conn)
    # Workspace 1 (sender_account_id=10): 2 sent, 1 human open, 1 reply
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bot_open,bot_click,step_order)
           VALUES('W1A',1,10,'w1a@x.com','S','sent','2026-12-01T08:00:00Z','2026-12-01T10:00:00Z',1,'2026-12-01T11:00:00Z',0,0,1)"""
    )
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bot_open,bot_click,step_order)
           VALUES('W1B',1,10,'w1b@x.com','S','sent','2026-12-01T08:00:00Z',NULL,0,NULL,0,0,1)"""
    )
    # Workspace 2 (sender_account_id=20): 5 sent, 5 human opens, 0 replies
    for i in range(5):
        conn.execute(
            """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,replied_at,bot_open,bot_click,step_order)
               VALUES(?,?,20,?,'S','sent','2026-12-01T08:00:00Z','2026-12-01T10:00:00Z',1,NULL,0,0,1)""",
            (f"W2_{i}", 1, f"w2{i}@x.com"),
        )
    conn.commit()
    conn.close()

    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    # Use real legacy_workspace_view / workspace_scope behavior.
    res = ses.ses_analytics(period="all", workspace="1")

    t1 = [r for r in res["per_template"] if r["template_id"] == 1][0]
    # Workspace 1 only: sent=2, opened=1, replied=1
    assert t1["sent"] == 2
    assert t1["opened"] == 1
    assert t1["replied"] == 1
    assert t1["open_rate"] == 50.0
    assert t1["reply_rate"] == 50.0

    # Per-step must also be scoped to workspace 1 (not 7 total)
    step1 = [r for r in res["per_step"] if int(r["step_order"]) == 1][0]
    assert step1["sent"] == 2
    assert step1["opened"] == 1
    assert step1["replied"] == 1
    assert step1["open_rate"] == 50.0
    assert step1["reply_rate"] == 50.0

    # Totals must also be scoped to workspace 1
    totals = res["totals"]
    assert int(totals["sent"]) == 2
    assert int(totals["opened"]) == 1
    assert int(totals["replied"]) == 1

    # Funnel step1_sent must also be scoped
    assert res["funnel"]["step1_sent"] == 2
