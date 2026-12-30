import os
import sqlite3

os.environ.setdefault("DISABLE_SCHEDULER", "1")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app import ses


def _mk_db(tmp_path):
    db = tmp_path / "outreach.db"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE outreach_leads (
            dot_number TEXT PRIMARY KEY,
            status TEXT,
            next_follow_up TEXT,
            notes TEXT,
            updated_at TEXT,
            assigned_campaign TEXT,
            created_at TEXT
        );
        CREATE TABLE blocklist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            value TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL DEFAULT 'email',
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE send_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            template_id INTEGER,
            sequence_id INTEGER,
            step_order INTEGER NOT NULL DEFAULT 0,
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            scheduled_at TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            sent_message_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            logical_id TEXT,
            sender_account_id INTEGER,
            campaign_id INTEGER,
            enrollment_id INTEGER
        );
        CREATE TABLE sent_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dot_number TEXT,
            recipient TEXT,
            subject TEXT,
            body TEXT,
            provider_message_id TEXT,
            status TEXT,
            created_at TEXT,
            bounced_at TEXT,
            complained_at TEXT,
            template_id INTEGER,
            sequence_id INTEGER,
            step_order INTEGER,
            logical_id TEXT,
            sender_account_id INTEGER,
            campaign_id INTEGER
        );
        CREATE TABLE outreach_events (id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, event_type TEXT, channel TEXT, template_id INTEGER, sequence_id INTEGER, notes TEXT, created_at TEXT);
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE sender_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label TEXT, from_email TEXT, from_name TEXT, reply_to TEXT,
            smtp_host TEXT, smtp_port INTEGER, smtp_username TEXT, smtp_password TEXT,
            imap_host TEXT, imap_port INTEGER, imap_username TEXT, imap_password TEXT,
            daily_limit INTEGER DEFAULT 50, hourly_limit INTEGER DEFAULT 10,
            warmup_enabled INTEGER DEFAULT 0, warmup_started_at TEXT, warmup_day INTEGER DEFAULT 1,
            enabled INTEGER DEFAULT 1, provider TEXT DEFAULT 'smtp', workspace_id INTEGER
        );
        CREATE TABLE fmcsa_leads (
            dot_number TEXT PRIMARY KEY,
            email_address TEXT,
            company_name TEXT,
            phone TEXT,
            mailing_state TEXT,
            physical_state TEXT,
            power_units INTEGER,
            operating_status TEXT,
            entity_type TEXT
        );
        """
    )
    conn.commit()
    conn.close()
    return db


def _seed(conn, *, dot="1001", email="lead@example.test", status="follow_up", qid=1):
    conn.execute(
        "INSERT OR REPLACE INTO fmcsa_leads(dot_number,email_address,company_name,power_units,operating_status,mailing_state) VALUES(?,?,?,?,?,?)",
        (dot, email, "Test Co", 10, "AUTHORIZED", "TX"),
    )
    conn.execute(
        "INSERT OR REPLACE INTO outreach_leads(dot_number,status,next_follow_up,updated_at,created_at) VALUES(?,?,?,?,?)",
        (dot, status, "2026-01-01", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    )
    conn.execute(
        """INSERT INTO send_queue(id,dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,step_order)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (qid, dot, email, "Hi", "Body", "pending", "2026-01-01T00:00:00+00:00", 0, "", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00", 1),
    )
    conn.commit()


def _patch_runtime(monkeypatch, db):
    import app.outreach as outreach
    monkeypatch.setattr(outreach, "outreach_db_path", lambda: str(db))
    monkeypatch.setattr(outreach, "fmcsa_db_path", lambda: str(db))
    monkeypatch.setattr(ses, "_fmcsa_path_str", lambda: str(db))
    monkeypatch.setenv("OUTREACH_DB_PATH", str(db))
    monkeypatch.setenv("FMCSA_DB_PATH", str(db))
    monkeypatch.setattr(ses, "ensure_fmcsa_attached", lambda conn: None)
    monkeypatch.setattr(ses, "sends_this_hour", lambda conn: 0)
    monkeypatch.setattr(ses, "hourly_send_budget", lambda settings, total, already_sent=0: 999)
    monkeypatch.setattr(ses, "hour_pace_allowance", lambda hour_budget: 999)
    monkeypatch.setattr(ses, "daily_send_budget", lambda conn, s: 999)
    monkeypatch.setattr(ses, "ct_midnight_utc", lambda: "2020-01-01T06:00:00Z")
    monkeypatch.setattr(ses, "effective_daily_cap", lambda a: 999)
    monkeypatch.setattr(ses, "ses_settings", lambda conn: {"sending_paused": "0", "daily_limit": "999", "business_hours_only": "0", "first_touch_share": "0"})
    monkeypatch.setattr(ses, "mail_client", lambda settings: object())
    monkeypatch.setattr(ses, "require_sender", lambda settings: None)


def test_review_hold_blocks_queue_claim_send_path(tmp_path, monkeypatch):
    db = _mk_db(tmp_path)
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    _seed(conn)
    conn.close()

    _patch_runtime(monkeypatch, db)
    sent = []
    monkeypatch.setattr(ses, "send_email", lambda *a, **k: sent.append(a[2] if len(a) > 2 else k.get("recipient")) or "msg-1")

    c2 = sqlite3.connect(str(db))
    c2.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)",
               ("lead@example.test", "email", "ambiguous opt-out language - suppressed compliance-first, held for operator review", "2026-01-01T00:00:00+00:00"))
    c2.execute("UPDATE outreach_leads SET status='do_not_contact', updated_at=? WHERE dot_number=?",
               ("2026-01-01T00:00:00+00:00", "1001"))
    c2.commit()
    c2.close()

    ses.process_send_queue(max_items=1)

    c3 = sqlite3.connect(str(db))
    c3.row_factory = sqlite3.Row
    q = c3.execute("SELECT status, error FROM send_queue WHERE id=1").fetchone()
    sent_rows = c3.execute("SELECT count(*) c FROM sent_messages").fetchone()["c"]
    c3.close()
    assert sent == []
    assert q["status"] != "sent"
    assert ("suppressed" in (q["error"] or "").lower()) or q["status"] == "cancelled"
    assert sent_rows == 0


def test_review_hold_race_suppression_added_after_claim_still_blocks(tmp_path, monkeypatch):
    db = _mk_db(tmp_path)
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    _seed(conn)
    conn.close()

    _patch_runtime(monkeypatch, db)
    sent = []
    real_blocked = ses.is_blocked

    def racing_is_blocked(conn, email):
        c = sqlite3.connect(str(db))
        c.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)",
                  ("lead@example.test", "email", "ambiguous opt-out language - suppressed compliance-first, held for operator review", "2026-01-01T00:00:00+00:00"))
        c.execute("UPDATE outreach_leads SET status='do_not_contact', updated_at=? WHERE dot_number=?",
                  ("2026-01-01T00:00:01+00:00", "1001"))
        c.commit()
        c.close()
        return real_blocked(conn, email)

    monkeypatch.setattr(ses, "is_blocked", racing_is_blocked)
    monkeypatch.setattr(ses, "send_email", lambda *a, **k: sent.append(a[2] if len(a) > 2 else k.get("recipient")) or "msg-1")

    ses.process_send_queue(max_items=1)

    c3 = sqlite3.connect(str(db))
    c3.row_factory = sqlite3.Row
    q = c3.execute("SELECT status, error FROM send_queue WHERE id=1").fetchone()
    sent_rows = c3.execute("SELECT count(*) c FROM sent_messages").fetchone()["c"]
    c3.close()
    assert sent == []
    assert q["status"] != "sent"
    assert ("suppressed" in (q["error"] or "").lower()) or q["status"] == "cancelled"
    assert sent_rows == 0


def test_recipient_is_suppressed_blocks_review_hold_blocklist():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT, kind TEXT, reason TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE sent_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, recipient TEXT, complained_at TEXT)")
    conn.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('lead@example.test','email','ambiguous opt-out language - suppressed compliance-first, held for operator review','2026-01-01T00:00:00+00:00')")
    conn.commit()
    reason = ses.recipient_is_suppressed(conn, "lead@example.test")
    assert reason != ""
    low = reason.lower()
    assert ("blocklist" in low) or ("suppressed" in low) or ("ambiguous" in low)


def test_cross_workspace_suppression_check_blocks_review_hold():
    from app import workspaces
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT, kind TEXT, reason TEXT, created_at TEXT)")
    conn.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('lead@example.test','email','ambiguous opt-out language - suppressed compliance-first, held for operator review','2026-01-01T00:00:00+00:00')")
    conn.commit()
    res = workspaces.cross_workspace_suppression_check(conn, "lead@example.test")
    assert res["blocked"] is True


def test_send_email_enforces_review_hold_suppression(tmp_path, monkeypatch):
    db = _mk_db(tmp_path)
    import app.outreach as outreach
    monkeypatch.setattr(outreach, "outreach_db_path", lambda: str(db))
    monkeypatch.setenv("OUTREACH_DB_PATH", str(db))
    c = sqlite3.connect(str(db))
    c.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)",
              ("lead@example.test", "email", "ambiguous opt-out language - suppressed compliance-first, held for operator review", "2026-01-01T00:00:00+00:00"))
    c.commit()
    c.close()

    class DummyClient:
        def send_email(self, **kwargs):
            raise AssertionError("provider send must not be called for suppressed recipient")

    try:
        ses.send_email(DummyClient(), {"sender_email": "s@example.test", "postal_address": "123 Main St"}, "lead@example.test", "subj", "body", enforce_suppression=True)
        raised = False
    except ses.SuppressedRecipient:
        raised = True
    assert raised is True
