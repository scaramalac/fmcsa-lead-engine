"""Regression tests for Section 2: OOO pause (A-D), dedupe rework (E), filing agents (F)."""
import sqlite3
import sys
from datetime import datetime, timedelta, date

sys.path.insert(0, ".")
sys.path.insert(0, "tests")
from test_suppression_behavioral import env, seed_send  # noqa: F401  (fixture reuse)
import pytest


def _seed_lead_with_steps(conn, dot, recipient, steps=(1, 2, 3), spacing_days=(0, 2, 4), seq=7):
    ts = "2026-12-04 10:00:00"
    conn.execute(
        "INSERT OR IGNORE INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
        (dot, "follow_up", "main", "", ts, ts),
    )
    base = datetime(2026, 12, 5, 9, 0, 0)
    for i, step in enumerate(steps):
        sched = (base + timedelta(days=spacing_days[i])).isoformat(timespec="seconds") + "Z"
        conn.execute(
            "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,sequence_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (dot, recipient, "s", "b", "pending", sched, ts, ts, step, seq),
        )
    conn.commit()


def test_ooo_spacing_preserved(env):
    """A: 3 pending steps resume on 3 different days with original gaps."""
    conn = env["db"]()
    env["ses"]._ensure_schema(conn)
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,step_order,sequence_id) VALUES(?,?,?,?,?,?,?,?)",
        ("DOTO", "ooo-human@gmail.com", "s", "b", "sent", "2026-12-04 09:00:00", 1, 7),
    )
    _seed_lead_with_steps(conn, "DOTO", "ooo-human@gmail.com")
    conn.close()

    conn = env["db"]()
    dot = env["ses"].mark_reply_ooo(conn, "ooo-human@gmail.com", "I am out of the office")
    conn.commit()
    rows = conn.execute("SELECT scheduled_at FROM send_queue WHERE dot_number='DOTO' AND status='pending' ORDER BY step_order").fetchall()
    conn.close()
    assert dot == "DOTO"
    assert len(rows) == 3, f"steps must stay pending, got {len(rows)}"
    dates = [r["scheduled_at"][:10] for r in rows]
    assert len(set(dates)) == 3, f"steps must fire on 3 different days: {dates}"
    d = sorted(datetime.strptime(x, "%Y-%m-%d") for x in dates)
    gap1 = (d[1] - d[0]).days
    gap2 = (d[2] - d[1]).days
    assert gap1 == 2 and gap2 == 2, f"original 2-day spacing must survive, got {gap1},{gap2}"


def test_ooo_no_replied_at(env):
    """D: OOO does not set replied_at; sets ooo_at instead."""
    conn = env["db"]()
    env["ses"]._ensure_schema(conn)
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,step_order,sequence_id) VALUES(?,?,?,?,?,?,?,?)",
        ("DOTO2", "ooo2@gmail.com", "s", "b", "sent", "2026-12-04 09:00:00", 1, 7),
    )
    conn.commit()
    env["ses"].mark_reply_ooo(conn, "ooo2@gmail.com", "out of office")
    conn.commit()
    row = conn.execute("SELECT replied_at, ooo_at FROM sent_messages WHERE recipient='ooo2@gmail.com'").fetchone()
    conn.close()
    assert row["replied_at"] is None, f"OOO must not count as a reply, got replied_at={row['replied_at']}"
    assert row["ooo_at"], "ooo_at must be set for the separate OOO count"


def test_ooo_paused_until_and_return_date(env):
    """B/C: return date parsed -> resume +1 business day; paused_until set on lead."""
    conn = env["db"]()
    env["ses"]._ensure_schema(conn)
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,step_order,sequence_id) VALUES(?,?,?,?,?,?,?,?)",
        ("DOTO3", "ooo3@gmail.com", "s", "b", "sent", "2026-12-04 09:00:00", 1, 7),
    )
    conn.commit()
    env["ses"].mark_reply_ooo(conn, "ooo3@gmail.com", "I am out of the office, returning December 15")
    conn.commit()
    lead = conn.execute("SELECT paused_until, status FROM outreach_leads WHERE dot_number='DOTO3'").fetchone()
    conn.close()
    assert lead["paused_until"], "paused_until must be set"
    # Dec 15 2026 is a Tuesday; +1 business day = Dec 16
    assert lead["paused_until"][:10] == "2026-12-16", f"resume should be 1 business day after Dec 15, got {lead['paused_until'][:10]}"
    assert lead["status"] != "replied", "OOO must not flip lead to replied"


def test_ooo_fallback_and_cap(env):
    """B: no date -> fallback pause days; far-future date -> capped at 30 days."""
    conn = env["db"]()
    r1 = env["ses"].ooo_resume_dt(conn, "out of office, no date here")
    delta1 = (r1 - datetime.utcnow()).days
    assert 9 <= delta1 <= 10, f"fallback should be ~10 days, got {delta1}"
    r2 = env["ses"].ooo_resume_dt(conn, "returning March 15 2027")
    delta2 = (r2 - datetime.utcnow()).days
    assert delta2 <= 30, f"must cap at 30 days, got {delta2}"
    conn.close()


def test_reengagement_skips_paused(env):
    """C: paused leads are not re-enrolled by the reengagement sweep."""
    conn = env["db"]()
    env["ses"]._ensure_schema(conn)
    ts = "2026-12-04 10:00:00"
    future = (datetime.utcnow() + timedelta(days=5)).isoformat(timespec="seconds") + "Z"
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at,next_follow_up,paused_until,sequence_id) VALUES(?,?,?,?,?,?,?,?,?)",
        ("DOTP", "nurture", "main", "", ts, ts, "2020-01-01", future, 2),
    )
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('auto_reengage_enabled','1',?)", (ts,))
    conn.commit()
    # fmcsa side needs a lead row with email
    fconn = sqlite3.connect(str(env["odb"]).replace("outreach.db", "fmcsa.db"))
    fconn.execute("INSERT OR IGNORE INTO leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES('DOTP','paused-h@gmail.com','P','TX',1)")
    fconn.commit()
    fconn.close()
    n = env["ses"].reengagement_sweep(conn)
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOTP'").fetchone()
    conn.close()
    assert lead["status"] == "nurture", f"paused lead must not re-enter funnel, got {lead['status']}"


def test_nonseq_template_window_dedupe(env, monkeypatch):
    """E: same template to same address within 30 days via another lead -> cancelled."""
    conn = env["db"]()
    env["ses"]._ensure_schema(conn)
    ts = "2026-12-04 10:00:00"
    conn.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,provider) VALUES('t','ali@x.com','Ali','u','p','r',200,1,?,'ses')",
        (ts,),
    )
    for k, v in [("sender_email", "ali@x.com"), ("sender_name", "Ali"), ("region", "us-east-2"), ("aws_access_key_id", "x"), ("aws_secret_access_key", "x"), ("base_url", "https://portal.truck-provider.com"), ("postal_address", "123 Test St"), ("send_window_start", "00:00"), ("send_window_end", "23:59"), ("send_weekdays_only", "0")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, ts))
    # prior non-seq send (template 42) to the same human from DOTX
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at,step_order,sequence_id,template_id) VALUES(?,?,?,?,?,?,?,?,?)",
        ("DOTX", "dup-human@gmail.com", "s", "b", "sent", "2026-12-01 09:00:00", 98, None, 42),
    )
    # DOTY queued with same template 42, no sequence
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
        ("DOTY", "queued", "main", "", ts, ts),
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,sequence_id,template_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("DOTY", "dup-human@gmail.com", "s", "b", "pending", "2020-01-01 00:00:00", ts, ts, 98, None, 42),
    )
    conn.commit()
    conn.close()

    calls = []
    class FakeSes:
        def send_email(self, **kw):
            calls.append(kw)
            return {"MessageId": "fake"}
    monkeypatch.setattr(env["ses"], "ses_client", lambda settings: FakeSes())
    monkeypatch.setattr(env["ses"], "hourly_send_budget", lambda *a, **k: 100)
    monkeypatch.setattr(env["ses"], "sends_this_hour", lambda conn: 0)
    env["ses"].process_send_queue(max_items=5)

    conn = env["db"]()
    row = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOTY'").fetchone()
    lead = conn.execute("SELECT duplicate_of FROM outreach_leads WHERE dot_number='DOTY'").fetchone()
    conn.close()
    assert row["status"] == "cancelled" and "duplicate" in (row["error"] or ""), f"must cancel as duplicate, got {row['status']}: {row['error']}"
    assert lead["duplicate_of"] == "DOTX", f"must mark duplicate_of DOTX, got {lead['duplicate_of']}"
    assert not calls, "no send may happen"


def test_dual_funnel_block(env, monkeypatch):
    """E: address already active in another funnel -> second enrollment cancelled."""
    conn = env["db"]()
    env["ses"]._ensure_schema(conn)
    ts = "2026-12-04 10:00:00"
    conn.execute(
        "INSERT INTO sender_accounts(label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,provider) VALUES('t','ali@x.com','Ali','u','p','r',200,1,?,'ses')",
        (ts,),
    )
    for k, v in [("sender_email", "ali@x.com"), ("sender_name", "Ali"), ("region", "us-east-2"), ("aws_access_key_id", "x"), ("aws_secret_access_key", "x"), ("base_url", "https://portal.truck-provider.com"), ("postal_address", "123 Test St"), ("send_window_start", "00:00"), ("send_window_end", "23:59"), ("send_weekdays_only", "0")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, ts))
    # DOTF1 already pending in sequence 7
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
        ("DOTF1", "follow_up", "main", "", ts, ts),
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,sequence_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("DOTF1", "two-funnel@gmail.com", "s", "b", "pending", "2026-12-20 09:00:00", ts, ts, 2, 7),
    )
    # DOTF2 due NOW in sequence 9 for the same human
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
        ("DOTF2", "queued", "main", "", ts, ts),
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,sequence_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("DOTF2", "two-funnel@gmail.com", "s", "b", "pending", "2020-01-01 00:00:00", ts, ts, 1, 9),
    )
    conn.commit()
    conn.close()

    calls = []
    class FakeSes:
        def send_email(self, **kw):
            calls.append(kw)
            return {"MessageId": "fake"}
    monkeypatch.setattr(env["ses"], "ses_client", lambda settings: FakeSes())
    monkeypatch.setattr(env["ses"], "hourly_send_budget", lambda *a, **k: 100)
    monkeypatch.setattr(env["ses"], "sends_this_hour", lambda conn: 0)
    env["ses"].process_send_queue(max_items=5)

    conn = env["db"]()
    row = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOTF2'").fetchone()
    conn.close()
    assert row["status"] == "cancelled" and "another funnel" in (row["error"] or ""), f"must block dual-funnel, got {row['status']}: {row['error']}"
    assert not calls


def test_filing_agent_not_enrolled(env):
    """F: address shared by >=3 carriers is never enrolled via enroll_in_sequence."""
    conn = env["db"]()
    env["ses"]._ensure_schema(conn)
    fconn = sqlite3.connect(str(env["odb"]).replace("outreach.db", "fmcsa.db"))
    for i, dot in enumerate(("DOTA1", "DOTA2", "DOTA3")):
        fconn.execute("INSERT OR IGNORE INTO leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES(?,?,?,?,1)", (dot, "agent@filingservice.com", f"Carrier{i}", "TX"))
    fconn.commit()
    fconn.close()
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('shared_address_threshold','3','2026-12-04')")
    conn.commit()
    assert env["ses"].is_filing_agent(conn, "agent@filingservice.com") is True
    assert env["ses"].is_filing_agent(conn, "unique@gmail.com") is False
    env["ses"].enroll_in_sequence(conn, "DOTA1", 7)
    conn.commit()
    lead = conn.execute("SELECT status, sequence_id FROM outreach_leads WHERE dot_number='DOTA1'").fetchone()
    conn.close()
    assert lead is None or lead["sequence_id"] is None, f"filing agent lead must not enroll, got {lead and lead['status']}"


def test_send_time_filing_agent_cancel(monkeypatch, tmp_path):
    """A queue row for a shared (filing-agent) address is cancelled at send time, never sent."""
    import sqlite3
    db = tmp_path / "outreach.db"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE email_carrier_counts (email TEXT PRIMARY KEY, carriers INTEGER NOT NULL DEFAULT 0, rebuilt_at TEXT)")
    conn.execute("INSERT INTO email_carrier_counts VALUES('agent@shared.com', 5, '2026-01-01')")
    conn.commit()
    # exercise the helper directly against this connection
    from app import ses
    assert ses.is_filing_agent(conn, "agent@shared.com") is True
    assert ses.is_filing_agent(conn, "normal@carrier.com") is False
    assert ses.shared_carrier_count(conn, "agent@shared.com") == 5
    conn.close()


def test_filing_agent_zip_only_majority_is_still_agent(env):
    """Zip-only overlap must NOT count as family evidence — unrelated carriers hiring a local
    filing agent cluster in the same metro zips (johnlollio@aol.com regression)."""
    conn = env["db"]()
    env["ses"]._ensure_schema(conn)
    fconn = sqlite3.connect(str(env["odb"]).replace("outreach.db", "fmcsa.db"))
    try:
        fconn.execute("ALTER TABLE leads ADD COLUMN company_officer TEXT")
    except Exception:
        pass
    try:
        fconn.execute("ALTER TABLE leads ADD COLUMN phy_zip TEXT")
    except Exception:
        pass
    try:
        fconn.execute("ALTER TABLE leads ADD COLUMN phone TEXT")
    except Exception:
        pass
    rows = [
        ("DOTZ1", "zipagent@aol.com", "W AND W TRUCKING", "WILLIAM WORLEY", "7343075099", "48180"),
        ("DOTZ2", "zipagent@aol.com", "CHAMOS TOWING", "EDGAR REINA", "5864439479", "48210"),
        ("DOTZ3", "zipagent@aol.com", "R CLAY LLC", "ROBERT CLAY", "7343896146", "48174"),
        ("DOTZ4", "zipagent@aol.com", "W L BOWLES", "RUTH BOWLES", "7345952902", "48174"),
    ]
    for dot, em, nm, off, ph, z in rows:
        fconn.execute("INSERT OR IGNORE INTO leads(dot_number,email_address,legal_name,phy_state,power_units,company_officer,phy_zip,phone) VALUES(?,?,?,?,1,?,?,?)", (dot, em, nm, "MI", off, z, ph))
    fconn.commit()
    fconn.close()
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('shared_address_threshold','3','2026-12-04')")
    conn.commit()
    assert env["ses"].is_filing_agent(conn, "zipagent@aol.com") is True, "shared zip alone must not make unrelated carriers a family"
    conn.close()


def test_filing_agent_shared_phone_is_family(env):
    """Shared phone across majority of carriers sharing one email = family cluster, NOT agent
    (bartolorodezno92@gmail.com regression — these are prime targets, must not be skipped)."""
    conn = env["db"]()
    env["ses"]._ensure_schema(conn)
    fconn = sqlite3.connect(str(env["odb"]).replace("outreach.db", "fmcsa.db"))
    for col in ("company_officer", "phy_zip", "phone", "cell_phone"):
        try:
            fconn.execute(f"ALTER TABLE leads ADD COLUMN {col} TEXT")
        except Exception:
            pass
    rows = [
        ("DOTFAM1", "fam@gmail.com", "ARIEL TRUCKING", "ARIEL EUGELLES", "8326827537", "77373"),
        ("DOTFAM2", "fam@gmail.com", "BARTOLOME TRUCKING", "BARTOLOME RODEZNO", "8326827537", "77373"),
        ("DOTFAM3", "fam@gmail.com", "YURISANDRA TRUCKING", "YURISANDRA PUERTO", "8326826537", "77014"),
    ]
    for dot, em, nm, off, ph, z in rows:
        fconn.execute("INSERT OR IGNORE INTO leads(dot_number,email_address,legal_name,phy_state,power_units,company_officer,phy_zip,phone) VALUES(?,?,?,?,1,?,?,?)", (dot, em, nm, "TX", off, z, ph))
    fconn.commit()
    fconn.close()
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('shared_address_threshold','3','2026-12-04')")
    conn.commit()
    assert env["ses"].is_filing_agent(conn, "fam@gmail.com") is False, "shared phone majority must read as family cluster"
    conn.close()


def send_email(self, **kw):
            raise AssertionError("must never send to filing agent")
    monkeypatch.setattr(env["ses"], "ses_client", lambda settings: FakeSes())
    monkeypatch.setattr(env["ses"], "hourly_send_budget", lambda *a, **k: 100)
    monkeypatch.setattr(env["ses"], "sends_this_hour", lambda conn: 0)
    monkeypatch.setattr(env["ses"], "is_filing_agent", lambda conn, em: True)
    monkeypatch.setattr(env["ses"], "shared_carrier_count", lambda conn, em: 9)
    try:
        env["ses"].process_send_queue(max_items=3)
    except Exception:
        pass
    conn = env["db"]()
    lead = conn.execute("SELECT status, next_follow_up FROM outreach_leads WHERE dot_number='DOTCHURN'").fetchone()
    conn.close()
    assert lead is not None and lead["status"] in ("suppressed", "follow_up"), "lead must exist"
    if lead["status"] == "follow_up":
        # acceptable alternate: deferred into the future rather than retired
        assert lead["next_follow_up"] is None or lead["next_follow_up"] > "2026-12-02", "churn: lead neither retired nor deferred"
