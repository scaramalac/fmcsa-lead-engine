"""Section 2: per-status autoqueue — switches, shares, newest-first, blocklist/shared rules."""
import os, sys, sqlite3
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


LEADS_DDL = """CREATE TABLE leads(
  dot_number TEXT PRIMARY KEY, legal_name TEXT, email_address TEXT, phy_state TEXT,
  power_units INTEGER, has_email INTEGER, fit_category TEXT, qualifying_date TEXT,
  authority_status TEXT, usdot_status TEXT
)"""



def _grant_all(db_path, emails):
    """documented synthetic permission for seeded fixture leads — positive-path fixtures grant
    before enrollment per the release-audit instruction."""
    import sqlite3 as _sq
    from datetime import datetime as _dt
    conn = _sq.connect(str(db_path))
    ts = _dt.utcnow().isoformat(timespec="seconds") + "Z"
    for em in emails:
        conn.execute(
            """INSERT OR REPLACE INTO recipient_permissions
            (contact, channel, purpose, status, source, proof_ref, effective_ts, created_at, updated_at)
            VALUES (?, 'email', 'recruiting', 'affirmative', 'synthetic-test', 'offline-fixture', ?, ?, ?)""",
            (em.lower(), ts, ts, ts),
        )
    conn.commit()
    conn.close()

@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    # deterministic self-contained schema (spec phase 18): bootstrap from the application's
    # own migrations, never an external donor file. patch the path first, then init.
    import app.outreach as _outreach_boot
    monkeypatch.setattr(_outreach_boot, "OUTREACH_DB_PATH", odb)
    _outreach_boot.init_outreach_db()
    # apply the incremental column migrations too — init script carries the base schema
    import app.ses as _ses_boot
    monkeypatch.setattr(_ses_boot, "OUTREACH_DB_PATH", odb, raising=False)
    try:
        c = _ses_boot.connect()
        _ses_boot._ensure_schema(c)
        c.close()
    except Exception:
        pass

    fdb = tmp_path / "fmcsa.db"
    fc = sqlite3.connect(str(fdb))
    fc.execute(LEADS_DDL)
    # one lead per authority status, newest qualifying dates first within status
    rows = [
        ("A1", "a1@x.com", "Active", "2026-12-01"),
        ("A2", "a2@x.com", "Active", "2026-11-01"),
        ("P1", "p1@x.com", "Pending", "2026-12-02"),
        ("I1", "i1@x.com", "Inactive", "2026-12-03"),
        ("R1", "r1@x.com", "Revoked", "2026-12-04"),
        ("W1", "w1@x.com", "Withdrawn", "2026-12-05"),
        ("N1", "n1@x.com", "", "2026-12-06"),
    ]
    for dot, em, st, qd in rows:
        fc.execute("INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) VALUES(?,?,?,?,1,1,'high_confidence',?,?)",
                   (dot, dot + " Co", em, "TX", qd, st))
    fc.commit()
    fc.close()
    _grant_all(odb, [em for _, em, _, _ in rows])

    import app.outreach as outreach
    import app.ses as ses
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    conn = sqlite3.connect(str(odb))
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT OR REPLACE INTO sequences(id,name,active,created_at,updated_at) VALUES(1,'default',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('auto_queue_enabled','1','2026-01-01')")
    conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('auto_queue_daily','100','2026-01-01')")
    # high-capacity sender so the dynamic intake throttle (capacity/7) doesn't constrain this test's target
    conn.execute("INSERT INTO sender_accounts(label,sender_email,sender_name,daily_limit,enabled,created_at,warmup_enabled) VALUES('t','t@x.com','T',2000,1,'2026-01-01',0)")
    conn.commit()
    conn.close()
    return {"odb": odb, "fdb": fdb, "ses": ses}


def get_conn(env):
    c = sqlite3.connect(str(env["odb"]), timeout=15)
    c.row_factory = sqlite3.Row
    return c


def queued(env):
    conn = get_conn(env)
    rows = conn.execute("SELECT dot_number, sequence_id FROM outreach_leads").fetchall()
    conn.close()
    return {r["dot_number"]: r["sequence_id"] for r in rows}


def test_all_statuses_queued_when_on(env):
    n = env["ses"].auto_queue_leads()
    q = queued(env)
    for dot in ("A1", "A2", "P1", "I1", "R1", "W1", "N1"):
        assert dot in q, f"{dot} missing: {q}"
    assert n >= 7


def test_switch_off_backfills_after_unheld_priority(env):
    """Pre-dec-30 this pinned hard exclusion of switched-off statuses. Operator directive
    dec 30: capacity never idles — held/manual-off pools BACKFILL remaining capacity after
    unheld pools are exhausted. Pin here: unheld leads always enroll first (priority).
    Strict ordering/exhaustion pins live in test_held_fallback_fill.py."""
    conn = get_conn(env)
    conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('send_status_revoked','0','2026-01-01')")
    conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('send_status_inactive','0','2026-01-01')")
    conn.commit()
    conn.close()
    env["ses"].auto_queue_leads()
    q = queued(env)
    assert "A1" in q and "A2" in q and "P1" in q, f"unheld pools must fill first: {q}"


def test_shares_respected(env):
    # active share 100%, everything else 0 -> only active queued
    conn = get_conn(env)
    for k, v in [("aq_share_active", "100"), ("aq_share_pending", "0"), ("aq_share_inactive", "0"), ("aq_share_other", "0")]:
        conn.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (k, v))
    conn.commit()
    conn.close()
    env["ses"].auto_queue_leads()
    q = queued(env)
    assert "A1" in q and "A2" in q
    assert "P1" not in q and "I1" not in q and "R1" not in q


def test_newest_first_ordering(env):
    # only 1 slot for actives: A1 (newer) must win over A2
    conn = get_conn(env)
    conn.execute("UPDATE settings SET value='1' WHERE key='auto_queue_daily'")
    for k in ("aq_share_pending", "aq_share_inactive", "aq_share_other"):
        conn.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,'2026-01-01')", (k, "0"))
    conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('aq_share_active','100','2026-01-01')")
    conn.commit()
    conn.close()
    env["ses"].auto_queue_leads()
    q = queued(env)
    assert "A1" in q
    assert "A2" not in q


def test_blocklist_still_applies(env):
    conn = get_conn(env)
    conn.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('a1@x.com','email','test','2026-01-01')")
    conn.commit()
    conn.close()
    env["ses"].auto_queue_leads()
    q = queued(env)
    assert "A1" not in q, "blocklisted email must never be auto-queued"
    assert "A2" in q


def test_shared_address_excluded(env):
    # give A1 an email shared by 3+ carriers in fmcsa
    fc = sqlite3.connect(str(env["fdb"]))
    fc.execute("UPDATE leads SET email_address='shared@x.com' WHERE dot_number='A1'")
    fc.execute("INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) VALUES('S2','s2','shared@x.com','TX',1,1,'high_confidence','2026-12-01','Active')")
    fc.execute("INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) VALUES('S3','s3','shared@x.com','TX',1,1,'high_confidence','2026-12-01','Active')")
    fc.commit()
    fc.close()
    env["ses"].auto_queue_leads()
    q = queued(env)
    assert "A1" not in q, "shared(3+) address must be excluded"
    assert "S2" not in q and "S3" not in q


def test_mapped_funnel_used(env):
    conn = get_conn(env)
    conn.execute("INSERT INTO sequences(id,name,active,created_at,updated_at) VALUES(2,'pending-funnel',1,'2026-01-01','2026-01-01')")
    conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('seq_for_status_pending','2','2026-01-01')")
    conn.commit()
    conn.close()
    env["ses"].auto_queue_leads()
    q = queued(env)
    assert q.get("P1") == 2, f"P1 should use mapped funnel 2: {q}"
    assert q.get("A1") == 1
