"""Suppression edge-case proofs (actual behavior)."""
import os
import sqlite3
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"

    fc = sqlite3.connect(str(fdb))
    fc.execute(
        "CREATE TABLE leads(dot_number TEXT, docket_number TEXT, legal_name TEXT, dba_name TEXT, company_officer TEXT, email_address TEXT, phone TEXT, cell_phone TEXT, power_units INTEGER, truck_units INTEGER, total_drivers INTEGER, classdef TEXT, carrier_operation TEXT, phy_street TEXT, phy_city TEXT, phy_state TEXT, phy_zip TEXT, phy_country TEXT, add_date TEXT, mcs150_date TEXT, authority_grant_date TEXT, authority_status TEXT, authority_type TEXT)"
    )
    fc.execute(
        "INSERT INTO leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES('DOT1','carrier@example.com','Test Carrier','TX',1)"
    )
    fc.commit()
    fc.close()

    import app.outreach as outreach
    import app.ses as ses
    import app.clock as clock

    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    outreach.init_outreach_db()
    c = ses.connect()
    ses._ensure_schema(c)
    c.close()

    # deterministic time/policy for dispatch fixtures
    clock.clock_override = datetime(2026, 6, 10, 16, 0, 0, tzinfo=timezone.utc)  # Wed 11:00am CT
    monkeypatch.setattr(ses, "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})
    monkeypatch.setattr(ses, "recipient_valid", lambda email: True)

    def db():
        c = sqlite3.connect(str(odb), timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=15000")
        return c

    yield {"odb": odb, "fdb": fdb, "db": db, "ses": ses, "outreach": outreach, "clock": clock}

    clock.clock_override = None


def seed_send(env, recipient="carrier@example.com", dot="DOT1", step=2, status="pending"):
    conn = env["db"]()
    ts = "2026-06-10 15:00:00"
    conn.execute(
        "INSERT INTO sent_messages(dot_number,recipient,subject,body,status,tracking_token,created_at) VALUES(?,?,?,?,?,?,?)",
        (dot, recipient, "subj", "body", "sent", "tok123", ts),
    )
    conn.execute(
        "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
        (dot, "follow_up", "main", "", ts, ts),
    )
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) VALUES(?,?,?,?,?,?,?,?,?)",
        (dot, recipient, "follow up", "body", status, "2020-01-01 00:00:00", ts, ts, step),
    )
    conn.commit()
    conn.close()
    from test_review import grant_synthetic_permission

    conn2 = env["db"]()
    grant_synthetic_permission(conn2, recipient)
    conn2.close()


def add_sender(conn):
    conn.execute(
        "INSERT OR REPLACE INTO sender_accounts(label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,provider) VALUES('t','ali@truck-provider.com','Ali','u','p','stan@truckprovider.com',200,1,'2026-06-10 10:00:00','ses')"
    )
    for k, v in [
        ("sender_email", "ali@truck-provider.com"),
        ("sender_name", "Ali"),
        ("region", "us-east-2"),
        ("public_base_url", "https://portal.truck-provider.com"),
        ("postal_address", "123 Test St"),
        ("send_window_start", "00:00"),
        ("send_window_end", "23:59"),
        ("send_weekdays_only", "0"),
    ]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, "2026-06-10 10:00:00"))
    conn.commit()


def test_unsubscribed_recipient_never_receives_any_campaign_mail_regardless_of_enrollment_state(env, monkeypatch):
    ses = env["ses"]
    seed_send(env)
    # simulate unsubscribe recorded (blocklist + do_not_contact) while enrollment/lead is still queued/follow_up
    conn = env["db"]()
    add_sender(conn)
    conn.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)",
                 ("carrier@example.com", "email", "unsubscribed", "2026-06-10 15:30:00"))
    # leave outreach_leads as follow_up to prove suppression is enforced even if status not flipped
    conn.commit()
    conn.close()

    calls = []

    class FakeSes:
        def send_email(self, **kw):
            calls.append(kw)
            return {"MessageId": "fake"}

    monkeypatch.setattr(ses, "ses_client", lambda settings: FakeSes())
    res = ses.process_send_queue(max_items=1)

    conn = env["db"]()
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    conn.close()
    assert not calls, "provider handoff happened for unsubscribed recipient"
    assert q["status"] == "cancelled"
    assert "suppressed" in (q["error"] or "").lower()
    assert res["items"][0]["status"] == "suppressed"

    # dispatch boundary also refuses (enrollment/sequence context not required)
    conn = env["db"]()
    dec = ses.dispatch_decision(conn, recipient="carrier@example.com", dot_number="DOT1", is_first_touch=False)
    conn.close()
    assert dec["allow"] is False
    assert dec["rule"] == "recipient_suppressed"


def test_suppression_survives_lead_reimport(env, monkeypatch):
    ses = env["ses"]
    seed_send(env)
    conn = env["db"]()
    add_sender(conn)
    conn.commit()
    conn.close()

    # unsubscribe/suppress the recipient
    email = ses.perform_unsubscribe("tok123")
    assert email == "carrier@example.com"

    # simulate lead re-import: FMCSA row reinserted/updated as a fresh import would
    conn = env["db"]()
    ses.ensure_fmcsa_attached(conn)
    conn.execute("DELETE FROM fmcsa.leads WHERE dot_number='DOT1'")
    conn.execute(
        "INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES('DOT1','carrier@example.com','Test Carrier Reimported','TX',1)"
    )
    # also simulate re-import creating a new outreach enrollment/queue row after suppression
    conn.execute(
        "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) VALUES(?,?,?,?,?,?,?,?,?)",
        ("DOT1", "carrier@example.com", "reimported touch", "body", "pending", "2020-01-01 00:00:00", "2026-06-10 16:00:00", "2026-06-10 16:00:00", 1),
    )
    conn.commit()
    conn.close()

    calls = []

    class FakeSes:
        def send_email(self, **kw):
            calls.append(kw)
            return {"MessageId": "fake"}

    monkeypatch.setattr(ses, "ses_client", lambda settings: FakeSes())
    ses.process_send_queue(max_items=1)

    conn = env["db"]()
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1' ORDER BY id DESC LIMIT 1").fetchone()
    blocked = conn.execute("SELECT reason FROM blocklist WHERE lower(value)=lower('carrier@example.com')").fetchone()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    reason = ses.recipient_is_suppressed(conn, "carrier@example.com")
    conn.close()

    assert not calls
    assert q["status"] == "cancelled"
    assert "suppressed" in (q["error"] or "").lower()
    assert blocked is not None
    assert lead["status"] == "do_not_contact"
    assert reason != ""  # central suppression oracle still blocks post-reimport


def test_do_not_contact_vs_suppressed_vs_bounced_semantics_never_overlap(env):
    ses = env["ses"]
    conn = env["db"]()
    ses.ensure_fmcsa_attached(conn)
    ts = "2026-06-10 15:00:00"
    # DNC lead (operator/status-driven) - no blocklist row, no bounce
    conn.execute("INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES('DOT_DNC','do_not_contact','main','',?,?)", (ts, ts))
    conn.execute("INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES('DOT_DNC','dnc@example.com','DNC Co','TX',1)")

    # Bounced recipient: permanent bounce records bounced_at and suppresses via blocklist+do_not_contact
    conn.execute("INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES('DOT_B','bounced@example.com','Bounced Co','TX',1)")
    conn.execute("INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES('DOT_B','follow_up','main','',?,?)", (ts, ts))
    conn.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at) VALUES('DOT_B','bounced@example.com','s','b','sent',?)", (ts,))
    conn.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('bounced@example.com','email','bounced',?)", (ts,))
    conn.execute("UPDATE sent_messages SET bounced_at=? WHERE dot_number='DOT_B'", (ts,))
    conn.execute("UPDATE outreach_leads SET status='do_not_contact',notes='bounced' WHERE dot_number='DOT_B'")

    # Filing-agent/shared-address "suppressed" status (distinct from DNC) - no blocklist required
    conn.execute("INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES('DOT_S','suppressed','main','filing agent',?,?)", (ts, ts))
    conn.execute("INSERT INTO fmcsa.leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES('DOT_S','shared@example.com','Shared Co','TX',1)")
    conn.commit()

    # actual semantics
    dnc_reason = ses.recipient_is_suppressed(conn, "dnc@example.com")
    bounced_reason = ses.recipient_is_suppressed(conn, "bounced@example.com")
    suppressed_status = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT_S'").fetchone()["status"]
    suppressed_blocked = ses.is_blocked(conn, "shared@example.com")
    suppressed_reason = ses.recipient_is_suppressed(conn, "shared@example.com")

    dnc_lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT_DNC'").fetchone()["status"]
    bounced_lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT_B'").fetchone()["status"]
    bounced_msg = conn.execute("SELECT bounced_at FROM sent_messages WHERE dot_number='DOT_B'").fetchone()["bounced_at"]
    conn.close()

    # do_not_contact is lead-status suppression (oracle reports lead status)
    assert dnc_lead == "do_not_contact"
    assert dnc_reason == "lead status: do_not_contact"

    # bounced is a delivery event (bounced_at) plus suppression artifacts (blocklist/lead DNC), not a 'bounced' lead status
    assert bounced_msg is not None
    assert bounced_lead == "do_not_contact"
    assert "blocklist" in bounced_reason

    # 'suppressed' is a distinct lead status used by filing-agent retirement; it is not the same as DNC/blocklist suppression
    assert suppressed_status == "suppressed"
    assert suppressed_status != "do_not_contact"
    assert suppressed_blocked is False
    assert suppressed_reason == ""  # no blocklist/complaint/lead-DNC signal for this address


def test_suppression_check_happens_at_dispatch_time_not_just_queue_time(env, monkeypatch):
    ses = env["ses"]
    seed_send(env)  # queued while clean
    conn = env["db"]()
    add_sender(conn)
    conn.commit()
    conn.close()

    # suppress AFTER queueing (race / post-queue unsubscribe)
    conn = env["db"]()
    conn.execute("INSERT OR IGNORE INTO blocklist(value,kind,reason,created_at) VALUES(?,?,?,?)",
                 ("carrier@example.com", "email", "unsubscribed", "2026-06-10 15:45:00"))
    conn.commit()
    conn.close()

    calls = []

    class FakeSes:
        def send_email(self, **kw):
            calls.append(kw)
            return {"MessageId": "fake"}

    monkeypatch.setattr(ses, "ses_client", lambda settings: FakeSes())
    # time matters: dispatch policy/window evaluated at send time; clock is pinned by fixture
    res = ses.process_send_queue(max_items=1)

    conn = env["db"]()
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    # no sent_messages created beyond the seeded one
    sent_count = conn.execute("SELECT COUNT(*) AS n FROM sent_messages WHERE dot_number='DOT1' AND status='sent'").fetchone()["n"]
    conn.close()

    assert not calls, "SES was called even though recipient became suppressed after queue time"
    assert q["status"] == "cancelled"
    assert q["error"] == "suppressed at send time"
    assert res["items"][0]["status"] == "suppressed"
    assert sent_count == 1
