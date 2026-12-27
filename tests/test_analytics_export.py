"""QWEN-061: analytics export correctness tests.

Covers export/csv surfaces:
- /api/outreach/export.csv (outreach.export_outreach)
- /api/ses/warm-leads.csv (ses.warm_leads_csv)

Verifies: rows match underlying source data exactly (no export-time recompute drift),
filters preserved, date formats consistent, formula-injection escaping.
Workspace scoping: export_outreach has no workspace param (global queue export by design).
warm_leads_csv accepts workspace arg but underlying query does NOT apply it (drift vs warm_leads JSON).
Synthetic, no network.
"""
import csv
import io
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import outreach, ses


def _outreach_db(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    fmcsa = tmp_path / "fmcsa.db"
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fmcsa, raising=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE outreach_leads (
            dot_number TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'queued',
            assigned_campaign TEXT NOT NULL DEFAULT 'default',
            notes TEXT NOT NULL DEFAULT '',
            next_follow_up TEXT,
            last_contacted_at TEXT,
            sequence_id INTEGER,
            current_step INTEGER NOT NULL DEFAULT 0,
            campaign_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE outreach_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT, event_type TEXT, channel TEXT, notes TEXT, created_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()

    fconn = sqlite3.connect(fmcsa)
    fconn.executescript(
        """
        CREATE TABLE leads (
            dot_number TEXT PRIMARY KEY,
            email_address TEXT, phone TEXT, cell_phone TEXT, company_officer TEXT,
            legal_name TEXT, dba_name TEXT, docket_number TEXT, power_units TEXT,
            phy_city TEXT, phy_state TEXT, qualifying_date TEXT
        );
        """
    )
    fconn.commit()
    fconn.close()
    return db, fmcsa


def _seed_fmcsa(fmcsa, rows):
    c = sqlite3.connect(fmcsa)
    for r in rows:
        c.execute(
            """INSERT OR REPLACE INTO leads(dot_number,email_address,phone,cell_phone,company_officer,legal_name,dba_name,docket_number,power_units,phy_city,phy_state,qualifying_date)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            r,
        )
    c.commit()
    c.close()


def _seed_outreach(db, rows):
    c = sqlite3.connect(db)
    for r in rows:
        c.execute(
            """INSERT OR REPLACE INTO outreach_leads(dot_number,status,assigned_campaign,notes,next_follow_up,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)""",
            r,
        )
    c.commit()
    c.close()


def _client_outreach(db, fmcsa, monkeypatch):
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db, raising=False)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fmcsa, raising=False)
    app = FastAPI()
    app.include_router(outreach.router)
    return TestClient(app)


def test_outreach_export_rows_match_underlying_query_and_filters(tmp_path, monkeypatch):
    """Export rows must match the same source query (no recompute/drift) and respect filters."""
    db, fmcsa = _outreach_db(tmp_path, monkeypatch)
    _seed_fmcsa(fmcsa, [
        ("111", "a@example.com", "5551111", "5551112", "Alice", "Alpha LLC", "", "MC1", "2", "Dallas", "TX", "2026-01-15"),
        ("222", "b@example.com", "5552222", "", "Bob", "Beta LLC", "Beta DBA", "MC2", "1", "Miami", "FL", "2026-02-20"),
        ("333", "=HYPERLINK(\"x\")", "5553333", "", "Cara", "Gamma LLC", "", "MC3", "3", "Denver", "CO", "2026-03-10"),
    ])
    _seed_outreach(db, [
        ("111", "queued", "spring", "note1", "2026-12-30", "2026-01-01T00:00:00Z", "2026-12-01T10:00:00Z"),
        ("222", "contacted", "spring", "note2", "2026-12-29", "2026-01-01T00:00:00Z", "2026-12-02T10:00:00Z"),
        ("333", "queued", "other", "note3", "", "2026-01-01T00:00:00Z", "2026-12-03T10:00:00Z"),
    ])

    client = _client_outreach(db, fmcsa, monkeypatch)

    # Filter: status=queued only
    resp = client.get("/api/outreach/export.csv", params={"status": "queued"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    # expected from same underlying logic: queued leads joined to fmcsa leads, ordered by updated_at DESC
    assert [r["dot_number"] for r in rows] == ["333", "111"]  # 2026-12-03, 2026-12-01
    assert len(rows) == 2
    # field values match source
    r111 = [r for r in rows if r["dot_number"] == "111"][0]
    assert r111["email_address"] == "a@example.com"
    assert r111["legal_name"] == "Alpha LLC"
    assert r111["phy_state"] == "TX"
    assert r111["status"] == "queued"
    assert r111["assigned_campaign"] == "spring"
    assert r111["next_follow_up"] == "2026-12-30"
    # date format preserved as stored (ISO string)
    assert r111["qualifying_date"] == "2026-01-15"

    # formula injection escaped
    r333 = [r for r in rows if r["dot_number"] == "333"][0]
    assert r333["email_address"].startswith("'=")

    # Filter: campaign
    resp2 = client.get("/api/outreach/export.csv", params={"status": "all", "campaign": "spring"})
    rows2 = list(csv.DictReader(io.StringIO(resp2.text)))
    assert sorted([r["dot_number"] for r in rows2]) == ["111", "222"]


def test_outreach_export_large_result_cap_is_honest(tmp_path, monkeypatch):
    """Export has a hard LIMIT 50000 and no pagination params; it returns all rows up to cap."""
    db, fmcsa = _outreach_db(tmp_path, monkeypatch)
    # 3 rows, all queued
    frows = []
    orows = []
    for i in range(3):
        dot = str(100 + i)
        frows.append((dot, f"u{i}@ex.com", "555", "", "O", f"Co{i}", "", "", "1", "X", "TX", "2026-01-01"))
        orows.append((dot, "queued", "c", "", "", "2026-01-01T00:00:00Z", f"2026-12-0{i+1}T00:00:00Z"))
    _seed_fmcsa(fmcsa, frows)
    _seed_outreach(db, orows)
    client = _client_outreach(db, fmcsa, monkeypatch)
    resp = client.get("/api/outreach/export.csv", params={"status": "queued"})
    assert resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    # all 3 returned, ordered by updated_at DESC
    assert [r["dot_number"] for r in rows] == ["102", "101", "100"]
    # no pagination fields in CSV/API - honest cap only (documented by limit in source)


def _ses_export_db(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    fmcsa = tmp_path / "fmcsa.db"
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fmcsa, raising=False)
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
            last_opened_at TEXT,
            clicked_at TEXT,
            replied_at TEXT,
            bounced_at TEXT,
            complained_at TEXT,
            bot_open INTEGER DEFAULT 0,
            bot_click INTEGER DEFAULT 0,
            step_order INTEGER DEFAULT 1
        );
        CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT);
        CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, created_at TEXT);
        CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, sender_email TEXT, enabled INTEGER DEFAULT 1, provider TEXT, workspace_id INTEGER);
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        """
    )
    conn.commit()
    conn.close()
    fconn = sqlite3.connect(fmcsa)
    fconn.executescript(
        """
        CREATE TABLE leads(
            dot_number TEXT PRIMARY KEY,
            legal_name TEXT, company_officer TEXT, phone TEXT, cell_phone TEXT,
            email_address TEXT, phy_state TEXT
        );
        """
    )
    fconn.commit()
    fconn.close()
    return db, fmcsa


def _client_ses(db, fmcsa, monkeypatch):
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fmcsa, raising=False)
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    app = FastAPI()
    app.include_router(ses.router)
    return TestClient(app)


def test_warm_leads_csv_rows_match_underlying_data(tmp_path, monkeypatch):
    """CSV rows must match the underlying warm-leads query exactly (no recompute drift)."""
    db, fmcsa = _ses_export_db(tmp_path, monkeypatch)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")
    # D1: 2 human opens, no reply/bounce, not DNC -> included
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D1',1,'d1@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',2,'2026-12-05T10:00:00Z',0,NULL,NULL)""")
    # D2: bot open only -> excluded
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D2',1,'d2@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',5,'2026-12-06T10:00:00Z',1,NULL,NULL)""")
    # D3: human open but replied -> excluded
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D3',1,'d3@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',1,'2026-12-06T10:00:00Z',0,'2026-12-07T00:00:00Z',NULL)""")
    # D4: human open but DNC -> excluded
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D4',1,'d4@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',1,'2026-12-06T10:00:00Z',0,NULL,NULL)""")
    conn.execute("INSERT INTO outreach_leads(dot_number,status) VALUES('D4','do_not_contact')")
    # D5: human open, included, higher opens
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D5',1,'d5@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',7,'2026-12-04T10:00:00Z',0,NULL,NULL)""")
    conn.commit()
    conn.close()

    fconn = sqlite3.connect(fmcsa)
    for dot, name in [("D1","Alpha"),("D2","Beta"),("D3","Gamma"),("D4","Delta"),("D5","Echo")]:
        fconn.execute("INSERT INTO leads(dot_number,legal_name,company_officer,phone,cell_phone,email_address,phy_state) VALUES(?,?,?,?,?,?,?)",
                      (dot, name, "Owner", "555", "666", f"{dot.lower()}@ex.com", "TX"))
    fconn.commit()
    fconn.close()

    client = _client_ses(db, fmcsa, monkeypatch)
    resp = client.get("/api/ses/warm-leads.csv")
    assert resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    # Only D1, D5 qualify; ordered by total_opens DESC
    assert [r["dot_number"] for r in rows] == ["D5", "D1"]
    assert rows[0]["company"] == "Echo"
    assert rows[0]["total_opens"] == "7"
    assert rows[0]["last_open"] == "2026-12-04T10:00:00Z"
    assert rows[0]["state"] == "TX"
    assert rows[1]["total_opens"] == "2"
    # date format preserved as ISO string
    assert "T" in rows[0]["last_open"]


def test_outreach_export_large_result_cap_is_honest(tmp_path, monkeypatch):
    """Export has a hard LIMIT 50000 and no pagination params; it returns all rows up to cap."""
    db, fmcsa = _outreach_db(tmp_path, monkeypatch)
    # 3 rows, all queued
    frows = []
    orows = []
    for i in range(3):
        dot = str(100 + i)
        frows.append((dot, f"u{i}@ex.com", "555", "", "O", f"Co{i}", "", "", "1", "X", "TX", "2026-01-01"))
        orows.append((dot, "queued", "c", "", "", "2026-01-01T00:00:00Z", f"2026-12-0{i+1}T00:00:00Z"))
    _seed_fmcsa(fmcsa, frows)
    _seed_outreach(db, orows)
    client = _client_outreach(db, fmcsa, monkeypatch)
    resp = client.get("/api/outreach/export.csv", params={"status": "queued"})
    assert resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    # all 3 returned, ordered by updated_at DESC
    assert [r["dot_number"] for r in rows] == ["102", "101", "100"]
    # no pagination fields in CSV/API - honest cap only (documented by limit in source)


def _ses_export_db(tmp_path, monkeypatch):
    db = tmp_path / "outreach.db"
    fmcsa = tmp_path / "fmcsa.db"
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fmcsa, raising=False)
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
            last_opened_at TEXT,
            clicked_at TEXT,
            replied_at TEXT,
            bounced_at TEXT,
            complained_at TEXT,
            bot_open INTEGER DEFAULT 0,
            bot_click INTEGER DEFAULT 0,
            step_order INTEGER DEFAULT 1
        );
        CREATE TABLE outreach_leads(dot_number TEXT PRIMARY KEY, status TEXT);
        CREATE TABLE replies(id INTEGER PRIMARY KEY, dot_number TEXT, created_at TEXT);
        CREATE TABLE sender_accounts(id INTEGER PRIMARY KEY, sender_email TEXT, enabled INTEGER DEFAULT 1, provider TEXT, workspace_id INTEGER);
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        """
    )
    conn.commit()
    conn.close()
    fconn = sqlite3.connect(fmcsa)
    fconn.executescript(
        """
        CREATE TABLE leads(
            dot_number TEXT PRIMARY KEY,
            legal_name TEXT, company_officer TEXT, phone TEXT, cell_phone TEXT,
            email_address TEXT, phy_state TEXT
        );
        """
    )
    fconn.commit()
    fconn.close()
    return db, fmcsa


def _client_ses(db, fmcsa, monkeypatch):
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fmcsa, raising=False)
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    app = FastAPI()
    app.include_router(ses.router)
    return TestClient(app)


def test_warm_leads_csv_rows_match_underlying_data(tmp_path, monkeypatch):
    """CSV rows must match the underlying warm-leads query exactly (no recompute drift)."""
    db, fmcsa = _ses_export_db(tmp_path, monkeypatch)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO sender_accounts(id,sender_email,enabled,provider,workspace_id) VALUES(1,'a@ws1.com',1,'ses',1)")
    # D1: 2 human opens, no reply/bounce, not DNC -> included
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D1',1,'d1@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',2,'2026-12-05T10:00:00Z',0,NULL,NULL)""")
    # D2: bot open only -> excluded
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D2',1,'d2@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',5,'2026-12-06T10:00:00Z',1,NULL,NULL)""")
    # D3: human open but replied -> excluded
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D3',1,'d3@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',1,'2026-12-06T10:00:00Z',0,'2026-12-07T00:00:00Z',NULL)""")
    # D4: human open but DNC -> excluded
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D4',1,'d4@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',1,'2026-12-06T10:00:00Z',0,NULL,NULL)""")
    conn.execute("INSERT INTO outreach_leads(dot_number,status) VALUES('D4','do_not_contact')")
    # D5: human open, included, higher opens
    conn.execute("""INSERT INTO sent_messages(dot_number,sender_account_id,recipient,status,created_at,opened_at,open_count,last_opened_at,bot_open,replied_at,bounced_at)
        VALUES('D5',1,'d5@x.com','sent','2026-12-01T00:00:00Z','2026-12-02T00:00:00Z',7,'2026-12-04T10:00:00Z',0,NULL,NULL)""")
    conn.commit()
    conn.close()

    fconn = sqlite3.connect(fmcsa)
    for dot, name in [("D1","Alpha"),("D2","Beta"),("D3","Gamma"),("D4","Delta"),("D5","Echo")]:
        fconn.execute("INSERT INTO leads(dot_number,legal_name,company_officer,phone,cell_phone,email_address,phy_state) VALUES(?,?,?,?,?,?,?)",
                      (dot, name, "Owner", "555", "666", f"{dot.lower()}@ex.com", "TX"))
    fconn.commit()
    fconn.close()

    # patch FMCSA_DB_PATH and ensure_fmcsa_attached to attach our temp db
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fmcsa, raising=False)
    monkeypatch.setattr(ses, "_FMCSA_ATTACHED", False, raising=False)
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda c: c.execute("ATTACH DATABASE ? AS fmcsa", (str(fmcsa),)))
    # also patch connect() used by endpoint to use our db
    orig_connect = ses.connect
    import sqlite3 as _sqlite3
    def _conn():
        c = _sqlite3.connect(db)
        c.row_factory = _sqlite3.Row
        return c
    monkeypatch.setattr(ses, "connect", _conn)
    app = FastAPI()
    app.include_router(ses.router)
    client = TestClient(app)
    resp = client.get("/api/ses/warm-leads.csv")
    assert resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    # Only D1, D5 qualify; ordered by total_opens DESC
    assert [r["dot_number"] for r in rows] == ["D5", "D1"]
    assert rows[0]["company"] == "Echo"
    assert rows[0]["total_opens"] == "7"
    assert rows[0]["last_open"] == "2026-12-04T10:00:00Z"
    assert rows[0]["state"] == "TX"
    assert rows[1]["total_opens"] == "2"
    # date format preserved as ISO string
    assert "T" in rows[0]["last_open"]

