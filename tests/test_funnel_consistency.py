"""QWEN-056: reply-rate and engagement funnel consistency tests.

Verifies (synthetic, no network):
- funnel stage counts are monotonic non-increasing where implied (opened/clicked/replied cannot exceed sent; bot-filtered opens <= total opens)
- reply attribution window correct: replies counted by replies.created_at window (not stray old reply), scoped by workspace account_email
- stage denominators documented and consistent (rates use sent as denominator)
- bot-filtered variants consistent with unfiltered (human_opened <= opened_msgs)
"""
import sqlite3
from datetime import datetime, timedelta, timezone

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


def _run(db, monkeypatch, period="all", workspace=""):
    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: None)
    monkeypatch.setattr(ses, "legacy_workspace_view", lambda ws: True)
    return ses.ses_analytics(period=period, workspace=workspace)


def test_funnel_monotonic_and_denominators_consistent(tmp_path, monkeypatch):
    """Stage counts must be <= sent (cannot open/click/reply more messages than were sent).
    Rates use sent as denominator (documented/consistent). Bot-filtered opens <= all opens.
    """
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO templates(id,name) VALUES(1,'T')")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")
    # 10 sent total
    for i in range(10):
        conn.execute(
            """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,clicked_at,replied_at,bounced_at,bot_open,bot_click,step_order)
               VALUES(?,?,1,?,'S','sent','2026-12-01T08:00:00Z',?,?,?,?,?,?,?,1)""",
            (
                f"D{i}", 1, f"d{i}@x.com",
                "2026-12-01T09:00:00Z" if i < 6 else None,   # 6 opened rows (incl 2 bot)
                1 if i < 6 else 0,
                "2026-12-01T10:00:00Z" if i < 2 else None,   # 2 clicked
                "2026-12-01T11:00:00Z" if i < 1 else None,   # 1 replied
                "2026-12-01T07:00:00Z" if i == 9 else None,  # 1 bounced
                1 if i in (4, 5) else 0,                      # 2 of opens are bot
                0,
            ),
        )
    conn.commit()
    conn.close()

    res = _run(db, monkeypatch)
    totals = res["totals"]
    sent = int(totals["sent"] or 0)
    opened_human = int(totals["opened"] or 0)      # human-opened rows (bot_open=0)
    clicked = int(totals["clicked"] or 0)
    replied = int(totals["replied"] or 0)
    bounced = int(totals["bounced"] or 0)

    assert sent == 10
    # monotonic constraints (stage counts cannot exceed sent)
    assert 0 <= opened_human <= sent
    assert 0 <= clicked <= sent
    assert 0 <= replied <= sent
    assert 0 <= bounced <= sent
    # bot-filtered variant consistent with unfiltered: human opens (4) <= all opened rows (6)
    conn = _connect(db)
    all_opened_rows = conn.execute("SELECT count(*) FROM sent_messages WHERE status='sent' AND opened_at IS NOT NULL").fetchone()[0]
    conn.close()
    assert opened_human <= int(all_opened_rows)
    assert opened_human == 4
    assert all_opened_rows == 6

    # denominator consistency: per_template rates use sent as denominator
    t = res["per_template"][0]
    assert t["sent"] == sent
    assert t["open_rate"] == round(100.0 * opened_human / sent, 1)
    assert t["reply_rate"] == round(100.0 * replied / sent, 1)
    assert t["click_rate"] == round(100.0 * clicked / sent, 1)
    assert t["bounce_rate"] == round(100.0 * bounced / sent, 1)


def test_reply_attribution_window_and_workspace_scope(tmp_path, monkeypatch):
    """Replies counted in funnel use replies.created_at window and workspace account_email scope.
    Old reply (outside window) must not count. Other-workspace reply must not count.
    """
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO templates(id,name) VALUES(1,'T')")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(2,'b@ws2.com',1,'ses',2)")
    # Use recent timestamps (within last7 window relative to real today) so period filter is meaningful.
    recent = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = "2025-01-01T09:00:00Z"  # outside last7 window
    # sent messages in window
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,step_order)
           VALUES('D1',1,1,'d1@x.com','S','sent',?,1)""", (recent,)
    )
    conn.execute(
        """INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,step_order)
           VALUES('D2',1,2,'d2@x.com','S','sent',?,1)""", (recent,)
    )
    # reply in window, ws1 mailbox -> should count for ws1
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at,account_email) VALUES('D1','positive','yes',?,'a@ws1.com')", (recent,))
    # reply outside window (old) -> must NOT count
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at,account_email) VALUES('D1','positive','old',?,'a@ws1.com')", (old,))
    # reply in window but other workspace mailbox -> must NOT count for ws1
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at,account_email) VALUES('D2','positive','other',?,'b@ws2.com')", (recent,))
    conn.commit()
    conn.close()

    res = _run(db, monkeypatch, period="last7", workspace="1")
    funnel = res["funnel"]
    # workspace 1 sees only its own in-window reply (ws2 excluded by scope, old excluded by window)
    assert funnel["positive"] == 1
    assert funnel["negative"] == 0
    assert funnel["step1_sent"] == 1
    # total replies for ws1 scope = 1 (only the in-window ws1 reply)
    assert funnel["replies"] == 1

    # workspace 2 sees only its own reply
    res2 = _run(db, monkeypatch, period="last7", workspace="2")
    assert res2["funnel"]["replies"] == 1
    assert res2["funnel"]["positive"] == 1
    assert res2["funnel"]["step1_sent"] == 1


def test_bot_filtered_open_rates_consistent_across_aggregates(tmp_path, monkeypatch):
    """Per-template/per-step/per_day totals must agree on human-open filtering."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO templates(id,name) VALUES(1,'T')")
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")
    # 4 sent same day: 1 human open, 1 bot open, 2 none
    conn.execute("""INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,bot_open,step_order)
        VALUES('A',1,1,'a@x.com','S','sent','2026-12-20T08:00:00Z','2026-12-20T09:00:00Z',1,0,1)""")
    conn.execute("""INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,bot_open,step_order)
        VALUES('B',1,1,'b@x.com','S','sent','2026-12-20T08:00:00Z','2026-12-20T09:00:00Z',3,1,1)""")
    conn.execute("""INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,bot_open,step_order)
        VALUES('C',1,1,'c@x.com','S','sent','2026-12-20T08:00:00Z',NULL,0,0,1)""")
    conn.execute("""INSERT INTO sent_messages(dot_number,template_id,sender_account_id,recipient,subject,status,created_at,opened_at,open_count,bot_open,step_order)
        VALUES('D',1,1,'d@x.com','S','sent','2026-12-20T08:00:00Z',NULL,0,0,1)""")
    conn.commit()
    conn.close()

    res = _run(db, monkeypatch)
    t = res["per_template"][0]
    step = [r for r in res["per_step"] if int(r["step_order"]) == 1][0]
    day = [r for r in res["per_day"] if r["day"] == "2026-12-20"][0]

    for agg in (t, step, day):
        assert int(agg["sent"]) == 4
        assert int(agg["opened"]) == 1  # human only
    # rates exposed on template/step (documented denominators); per_day carries counts
    assert float(t["open_rate"]) == 25.0
    assert float(step["open_rate"]) == 25.0
    # totals also consistent
    assert int(res["totals"]["sent"]) == 4
    assert int(res["totals"]["opened"]) == 1
