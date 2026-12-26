"""QWEN-051: campaign drill-down analytics correctness tests.

Verifies per-campaign analytics attribution as exposed by list_campaigns():
- sends/replies attribute to correct campaign (via outreach_leads.campaign_id join)
- shared dot_numbers in sent_messages/replies do not leak across campaigns
- cross-campaign sums never double-count
- workspace scoping respected (non-legacy workspace sees empty/zeroed view)
- step-level send breakdown consistent with campaign totals

Synthetic fixtures, no network.
"""
import sqlite3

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
        CREATE TABLE campaigns(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT, objective TEXT, statuses_include TEXT, statuses_exclude TEXT,
            min_fit TEXT, sequence_id INTEGER, enrollment_limit INTEGER, send_schedule TEXT,
            owner TEXT, active INTEGER DEFAULT 0, version INTEGER DEFAULT 1,
            created_at TEXT, updated_at TEXT, stop_conditions TEXT
        );
        CREATE TABLE outreach_leads(
            dot_number TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'queued',
            campaign_id INTEGER,
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE sent_messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT NOT NULL,
            template_id INTEGER,
            sequence_id INTEGER,
            step_order INTEGER,
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            provider_message_id TEXT NOT NULL DEFAULT '',
            tracking_token TEXT NOT NULL DEFAULT '',
            opened_at TEXT,
            open_count INTEGER NOT NULL DEFAULT 0,
            last_opened_at TEXT,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            replied_at TEXT,
            bounced_at TEXT,
            bot_open INTEGER DEFAULT 0,
            bot_click INTEGER DEFAULT 0,
            sender_account_id INTEGER,
            campaign_id INTEGER
        );
        CREATE TABLE replies(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            classification TEXT,
            body TEXT,
            created_at TEXT,
            account_email TEXT
        );
        CREATE TABLE campaign_workspace_link(
            campaign_id INTEGER,
            workspace_id INTEGER,
            lifecycle TEXT,
            sending_enabled INTEGER DEFAULT 0,
            auto_enroll_enabled INTEGER DEFAULT 0,
            purpose TEXT,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, sender_email TEXT, enabled INTEGER DEFAULT 1, provider TEXT, workspace_id INTEGER);
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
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


def _run(db, monkeypatch, workspace=""):
    monkeypatch.setattr(ses, "connect", lambda: _connect(db))
    monkeypatch.setattr(ses, "ensure_campaigns_schema", lambda c: None)
    # keep real legacy_workspace_view
    return ses.list_campaigns(workspace=workspace)


def test_per_campaign_attribution_and_no_cross_campaign_leak(tmp_path, monkeypatch):
    """Sends/replies attribute to the correct campaign. A dot_number whose messages
    exist but whose lead belongs to campaign A must NOT be counted for campaign B.
    """
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(1,'Camp A',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(2,'Camp B',1,'2026-01-01','2026-01-01')")
    # leads: D1,D2 belong to camp 1; D3 belongs to camp 2
    conn.execute("INSERT INTO outreach_leads(dot_number,status,campaign_id,created_at,updated_at) VALUES('D1','active',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,campaign_id,created_at,updated_at) VALUES('D2','contacted',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,campaign_id,created_at,updated_at) VALUES('D3','active',2,'2026-01-01','2026-01-01')")

    # sent messages: D1 has 2 sent, D2 has 1 sent, D3 has 3 sent
    for i in range(2):
        conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D1','d1@x.com','sent','2026-12-01T00:00:00Z',?)", (i+1,))
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D2','d2@x.com','sent','2026-12-01T00:00:00Z',1)")
    for i in range(3):
        conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D3','d3@x.com','sent','2026-12-01T00:00:00Z',?)", (i+1,))
    # a non-sent message for D1 must not count
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D1','d1@x.com','failed','2026-12-01T00:00:00Z',1)")
    # a sent message for an UNKNOWN dot (no outreach_lead) must not count for either campaign
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D9','d9@x.com','sent','2026-12-01T00:00:00Z',1)")

    # replies: D1 has 1, D3 has 2; D9 reply exists but no lead mapping
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at) VALUES('D1','positive','hi','2026-12-02')")
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at) VALUES('D3','positive','hi','2026-12-02')")
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at) VALUES('D3','negative','no','2026-12-02')")
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at) VALUES('D9','positive','hi','2026-12-02')")
    conn.commit()
    conn.close()

    res = _run(db, monkeypatch, workspace="")
    rows = {r["id"]: r for r in res["rows"]}

    # Camp A: members D1,D2 = 2; signed D1 active => 1 signed? status active counts as signed in query
    assert rows[1]["members"] == 2
    # signed = status in ('signed','active'): D1 is active => 1
    assert rows[1]["signed"] == 1
    assert rows[1]["sent"] == 3  # D1:2 + D2:1
    assert rows[1]["replies"] == 1  # D1 only

    # Camp B: D3 only
    assert rows[2]["members"] == 1
    assert rows[2]["signed"] == 1  # D3 active
    assert rows[2]["sent"] == 3
    assert rows[2]["replies"] == 2

    # Cross-campaign sums must not double-count (each message belongs to one lead -> one campaign)
    total_sent = sum(r["sent"] for r in rows.values())
    total_replies = sum(r["replies"] for r in rows.values())
    # actual sent messages that map to a campaign lead: D1(2)+D2(1)+D3(3)=6 (excludes failed D1 and unmapped D9)
    assert total_sent == 6
    # replies mapped to campaign leads: D1(1)+D3(2)=3 (excludes D9)
    assert total_replies == 3


def test_shared_dot_number_messages_not_double_counted_across_campaigns(tmp_path, monkeypatch):
    """A dot_number that has sent_messages rows cannot belong to two campaigns at once
    (outreach_leads PK = dot_number). Therefore the same dot's messages must attribute to
    exactly its current campaign and never be double-counted across campaign totals.
    """
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(1,'Camp A',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(2,'Camp B',1,'2026-01-01','2026-01-01')")
    # Dot D1 belongs to campaign 1 only (PK constraint enforces single campaign).
    conn.execute("INSERT INTO outreach_leads(dot_number,status,campaign_id,created_at,updated_at) VALUES('D1','active',1,'2026-01-01','2026-01-01')")
    # D1 has messages (some conceptually "from" different sequences/steps) - all map via lead to camp 1.
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order,sequence_id) VALUES('D1','d1@x.com','sent','2026-12-01T00:00:00Z',1,10)")
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order,sequence_id) VALUES('D1','d1@x.com','sent','2026-12-02T00:00:00Z',2,10)")
    conn.execute("INSERT INTO replies(dot_number,classification,body,created_at) VALUES('D1','positive','hi','2026-12-03')")
    conn.commit()
    conn.close()

    res = _run(db, monkeypatch)
    rows = {r["id"]: r for r in res["rows"]}
    assert rows[1]["sent"] == 2
    assert rows[1]["replies"] == 1
    assert rows[2]["sent"] == 0
    assert rows[2]["replies"] == 0
    assert rows[2]["members"] == 0
    # no double-count
    assert sum(r["sent"] for r in rows.values()) == 2
    assert sum(r["replies"] for r in rows.values()) == 1


def test_step_level_breakdown_consistent_with_campaign_totals(tmp_path, monkeypatch):
    """Per-step sent counts for a campaign's dots must sum to the campaign sent total."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(1,'Camp A',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,campaign_id,created_at,updated_at) VALUES('D1','active',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,campaign_id,created_at,updated_at) VALUES('D2','active',1,'2026-01-01','2026-01-01')")
    # step 1: 2 sends, step 2: 1 send, step 3: 1 send = 4 total
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D1','d1@x.com','sent','2026-12-01',1)")
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D2','d2@x.com','sent','2026-12-01',1)")
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D1','d1@x.com','sent','2026-12-02',2)")
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D2','d2@x.com','sent','2026-12-03',3)")
    # failed not counted
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D1','d1@x.com','failed','2026-12-03',3)")
    conn.commit()
    conn.close()

    # campaign total from endpoint
    res = _run(db, monkeypatch)
    camp = {r["id"]: r for r in res["rows"]}[1]
    assert camp["sent"] == 4

    # step breakdown computed independently from same source of truth (sent_messages joined to campaign lead)
    conn = _connect(db)
    step_rows = conn.execute(
        """
        SELECT coalesce(sm.step_order,0) step_order, count(*) sent
        FROM sent_messages sm
        JOIN outreach_leads ol ON ol.dot_number = sm.dot_number
        WHERE ol.campaign_id=? AND sm.status='sent'
        GROUP BY coalesce(sm.step_order,0)
        ORDER BY step_order
        """,
        (1,),
    ).fetchall()
    conn.close()
    breakdown = {int(r["step_order"]): int(r["sent"]) for r in step_rows}
    assert breakdown == {1: 2, 2: 1, 3: 1}
    assert sum(breakdown.values()) == camp["sent"]


def test_workspace_scoping_respected_for_campaign_list(tmp_path, monkeypatch):
    """Non-legacy workspace view returns empty campaigns (no cross-workspace leakage)."""
    db = _db(tmp_path, monkeypatch)
    conn = _connect(db)
    conn.execute("INSERT INTO campaigns(id,name,active,created_at,updated_at) VALUES(1,'Camp A',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,campaign_id,created_at,updated_at) VALUES('D1','active',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,status,created_at,step_order) VALUES('D1','d1@x.com','sent','2026-12-01',1)")
    conn.commit()
    conn.close()

    # legacy/aggregate workspace sees data
    res_all = _run(db, monkeypatch, workspace="")
    assert len(res_all["rows"]) == 1
    assert res_all["rows"][0]["sent"] == 1

    # non-legacy workspace must not see campaign analytics
    res_ws2 = _run(db, monkeypatch, workspace="2")
    assert res_ws2["campaigns"] == []
    assert res_ws2.get("workspace_empty") is True
