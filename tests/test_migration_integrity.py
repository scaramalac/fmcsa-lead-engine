"""Migration / schema bootstrap integrity.

Pins: bootstrap is idempotent (double-run safe), CREATE TABLE IF NOT EXISTS patterns
tolerate existing data, and column-add migrations survive partial application.
"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

LEADS_DDL = """CREATE TABLE leads(
  dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT, company_officer TEXT, docket_number TEXT, email TEXT
)"""


@pytest.fixture()
def db_env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    fc = sqlite3.connect(str(fdb))
    fc.execute(LEADS_DDL)
    fc.execute(
        "INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) "
        "VALUES('1','A Co','a@x.com','TX',1,1,'high_confidence','2026-12-01','Active')"
    )
    fc.commit()
    fc.close()

    import app.outreach as outreach
    import app.ses as ses

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    conn = sqlite3.connect(str(odb))
    conn.row_factory = sqlite3.Row
    yield {"odb": odb, "fdb": fdb, "ses": ses, "outreach": outreach, "conn": conn}
    conn.close()


def _cols(conn, table):
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _tables(conn):
    return {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def test_init_outreach_db_idempotent_preserves_data(db_env):
    outreach = db_env["outreach"]
    conn = db_env["conn"]
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) "
        "VALUES('DOT1','queued','default','keep','2026-01-01','2026-01-01')"
    )
    conn.execute(
        "INSERT INTO templates(channel,name,subject,body,active,created_at,updated_at) "
        "VALUES('email','Custom','Subj','Body',1,'2026-01-01','2026-01-01')"
    )
    conn.commit()
    leads_before = conn.execute("SELECT count(*) c FROM outreach_leads").fetchone()["c"]
    templates_before = conn.execute("SELECT count(*) c FROM templates").fetchone()["c"]

    outreach.init_outreach_db()
    outreach.init_outreach_db()

    conn2 = sqlite3.connect(str(db_env["odb"]))
    conn2.row_factory = sqlite3.Row
    try:
        assert conn2.execute("SELECT count(*) c FROM outreach_leads").fetchone()["c"] == leads_before
        assert conn2.execute("SELECT notes FROM outreach_leads WHERE dot_number='DOT1'").fetchone()["notes"] == "keep"
        # seed_defaults must not duplicate when templates already exist
        assert conn2.execute("SELECT count(*) c FROM templates").fetchone()["c"] == templates_before
    finally:
        conn2.close()


def test_init_outreach_db_partial_column_application(db_env):
    """A DB missing some migrated columns is brought to full shape without data loss."""
    odb = db_env["odb"]
    conn = sqlite3.connect(str(odb))
    conn.row_factory = sqlite3.Row
    # Simulate a partial/old outreach_leads table missing later columns.
    conn.execute("DROP TABLE IF EXISTS outreach_leads")
    conn.execute(
        """CREATE TABLE outreach_leads (
            dot_number TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'queued',
            assigned_campaign TEXT NOT NULL DEFAULT 'default',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) "
        "VALUES('OLD1','queued','default','x','2026-01-01','2026-01-01')"
    )
    conn.commit()
    conn.close()

    db_env["outreach"].init_outreach_db()

    conn2 = sqlite3.connect(str(odb))
    conn2.row_factory = sqlite3.Row
    try:
        cols = _cols(conn2, "outreach_leads")
        for needed in ("sequence_id", "current_step", "next_follow_up", "last_contacted_at", "tags", "score"):
            assert needed in cols
        row = conn2.execute("SELECT dot_number, notes, status FROM outreach_leads WHERE dot_number='OLD1'").fetchone()
        assert row["notes"] == "x"
        assert row["status"] == "queued"
    finally:
        conn2.close()


def test_ensure_schema_idempotent_and_tolerates_existing_data(db_env):
    ses = db_env["ses"]
    conn = db_env["conn"]
    ses._ensure_schema(conn)
    conn.execute(
        "INSERT INTO campaigns(name,objective,statuses_include,active,version,created_at,updated_at) "
        "VALUES('c1','recruit','active',1,1,'2026-01-01','2026-01-01')"
    )
    conn.execute(
        "INSERT INTO send_attempts(queue_id,correlation_id,attempt_n,recipient,started_at,outcome) "
        "VALUES(1,'corr1',1,'a@x.com','2026-01-01','accepted')"
    )
    conn.commit()

    # double-run must not raise or wipe data
    ses._ensure_schema(conn)
    ses._ensure_schema(conn)

    assert conn.execute("SELECT count(*) c FROM campaigns WHERE name='c1'").fetchone()["c"] == 1
    assert conn.execute("SELECT count(*) c FROM send_attempts WHERE correlation_id='corr1'").fetchone()["c"] == 1
    # key tables from the IF NOT EXISTS set exist
    for table in (
        "hold_deferrals",
        "unsubscribe_events",
        "send_attempts",
        "carrier_state",
        "opportunity_events",
        "recruiting_facts",
        "import_batches",
        "recipient_permissions",
        "enrollment_runs",
    ):
        assert table in _tables(conn)


def test_ensure_schema_tolerates_preexisting_partial_tables(db_env):
    """Pre-existing tables (possibly from older schema) must not break bootstrap."""
    ses = db_env["ses"]
    odb = db_env["odb"]
    conn = sqlite3.connect(str(odb))
    # Partial/older-shaped tables that already exist.
    conn.execute("CREATE TABLE IF NOT EXISTS carrier_state(dot_number TEXT PRIMARY KEY, authority_status TEXT)")
    conn.execute("INSERT OR REPLACE INTO carrier_state(dot_number, authority_status) VALUES('D1','active')")
    # unsubscribe_events exists without the newer index assumptions being an issue
    conn.execute(
        """CREATE TABLE IF NOT EXISTS unsubscribe_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )"""
    )
    conn.execute("INSERT INTO unsubscribe_events(recipient,created_at) VALUES('u@x.com','2026-01-01')")
    conn.commit()

    ses._ensure_schema(conn)  # must not raise
    ses._ensure_schema(conn)

    # existing data preserved
    row = conn.execute("SELECT authority_status FROM carrier_state WHERE dot_number='D1'").fetchone()
    assert row[0] == "active"
    unsub = conn.execute("SELECT count(*) c FROM unsubscribe_events WHERE recipient='u@x.com'").fetchone()[0]
    assert unsub == 1
    conn.close()
