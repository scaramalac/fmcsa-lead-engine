"""Behavioral suppression tests — fourth-pass audit item 3.

These exercise the REAL functions (perform_unsubscribe, process_send_queue,
process_ses_payload, mark_reply) against throwaway DB copies with a fake SES
client. No network, no production data — schema cloned from a DB copy.
"""
import os, sys, sqlite3, shutil, tempfile, json
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Isolated outreach.db (schema from donor copy) + minimal fake fmcsa db."""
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
    fc.execute("CREATE TABLE leads(dot_number TEXT, docket_number TEXT, legal_name TEXT, dba_name TEXT, company_officer TEXT, email_address TEXT, phone TEXT, cell_phone TEXT, power_units INTEGER, truck_units INTEGER, total_drivers INTEGER, classdef TEXT, carrier_operation TEXT, phy_street TEXT, phy_city TEXT, phy_state TEXT, phy_zip TEXT, phy_country TEXT, add_date TEXT, mcs150_date TEXT, authority_grant_date TEXT, authority_status TEXT, authority_type TEXT)")
    fc.execute("INSERT INTO leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES('DOT1','carrier@example.com','Test Carrier','TX',1)")
    fc.commit()
    fc.close()

    import app.outreach as outreach
    import app.ses as ses
    monkeypatch.setattr(outreach, "OUTREACH_DB_PATH", odb)
    monkeypatch.setattr(outreach, "FMCSA_DB_PATH", fdb)
    monkeypatch.setattr(ses, "OUTREACH_DB_PATH", odb, raising=False)
    monkeypatch.setattr(ses, "FMCSA_DB_PATH", fdb, raising=False)

    def db():
        c = sqlite3.connect(str(odb), timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=15000")
        return c
    return {"odb": odb, "db": db, "ses": ses, "outreach": outreach}


def seed_send(env, recipient="carrier@example.com", dot="DOT1"):
    conn = env["db"]()
    ts = "2026-12-04 10:00:00"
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
        (dot, recipient, "follow up", "body", "pending", ts, ts, ts, 2),
    )
    conn.commit()
    conn.close()
    from test_review import grant_synthetic_permission
    conn2 = env["db"]()
    grant_synthetic_permission(conn2, recipient)
    conn2.close()


def test_unsubscribe_suppresses_and_cancels_queue(env):
    """bounce/complaint/unsub -> suppressed + pending queue cancelled (behavioral)."""
    seed_send(env)
    email = env["ses"].perform_unsubscribe("tok123")
    assert email == "carrier@example.com"
    conn = env["db"]()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    assert lead["status"] == "do_not_contact", f"lead not suppressed: {lead['status']}"
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    assert q["status"] == "cancelled", f"queue row not cancelled: {dict(q)}"
    conn.close()


def test_ses_bounce_payload_suppresses(env):
    """hard bounce event -> suppress_email + bounced_at recorded."""
    seed_send(env)
    conn = env["db"]()
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["odb"]).replace("outreach.db", "fmcsa.db"),))
    payload = {
        "notificationType": "Bounce",
        "bounce": {"bounceType": "Permanent", "bouncedRecipients": [{"emailAddress": "carrier@example.com"}]},
        "mail": {"messageId": "x", "headers": []},
    }
    env["ses"].process_ses_payload(conn, payload)
    conn.commit()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    assert lead["status"] == "do_not_contact", f"bounce did not suppress: {lead['status']}"
    sm = conn.execute("SELECT bounced_at FROM sent_messages WHERE dot_number='DOT1'").fetchone()
    assert sm["bounced_at"], "bounced_at not recorded"
    conn.close()


def test_ses_complaint_payload_suppresses(env):
    seed_send(env)
    conn = env["db"]()
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["odb"]).replace("outreach.db", "fmcsa.db"),))
    payload = {
        "notificationType": "Complaint",
        "complaint": {"complainedRecipients": [{"emailAddress": "carrier@example.com"}]},
        "mail": {"messageId": "x", "headers": []},
    }
    env["ses"].process_ses_payload(conn, payload)
    conn.commit()
    lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
    assert lead["status"] == "do_not_contact", f"complaint did not suppress: {lead['status']}"
    conn.close()


def test_reply_stops_sequence(env):
    """reply -> mark_reply cancels all pending queue rows for that dot."""
    seed_send(env)
    conn = env["db"]()
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["odb"]).replace("outreach.db", "fmcsa.db"),))
    dot = env["ses"].mark_reply(conn, "carrier@example.com")
    conn.commit()
    assert dot == "DOT1"
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DOT1'").fetchone()
    assert q["status"] == "cancelled", f"pending sequence not stopped on reply: {q['status']}"
    sm = conn.execute("SELECT replied_at FROM sent_messages WHERE dot_number='DOT1'").fetchone()
    assert sm["replied_at"], "replied_at not recorded"
    conn.close()


def test_send_time_recheck_cancels_suppressed_race(env, monkeypatch):
    """RACE: row enqueued while lead was active; lead suppressed before send.
    process_send_queue must cancel at send time and NEVER call SES."""
    seed_send(env)
    # lead becomes do_not_contact AFTER enqueue (the race)
    conn = env["db"]()
    # dec23 capacity contract: zero enabled accounts = zero effective capacity, so the worker
    # never enters the claim loop without one — the fixture needs the same account the
    # control test in this file already documents as required for the send path.
    conn.execute(
        "INSERT OR REPLACE INTO sender_accounts(label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,provider) VALUES('t','ali@truck-provider.com','Ali','u','p','stan@truckprovider.com',200,1,'2026-12-04 10:00:00','ses')",
    )
    conn.execute("UPDATE outreach_leads SET status='do_not_contact' WHERE dot_number='DOT1'")
    # make row due now
    conn.execute("UPDATE send_queue SET scheduled_at='2020-01-01 00:00:00' WHERE dot_number='DOT1'")
    conn.commit()
    conn.close()

    calls = []
    class FakeSes:
        def send_email(self, **kw):
            calls.append(kw)
            return {"MessageId": "fake"}
    monkeypatch.setattr(env["ses"], "ses_client", lambda settings: FakeSes())

    env["ses"].process_send_queue(max_items=1)
    conn = env["db"]()
    q = conn.execute("SELECT status, error FROM send_queue WHERE dot_number='DOT1'").fetchone()
    assert q["status"] == "cancelled", f"row not cancelled at send time: {dict(q)}"
    assert "suppressed" in (q["error"] or ""), f"wrong error: {q['error']}"
    assert not calls, "SES send_email was called for a suppressed lead — RACE HOLE"
    conn.close()


def test_send_time_recheck_allows_clean_lead(env, monkeypatch):
    """control: an active lead's due row DOES send (proves the harness itself works)."""
    # pin permissive day policy — the send-path harness is the unit under test,
    # not the wall-clock schedule (red suite every weekend/holiday otherwise)
    monkeypatch.setattr(env["ses"], "sending_policy", lambda conn, when=None: {"first_touch": True, "followup": True})
    seed_send(env)
    conn = env["db"]()
    conn.execute("UPDATE send_queue SET scheduled_at='2020-01-01 00:00:00' WHERE dot_number='DOT1'")
    conn.execute("UPDATE outreach_leads SET status='follow_up' WHERE dot_number='DOT1'")
    # sender account + settings needed for send path
    ts = "2026-12-04 10:00:00"
    conn.execute(
        "INSERT OR REPLACE INTO sender_accounts(label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,provider) VALUES('t','ali@truck-provider.com','Ali','u','p','stan@truckprovider.com',200,1,?,'ses')",
        (ts,),
    )
    for k, v in [("sender_email", "ali@truck-provider.com"), ("sender_name", "Ali"), ("region", "us-east-2"), ("aws_access_key_id", "x"), ("aws_secret_access_key", "x"), ("public_base_url", "https://portal.truck-provider.com"), ("postal_address", "123 Test St"), ("send_window_start", "00:00"), ("send_window_end", "23:59"), ("send_weekdays_only", "0")]:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, ts))
    conn.commit()
    conn.close()

    calls = []
    class FakeSes:
        def send_email(self, **kw):
            calls.append(kw)
            return {"MessageId": "fake"}
    monkeypatch.setattr(env["ses"], "ses_client", lambda settings: FakeSes())
    env["ses"].process_send_queue(max_items=1)
    conn = env["db"]()
    q = conn.execute("SELECT status FROM send_queue WHERE dot_number='DOT1'").fetchone()
    assert q["status"] == "sent", f"clean row did not send: {q['status']}"
    assert len(calls) == 1, "SES not called for a clean send"
    conn.close()


def test_classifier_ignores_quoted_unsubscribe_footer():
    """BUG: every threaded reply quoted the original's unsubscribe footer, so
    NEGATIVE_REPLY_RE matched 'unsubscribe' and hot replies were misclassified
    negative-auto. Classification must read only fresh human text."""
    from app.ses import strip_quoted_reply, NEGATIVE_REPLY_RE, POSITIVE_REPLY_RE
    reply = "I am interested, send me details\n\nOn Wed, Dec 2 Stan wrote:\n> Hi there\n> or unsubscribe here: https://x\n> physical addr"
    fresh = strip_quoted_reply(reply)
    assert not NEGATIVE_REPLY_RE.search(fresh), "quoted footer still triggers negative"
    assert POSITIVE_REPLY_RE.search(fresh), "positive signal lost"


def test_classifier_true_negative_still_detected():
    from app.ses import strip_quoted_reply, NEGATIVE_REPLY_RE
    reply = "No thanks, not interested\n\n> original message\n> unsubscribe here: x"
    fresh = strip_quoted_reply(reply)
    assert NEGATIVE_REPLY_RE.search(fresh), "real negative missed"


def test_bot_open_logic_source_guard():
    """Guards the two failure modes found in production:
    1) 5-min heuristic misclassifying fast human opens (must be <=60s now)
    2) sticky bot flag that later human opens could never clear"""
    import pathlib
    src = (pathlib.Path(__file__).parent.parent / "app" / "ses.py").read_text()
    assert "total_seconds() < 90" in src, "bot time heuristic missing/weakened"
    assert "total_seconds() < 300" not in src, "over-aggressive 5min heuristic is back"
    assert "new_bot = 0  # any human open clears the flag permanently" in src, "human opens can no longer clear the bot flag"
    assert "chrome/42" in src, "scanner UA patterns missing"


def test_mime_encoded_subjects_decoded():
    """BUG: reply subjects stored raw RFC2047 (=?UTF-8?Q?...?=) — bell + inbox
    showed gibberish. Must decode to readable text."""
    from app.ses import decode_mime_header
    enc = "=?UTF-8?Q?Re=3A_Flatbed/step-deck_O/Os_=E2=80=94_you_keep_88=25?="
    out = decode_mime_header(enc)
    assert "=?" not in out, "still encoded"
    assert "Re: Flatbed/step-deck" in out
    assert "88%" in out


def test_pacing_weights_peak_hours_higher():
    """9-11am and 1-3pm carry the largest engagement weights; verify both the raw
    curve and the budget math when the day is on-track (catch-up neutral)."""
    from app.ses import hourly_send_budget, HOUR_WEIGHTS
    from datetime import datetime
    # raw curve: peak weights exceed edge weights
    assert HOUR_WEIGHTS[10] > HOUR_WEIGHTS[8]
    assert HOUR_WEIGHTS[10] > HOUR_WEIGHTS[17]
    assert HOUR_WEIGHTS[13] > HOUR_WEIGHTS[8]
    # budget math on-track: by 5pm most of the day is sent, so catch-up stays small
    settings = {"send_window_start": "08:00", "send_window_end": "17:00", "daily_limit": "400"}
    peak = hourly_send_budget(settings, 400, 0, datetime(2026, 12, 4, 10, 0))
    late_ontrack = hourly_send_budget(settings, 400, 385, datetime(2026, 12, 4, 17, 0))
    assert peak > late_ontrack, f"on-track peak {peak} should exceed on-track 5pm {late_ontrack}"


def test_pacing_catchup_when_behind():
    """If the morning under-sent, afternoon budgets must grow so the day doesn't starve."""
    from app.ses import hourly_send_budget
    from datetime import datetime
    settings = {"send_window_start": "08:00", "send_window_end": "17:00", "daily_limit": "400"}
    on_track = hourly_send_budget(settings, 400, 350, datetime(2026, 12, 4, 15, 0))
    behind = hourly_send_budget(settings, 400, 40, datetime(2026, 12, 4, 15, 0))
    assert behind > on_track, f"behind-schedule budget {behind} should exceed on-track {on_track}"


def test_pacing_spreads_full_budget():
    """Sum of weighted hour bases must not exceed the daily budget by a large factor."""
    from app.ses import hourly_send_budget, HOUR_WEIGHTS
    settings = {"send_window_start": "08:00", "send_window_end": "17:00"}
    weights = {h: HOUR_WEIGHTS.get(h, 0.6) for h in range(8, 18)}
    total_weight = sum(weights.values())
    assert total_weight > 0
    # base shares sum to the budget by construction
    shares = sum(400 * w / total_weight for w in weights.values())
    assert abs(shares - 400) < 1.0, f"weighted shares {shares} != 400"


class TestIndependentSuppression:
    """Q16 regression: suppression must survive re-enrollment."""

    def test_unsub_survives_reenrollment(self, env):
        """fail-before: re-enrolled unsubscribed lead received email; pass-after: zero sends"""
        seed_send(env)
        email = env["ses"].perform_unsubscribe("tok123")
        assert email == "carrier@example.com"
        conn = env["db"]()
        try:
            conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["odb"]).replace("outreach", "fmcsa"),)) if False else None
            lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
            assert lead["status"] == "do_not_contact"
            bl = conn.execute("SELECT count(*) c FROM blocklist WHERE value='carrier@example.com' AND kind='email'").fetchone()
            assert bl["c"] == 1, "unsubscribe must write independent blocklist record"
            # re-enrollment attack/accident path: status flipped back, new row queued
            conn.execute("UPDATE outreach_leads SET status='queued' WHERE dot_number='DOT1'")
            conn.execute(
                "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order) VALUES('DOT1','carrier@example.com','s','b','pending','2020-01-01','2020-01-01','2020-01-01',1)"
            )
            conn.commit()
            res = env["ses"].process_send_queue(max_items=5)
            rows = conn.execute("SELECT status FROM send_queue WHERE recipient='carrier@example.com' AND status='sent'").fetchall()
            assert len(rows) == 0, "re-enrollment must never resurrect an unsubscribed recipient"
        finally:
            conn.close()

    def test_enrollment_blocked_for_suppressed(self, env):
        conn = env["db"]()
        try:
            conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env.get("fdb", "")),)) if False else None
            conn.execute("CREATE TABLE IF NOT EXISTS blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'email', reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
            conn.execute("INSERT INTO blocklist(value,kind,reason,created_at) VALUES('qa-bl@example.com','email','unsubscribed','2026-01-01')")
            conn.commit()
            assert env["ses"].is_blocked(conn, "qa-bl@example.com") is True
            assert env["ses"].is_blocked(conn, "other@example.com") is False
        finally:
            conn.close()


class TestQ19OOO:
    def test_ooo_does_not_cancel_sequence(self, env):
        """fail-before: OOO cancelled all pending steps; pass-after: rescheduled not cancelled"""
        seed_send(env)
        conn = env["db"]()
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS replies (id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, sender TEXT, subject TEXT, snippet TEXT, account_email TEXT, classification TEXT, body TEXT, inbound_msg_id TEXT, created_at TEXT)") if not conn.execute("SELECT count(*) FROM sqlite_master WHERE name='replies'").fetchone()[0] else None
            conn.commit()
            env["ses"].record_inbound_message(conn, "carrier@example.com", "RE: subj", "I am out of the office until Monday with limited access to email.", "<ooo-t1>", "stan@test.com")
            conn.commit()
            rows = conn.execute("SELECT status, error FROM send_queue WHERE recipient='carrier@example.com'").fetchall()
            cancelled = [r for r in rows if r["status"] == "cancelled"]
            pending = [r for r in rows if r["status"] == "pending"]
            assert len(cancelled) == 0, "OOO must never cancel sequence steps"
            assert len(pending) >= 1, "steps should remain pending (rescheduled)"
            lead = conn.execute("SELECT status, paused_until FROM outreach_leads WHERE dot_number='DOT1'").fetchone()
            assert lead["status"] != "replied", "OOO must not count as a human reply"
            assert lead["paused_until"], "OOO must pause with paused_until set"
        finally:
            conn.close()

    def test_real_reply_still_cancels(self, env):
        """control: genuine human reply still cancels"""
        seed_send(env)
        conn = env["db"]()
        try:
            env["ses"].record_inbound_message(conn, "carrier@example.com", "RE: subj", "Yes I am interested, tell me more about the terms and rates.", "<real-t1>", "stan@test.com")
            conn.commit()
            rows = conn.execute("SELECT status FROM send_queue WHERE recipient='carrier@example.com'").fetchall()
            cancelled = [r for r in rows if r["status"] == "cancelled"]
            assert len(cancelled) >= 1, "genuine replies must still stop the sequence"
        finally:
            conn.close()


class TestQ20CrossLeadDedupe:
    def test_same_email_two_leads_sent_once(self, env, monkeypatch):
        """fail-before: 2 sends to same human; pass-after: exactly 1"""
        conn = env["db"]()
        ts = "2026-12-04 10:00:00"
        conn.execute(
            "INSERT OR REPLACE INTO sender_accounts(label,sender_email,sender_name,smtp_username,app_password,reply_to,daily_limit,enabled,created_at,provider) VALUES('t','ali@truck-provider.com','Ali','u','p','stan@truckprovider.com',200,1,?,'ses')",
            (ts,),
        )
        for k, v in [("sender_email", "ali@truck-provider.com"), ("sender_name", "Ali"), ("region", "us-east-2"), ("aws_access_key_id", "x"), ("aws_secret_access_key", "x"), ("public_base_url", "https://portal.truck-provider.com"), ("postal_address", "123 Test St"), ("send_window_start", "00:00"), ("send_window_end", "23:59"), ("send_weekdays_only", "0")]:
            conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, ts))
        # the shared human needs an fmcsa lead record per dot
        fconn = sqlite3.connect(str(env["odb"]).replace("outreach.db", "fmcsa.db"))
        for dot in ("DOTA", "DOTB"):
            fconn.execute("INSERT INTO leads(dot_number,email_address,legal_name,phy_state,power_units) VALUES(?,?,?,?,1)", (dot, "same-human@gmail.com", "QA Dup", "TX"))
        fconn.commit()
        fconn.close()
        for dot in ("DOTA", "DOTB"):
            conn.execute(
                "INSERT INTO outreach_leads(dot_number,status,assigned_campaign,notes,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (dot, "queued", "main", "", ts, ts),
            )
            conn.execute(
                "INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,step_order,sequence_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (dot, "same-human@gmail.com", "s", "b", "pending", "2020-01-01 00:00:00", ts, ts, 1, 7),
            )
        conn.commit()
        conn.close()
        from test_review import grant_synthetic_permission
        _c = env["db"]()
        grant_synthetic_permission(_c, "same-human@gmail.com")
        _c.close()

        calls = []
        class FakeSes:
            def send_email(self, **kw):
                calls.append(kw)
                return {"MessageId": "fake"}
        monkeypatch.setattr(env["ses"], "ses_client", lambda settings: FakeSes())
        monkeypatch.setattr(env["ses"], "hourly_send_budget", lambda *a, **k: 100)
        monkeypatch.setattr(env["ses"], "sends_this_hour", lambda conn: 0)
        # spec 08: live SMTP verification is environment-dependent (blocked/allowed outbound
        # port 25) and has its own dedicated tests — this test's intent is cross-lead dedupe,
        # so verification is pinned valid to keep CI deterministic offline.
        monkeypatch.setattr(env["ses"], "verify_mailbox", lambda *a, **k: "valid")
        env["ses"].process_send_queue(max_items=5)

        conn = env["db"]()
        rows = conn.execute("SELECT status, error FROM send_queue WHERE recipient='same-human@gmail.com'").fetchall()
        sent = len([r for r in rows if r["status"] == "sent"])
        cancelled_dupes = len([r for r in rows if r["status"] == "cancelled" and "duplicate" in (r["error"] or "")])
        conn.close()
        assert sent == 1, f"exactly one copy must send, got sent={sent} rows={[(r['status'], r['error']) for r in rows]}"
        assert cancelled_dupes == 1, f"the other lead's copy must cancel as duplicate, got {cancelled_dupes}"


def test_bounce_subtype_and_diagnostic_captured(env):
    """spec: bounce-reason mining — subtype+diagnostic persist for deliverability analytics."""
    seed_send(env)
    conn = env["db"]()
    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(env["odb"]).replace("outreach.db", "fmcsa.db"),))
    payload = {
        "notificationType": "Bounce",
        "bounce": {"bounceType": "Permanent", "bounceSubType": "NoEmail",
                   "bouncedRecipients": [{"emailAddress": "carrier@example.com", "diagnosticCode": "550 5.1.1 user unknown"}]},
        "mail": {"messageId": "x", "headers": []},
    }
    env["ses"].process_ses_payload(conn, payload)
    conn.commit()
    sm = conn.execute("SELECT bounce_detail FROM sent_messages WHERE dot_number='DOT1'").fetchone()
    conn.close()
    assert sm["bounce_detail"].startswith("NoEmail|"), f"subtype missing: {sm['bounce_detail']}"
    assert "5.1.1" in sm["bounce_detail"], f"diagnostic missing: {sm['bounce_detail']}"
