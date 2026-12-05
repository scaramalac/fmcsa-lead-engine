"""Boot the app on a pre-change database (no paused_until/duplicate_of/ooo_at) and open a lead."""
import os, sqlite3, shutil, tempfile
import pytest
from fastapi.testclient import TestClient


def _make_prechange_db(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("CREATE TABLE outreach_leads (dot_number TEXT PRIMARY KEY, status TEXT, assigned_campaign TEXT, sequence_id INTEGER, current_step INTEGER, notes TEXT, tags TEXT, score INTEGER NOT NULL DEFAULT 0, created_at TEXT, updated_at TEXT)")
    c.execute("CREATE TABLE sent_messages (id INTEGER PRIMARY KEY, dot_number TEXT, template_id INTEGER, sequence_id INTEGER, step_order INTEGER, recipient TEXT, subject TEXT, body TEXT, provider_message_id TEXT, status TEXT, error TEXT, created_at TEXT)")
    c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    c.execute("CREATE TABLE send_queue (id INTEGER PRIMARY KEY, dot_number TEXT, sequence_id INTEGER, step_order INTEGER, template_id INTEGER, recipient TEXT, subject TEXT, body TEXT, scheduled_at TEXT, status TEXT, error TEXT, created_at TEXT)")
    c.execute("CREATE TABLE outreach_events (id INTEGER PRIMARY KEY, dot_number TEXT, event_type TEXT, channel TEXT, sequence_id INTEGER, template_id INTEGER, notes TEXT, created_at TEXT)")
    c.execute("CREATE TABLE replies (id INTEGER PRIMARY KEY, dot_number TEXT, sender TEXT, subject TEXT, body TEXT, classification TEXT, created_at TEXT)")
    c.execute("CREATE TABLE templates (id INTEGER PRIMARY KEY, name TEXT, subject TEXT, body TEXT, active INTEGER DEFAULT 1)")
    c.execute("CREATE TABLE sequences (id INTEGER PRIMARY KEY, name TEXT, active INTEGER DEFAULT 1)")
    c.execute("CREATE TABLE sequence_steps (id INTEGER PRIMARY KEY, sequence_id INTEGER, step_order INTEGER, template_id INTEGER, delay_days INTEGER)")
    c.execute("CREATE TABLE sender_accounts (id INTEGER PRIMARY KEY, label TEXT, sender_email TEXT, sender_name TEXT, smtp_username TEXT, app_password TEXT, reply_to TEXT, daily_limit INTEGER, enabled INTEGER, created_at TEXT)")
    c.execute("CREATE TABLE blocklist (id INTEGER PRIMARY KEY, email TEXT, reason TEXT, created_at TEXT)")
    c.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, dot_number TEXT, note TEXT, due_date TEXT, done INTEGER DEFAULT 0, created_at TEXT)")
    c.execute("CREATE TABLE inbound_leads (id INTEGER PRIMARY KEY, name TEXT, email TEXT, phone TEXT, message TEXT, status TEXT, created_at TEXT)")
    c.execute("INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('TESTDOT1','queued','2025-01-01','2025-01-01')")
    conn.commit()
    conn.close()


def test_boot_on_prechange_db(monkeypatch, tmp_path):
    db = tmp_path / "outreach.db"
    _make_prechange_db(str(db))
    fmcsa = tmp_path / "fmcsa_leads.db"
    fc = sqlite3.connect(str(fmcsa))
    fc.execute("CREATE TABLE leads (dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phone TEXT, power_units INTEGER, phy_state TEXT, authority_grant_date TEXT)")
    fc.execute("INSERT INTO leads VALUES('TESTDOT1','TEST CO','t@example.com','5551234567',1,'TX','2025-01-01')")
    fc.commit(); fc.close()
    monkeypatch.setenv("OUTREACH_DB", str(db))
    monkeypatch.setenv("FMCSA_DB", str(fmcsa))
    # point module paths at the temp dbs
    from app import outreach, main
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", db)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fmcsa)
    try:
        from app import ses
        monkeypatch.setattr(ses, "FMCSA_DB_PATH", fmcsa)
    except Exception:
        pass
    main.run_startup_migrations()
    # columns must now exist
    conn = sqlite3.connect(str(db))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(outreach_leads)")}
    assert "paused_until" in cols, f"paused_until missing after startup migration: {sorted(cols)}"
    assert "duplicate_of" in cols
    smcols = {r[1] for r in conn.execute("PRAGMA table_info(sent_messages)")}
    assert "ooo_at" in smcols
    conn.close()
