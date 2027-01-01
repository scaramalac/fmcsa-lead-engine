"""Offline acceptance checks for scaramalac/fmcsa-lead-engine, master 0f10fe5.
Put this file in tests/ beside test_lifecycle_e2e.py. In a disposable checkout:
TZ=UTC AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_review.py -s
The assertions describe desired behavior. Red results expose gaps in the audited baseline.
No production database or live mail provider is required.
"""
import sqlite3
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import Request
from test_lifecycle_e2e import env  # reuse the repository's temporary DB fixture



def grant_all_fixture_leads(db, registry):
    """Targeted documented synthetic permission for every lead currently in the fixture registry —
    positive-path tests call this immediately before enrollment; negative fixtures never do,
    which keeps them isolated from grants exactly as the audit requires."""
    for r in registry.execute("select email_address from leads where email_address != ''").fetchall():
        grant_synthetic_permission(db, r[0])


def grant_synthetic_permission(db, contact: str, channel: str = "email") -> None:
    """Documented synthetic permission for positive-path tests (release acceptance criteria:
    'Positive-path tests use documented synthetic permission'). Source is honestly labeled —
    this never pretends to be recipient consent in production data."""
    from app.ses import now_iso
    ts = now_iso()
    db.execute(
        """INSERT OR REPLACE INTO recipient_permissions
        (contact, channel, purpose, status, source, proof_ref, effective_ts, created_at, updated_at)
        VALUES (?, ?, 'recruiting', 'affirmative', 'synthetic-test', 'offline-fixture', ?, ?, ?)""",
        (contact.lower(), channel, ts, ts, ts),
    )
    db.commit()


def grant_all_queued_synthetic(db) -> int:
    """Grant documented synthetic permission to every recipient currently in the send queue —
    the fixture-level precondition for positive-path send tests."""
    n = 0
    for row in db.execute("SELECT DISTINCT recipient FROM send_queue WHERE recipient != ''").fetchall():
        grant_synthetic_permission(db, row[0])
        n += 1
    return n


@pytest.fixture()
def audit(env, monkeypatch):
    s = env["ses"]
    db = s.connect()
    assert str(env["odb"]) == db.execute("pragma database_list").fetchone()[2]
    registry = sqlite3.connect(env["fdb"])
    registry.row_factory = sqlite3.Row
    registry.execute("update leads set email_address=lower(dot_number)||'@example.com'")
    registry.commit()
    calls = []

    class Provider:
        def send_email(self, **kw):
            calls.append(kw["Destination"]["ToAddresses"][0])
            return {"MessageId": f"fake-{len(calls)}"}

    def forbid(*a, **kw):
        pytest.fail("Real mail transport forbidden in offline audit")

    monkeypatch.setattr(s.smtplib, "SMTP", forbid)
    monkeypatch.setattr(s.smtplib, "SMTP_SSL", forbid)
    monkeypatch.setattr(s, "ses_client", lambda *a, **kw: Provider())
    monkeypatch.setattr(s, "mail_client", lambda *a, **kw: Provider())
    monkeypatch.setattr(s, "send_notification", lambda *a, **kw: True)
    monkeypatch.setattr(s, "recipient_valid", lambda *a: True)
    monkeypatch.setattr(s, "validate_domain_for_sending", lambda *a: (True, "ok"))
    monkeypatch.setattr(s, "domain_dead_no_mx", lambda *a: False)
    monkeypatch.setattr(s, "verify_mailbox", lambda *a: "valid")
    monkeypatch.setattr(s, "recipient_window", lambda *a: (True, None))
    # send-path endpoints now require an authenticated actor holding recruiter+ role
    # somewhere (endpoint tenant hardening) — the audit exercises send logic, not auth,
    # so the fixture authenticates honestly with a real membership row.
    import app.google_auth as ga
    monkeypatch.setattr(ga, "current_email", lambda req: "audit@example.org")
    db.execute("CREATE TABLE IF NOT EXISTS workspace_memberships(workspace_id INTEGER, user_email TEXT, role TEXT, created_at TEXT)")
    db.execute("INSERT OR IGNORE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(1, 'audit@example.org', 'owner', '2026-01-01T00:00:00')")
    db.commit()
    db.execute("update sender_accounts set provider='ses',sender_email='test@example.org'")
    db.commit()
    # full determinism: every time/policy-sensitive key pinned. followups especially —
    # sending_policy() resolves weekday/weekend in America/Los_Angeles wall-clock, so an
    # unpinned suite run on a weekend silently disables follow-up scheduling and the
    # positive-control starves (the Dec 21 CI flake). the send window is pinned fully
    # open for the same reason.
    s.save_settings(dict(sender_email="test@example.org", provider="ses",
                         postal_address="Test address", send_weekdays_only="0",
                         public_base_url="https://example.org", daily_limit="500",
                         sched_we_first_touch="1", sched_wd_first_touch="1",
                         sched_we_followup="1", sched_wd_followup="1",
                         send_window_start="00:00", send_window_end="23:59"))
    req = Request({"type":"http","method":"POST","path":"/","scheme":"https",
                   "headers":[(b"host",b"example.org")],"server":("example.org",443),
                   "query_string":b""})
    def prepare():
        registry.execute("delete from leads where dot_number!='A1'")
        registry.commit()
        # audit instruction: positive fixtures grant documented synthetic permission BEFORE
        # enrollment — strict intake checks need the positive case present upstream
        for r in registry.execute("select email_address from leads where email_address != ''").fetchall():
            grant_synthetic_permission(db, r[0])
        assert s.auto_queue_leads() == 1
        assert s.enqueue_due_funnel_steps(6) == 1
        db.execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z'")
        db.commit()
        grant_all_queued_synthetic(db)

    yield SimpleNamespace(s=s, db=db, reg=registry, calls=calls, req=req, prepare=prepare)
    registry.close()
    db.close()


def test_control_automatic_queue_to_fake_ses(audit):
    a = audit
    a.prepare()
    out = a.s.process_send_queue(1)
    assert a.calls == ["a1@example.com"], out
    assert a.db.execute("select status from send_queue").fetchone()[0] == "sent"


def test_control_worker_obeys_pause(audit):
    a = audit
    a.prepare()
    a.s.save_settings({"sending_paused":"1"})
    a.s.process_send_queue(1)
    assert not a.calls


@pytest.mark.parametrize("path", ["immediate", "manual_due"])
def test_global_pause_all_marketing_paths(audit, path):
    a = audit
    a.prepare()
    a.s.save_settings({"sending_paused":"1"})
    if path == "immediate":
        tid = a.db.execute("select template_id from send_queue").fetchone()[0]
        # A normal individual send has no existing pending duplicate.
        a.db.execute("delete from send_queue")
        a.db.commit()
        out = a.s.send_now({"dot_numbers":["A1"], "template_id":tid, "dry_run":False}, a.req)
    else:
        out = a.s.run_due_sending({"limit":1, "dry_run":False}, a.req)
    print(path, "submissions", len(a.calls), "reported sent", out.get("sent"))
    assert not a.calls


def test_pause_enrolled_campaign_before_dispatch(audit):
    a = audit
    a.s.ensure_campaigns_schema(a.db)
    a.db.execute("insert into campaigns(name,active,statuses_include) values('Test',1,'active')")
    a.db.commit()
    a.prepare()
    cid = a.db.execute("select campaign_id from outreach_leads where dot_number='A1'").fetchone()[0]
    assert cid
    a.db.execute("update campaigns set active=0 where id=?", (cid,))
    a.db.commit()
    a.s.process_send_queue(1)
    assert not a.calls


def test_changed_day_policy_rechecked_at_dispatch(audit):
    a = audit
    a.prepare()
    a.s.save_settings({"sched_we_first_touch":"0","sched_wd_first_touch":"0"})
    assert not a.s.sending_policy(a.db)["first_touch"]
    a.s.process_send_queue(1)
    assert not a.calls


def test_suspended_preference_persists(audit):
    a = audit
    a.s.save_settings({"send_status_suspended":"0"})
    assert not a.s.status_targeting_enabled(a.db, "suspended")


def test_preview_and_actual_withdrawn_only(audit):
    a = audit
    a.s.save_settings(dict(aq_share_active="0", aq_share_pending="0",
                           aq_share_inactive="0", aq_share_other="0", aq_share_withdrawn="100"))
    grant_all_fixture_leads(a.db, a.reg)
    sim = a.s.allocation_simulator(_force_compute=True)  # computation path — cache layer tested separately
    added = a.s.auto_queue_leads()
    print("projected", sim["total_projected"], "actual", added)
    assert sim["total_projected"] == added == 1


def test_failed_autoqueue_does_not_close_day(audit, monkeypatch):
    a = audit
    class Afternoon(datetime):
        @classmethod
        def utcnow(cls):
            return datetime.now().replace(hour=15)
    monkeypatch.setattr(a.s, "datetime", Afternoon)
    a.reg.execute("alter table leads rename to temporarily_unavailable")
    a.reg.commit()
    # Only isolate the unrelated post-enrollment housekeeping (tested separately).
    monkeypatch.setattr(a.s, "reengagement_sweep", lambda: 0)
    monkeypatch.setattr(a.s, "positive_escalation", lambda: 0)
    a.s.maybe_auto_queue()
    state = a.db.execute("select state from enrollment_runs order by id desc limit 1").fetchone()[0]
    guard = a.s.get_setting(a.db, "last_auto_queue_date")
    print("run", state, "last_auto_queue_date", guard)
    assert state == "FAILED"
    assert not guard


def test_queue_skips_unusable_first_24(audit):
    a = audit
    a.reg.execute("delete from leads where dot_number!='A1'")
    a.reg.commit()
    grant_all_fixture_leads(a.db, a.reg)
    assert a.s.auto_queue_leads() == 1
    a.db.execute("update outreach_leads set next_follow_up='2001-01-02'")
    for i in range(24):
        dot = f"BAD{i}"
        a.reg.execute("insert into leads(dot_number,email_address) values(?,?)", (dot, dot+"@example.com"))
        a.db.execute("""insert into outreach_leads(dot_number,status,sequence_id,current_step,
                    next_follow_up,created_at,updated_at) values(?,'queued',999,0,'2001-01-01','x','x')""", (dot,))
    a.reg.commit()
    a.db.commit()
    for i in range(24):
        grant_synthetic_permission(a.db, f"BAD{i}@example.com".lower())
    grant_synthetic_permission(a.db, "a1@example.com")
    attempts = [a.s.enqueue_due_funnel_steps(6) for _ in range(3)]
    print("enqueued per pass", attempts)
    assert a.db.execute("select count(*) from send_queue where dot_number='A1'").fetchone()[0] == 1


def test_qualify_with_full_registry_fields(audit):
    a = audit
    a.reg.execute("delete from leads where dot_number!='A1'")
    for column, value in dict(freight_tags='["cargo_flatbed_strong"]',
                              carrier_operation="Interstate", total_drivers="1",
                              authority_age_days="35", has_phone="1", contact_score="5").items():
        a.reg.execute(f"alter table leads add column {column} text")
        a.reg.execute(f"update leads set {column}=?", (value,))
    a.reg.commit()
    full = a.reg.execute("select * from leads").fetchone()
    score = a.s.qualification_score(a.db, full)["score"]
    assert score > 80
    a.s.save_settings({"qual_min_score":"80"})
    grant_all_fixture_leads(a.db, a.reg)
    added = a.s.auto_queue_leads()
    print("full score", score, "minimum 80", "enrolled", added)
    assert added == 1


def test_retry_after_provider_acceptance_uncertain(audit, monkeypatch):
    a = audit
    a.prepare()
    original = a.s.send_email
    def lost_response(*args, **kwargs):
        original(*args, **kwargs)
        raise TimeoutError("connection timeout after simulated acceptance")
    monkeypatch.setattr(a.s, "send_email", lost_response)
    a.s.process_send_queue(1)
    assert len(a.calls) == 1
    monkeypatch.setattr(a.s, "send_email", original)
    # Only accelerate an existing automatic retry, never change job state.
    a.db.execute("update send_queue set scheduled_at='2001-01-01T00:00:00Z' where status='pending'")
    a.db.commit()
    a.s.process_send_queue(1)
    print("simulated provider acceptances for one queue item", len(a.calls))
    assert len(a.calls) == 1


def test_provider_acceptance_matches_manual_due_record(audit):
    a = audit
    a.prepare()
    a.db.execute("delete from send_queue")
    a.db.commit()
    out = a.s.run_due_sending({"limit":1, "dry_run":False}, a.req)
    print("manual due", len(a.calls), "accepted,", out["sent"], "sent,", out["failed"], "failed",
          out["items"][0].get("error", ""))
    assert out["sent"] == len(a.calls) == 1
    assert a.db.execute("select provider_message_id from sent_messages where status='sent'").fetchone()[0] == "fake-1"


@pytest.mark.parametrize("name", ["reengagement_sweep", "positive_escalation"])
def test_daily_tasks_without_supplied_connection(audit, name):
    assert getattr(audit.s, name)() == 0


def test_reply_webhook_reaches_fake_transport(audit, monkeypatch):
    import urllib.request
    posted = []
    def fake(req, **kwargs):
        posted.append(req.full_url)
        return SimpleNamespace(read=lambda: b"ok")
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    audit.s.fire_webhook({"webhook_url":"https://example.org/events"}, "reply_received", {})
    assert posted == ["https://example.org/events"]


def test_weekly_limit_rechecked_at_dispatch(audit):
    a = audit
    a.prepare()
    a.s.save_settings({"max_weekly_per_lead":"1"})
    a.db.execute("""insert into sent_messages(dot_number,recipient,subject,body,status,created_at)
                  values('A1','a1@example.com','Earlier','Example','sent',?)""", (a.s.now_iso(),))
    a.db.commit()
    a.s.process_send_queue(1)
    assert not a.calls


def test_synthetic_bad_address_stays_blocked(audit):
    a = audit
    a.prepare()
    a.db.execute("insert into blocklist(value,kind,reason,created_at) values('a1@example.com','email','unsubscribe',?)", (a.s.now_iso(),))
    a.db.commit()
    a.s.process_send_queue(1)
    assert not a.calls
    assert a.db.execute("select status from send_queue").fetchone()[0] == "cancelled"


def test_preview_honors_daily_enrollment_ceiling(audit):
    a = audit
    a.s.save_settings({"auto_queue_daily":"1"})
    grant_all_fixture_leads(a.db, a.reg)
    preview = a.s.allocation_simulator(_force_compute=True)  # computation path — the invariant under test
    actual = a.s.auto_queue_leads()
    print("daily limit 1, preview", preview["total_projected"], "actual", actual)
    assert preview["total_projected"] == actual == 1


def test_control_original_allocation_regression(audit):
    """Original 70/15/10/5 case, 100 synthetic slots with sufficient inventory."""
    a = audit
    a.reg.execute("delete from leads")
    for st in ("Pending","Withdrawn"):
        a.reg.executemany("""insert into leads(dot_number,legal_name,email_address,phy_state,
            power_units,has_email,fit_category,qualifying_date,authority_status)
            values(?,?,?,'TX',1,1,'qualified','2026-12-01',?)""",
            [(st+str(i),st+str(i),st+str(i)+"@example.com",st) for i in range(100)])
    a.reg.commit()
    for st in ("Pending","Withdrawn"):
        for i in range(100):
            grant_synthetic_permission(a.db, (st+str(i)+"@example.com").lower())
    a.s.save_settings({"send_status_active":"0", "send_status_inactive":"0",
                       "aq_share_active":"70", "aq_share_pending":"15",
                       "aq_share_inactive":"10", "aq_share_other":"5",
                       "auto_queue_daily":"100", "aq_redistribute":"1"})
    a.s.auto_queue_leads()
    allocation = dict(a.db.execute("select substr(dot_number,1,1), count(*) from outreach_leads group by 1"))
    print("allocation by initial", allocation)
    assert allocation == {"P":75, "W":25}


def test_control_reputation_hold_defers_active_behind_unheld(audit):
    """Pre-dec-30 this pinned holds as hard exclusions. Operator directive dec 30: capacity
    never idles — held pools backfill remaining capacity after unheld pools are exhausted.
    Strict pin: with capacity scarce (1 slot), the enrolled lead is NEVER the held status —
    unheld priority wins; the hold also stays visible as a recorded restriction."""
    a = audit
    a.s.save_settings({"send_status_active":"1", "status_hold_active":"synthetic hold",
                       "auto_queue_daily": "1"})
    a.s.auto_queue_leads()
    assert a.s.get_setting(a.db,"send_status_active") == "1"
    enrolled = [r[0] for r in a.db.execute("select dot_number from outreach_leads").fetchall()]
    assert enrolled, "capacity must still be used despite the hold"
    assert not any(d in ("A1","A2") for d in enrolled), f"held active must defer to unheld inventory: {enrolled}"


def test_control_transient_error_records_retry(audit, monkeypatch):
    a = audit
    a.prepare()
    def temporary(*args, **kw):
        raise RuntimeError("421 temporary unavailability")
    monkeypatch.setattr(a.s, "send_email", temporary)
    a.s.process_send_queue(1)
    rec = a.db.execute("select status, error, scheduled_at from send_queue").fetchone()
    assert rec["status"] == "pending" and rec["error"] and rec["scheduled_at"] > a.s.now_iso()
    assert not a.calls


def test_campaign_selected_sequence_honored(audit):
    a = audit
    a.s.ensure_campaigns_schema(a.db)
    a.db.execute("insert into sequences(id,name,active,created_at,updated_at) values(888,'Alternate',1,'x','x')")
    a.db.execute("""insert into sequence_steps(sequence_id,step_order,channel,template_id)
                select 888,1,'email',id from templates where channel='email' and active=1 limit 1""")
    a.db.execute("insert into campaigns(name,active,statuses_include,sequence_id) values('Alternate',1,'active',888)")
    a.db.commit()
    grant_all_fixture_leads(a.db, a.reg)
    a.s.auto_queue_leads()
    r = a.db.execute("select campaign_id,sequence_id from outreach_leads where dot_number='A1'").fetchone()
    assert r["campaign_id"]
    assert r["sequence_id"] == 888


def test_sms_handler_resolves_settings(audit,monkeypatch):
    from app import outreach
    a = audit
    a.reg.execute("alter table leads add column phone text")
    a.reg.execute("alter table leads add column cell_phone text")
    a.reg.execute("update leads set cell_phone='2025550100' where dot_number='A1'")
    a.reg.commit()
    monkeypatch.setattr(a.s, "send_lead_sms", lambda *args, **kwargs: True)
    result = outreach.api_send_lead_sms({"dot_number":"A1", "body":"Synthetic test"})
    assert result["ok"]


@pytest.mark.parametrize("status", ["active","suspended"])
def test_hold_after_enrollment_never_stops_submission(audit, status):
    """Spec change jan 1 (operator directive, explicit and repeated): "even when some
    categories are on hold (auto or manual), the full daily available capacity should be
    used". authority holds are intake-priority signals only — they shape WHICH inventory
    fills capacity first (unheld newest-first), never WHETHER capacity is used. prior spec
    (hard stop) produced the dec31/jan1 mass-cancellation churn: planner filled held pools
    per the fill-always directive, send-time cancelled them, queue starved at 223/1501."""
    a = audit
    a.reg.execute("update leads set authority_status=? where dot_number='A1'", (status.title(),))
    a.reg.commit()
    a.prepare()
    a.s.save_settings({"status_hold_"+status:"review"})
    out = a.s.process_send_queue(1)
    print(status, "held after enrollment", "sent to provider", len(a.calls))
    assert a.calls, out


def test_clearing_hold_unparks_deferred_followups(audit):
    """Operator clears a reputation hold -> the follow-ups the hold deferred (+14d signature)
    become due today instead of sitting parked two weeks."""
    a = audit
    ts = a.s.now_iso()
    a.reg.execute("DELETE FROM leads")
    a.reg.execute("INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) VALUES('H1','hc','hc@example.com',1,'high_confidence',1,'active')")
    a.reg.commit()
    a.db.execute("DELETE FROM outreach_leads")
    a.db.execute("INSERT INTO outreach_leads(dot_number,status,current_step,next_follow_up,created_at,updated_at) VALUES('H1','follow_up',1,'2999-01-14',?,?)", (ts, ts))
    # the +14d hold-defer signature: 13 days out counts
    a.db.execute("UPDATE outreach_leads SET next_follow_up=substr(clockts('+14 days'),1,10) WHERE dot_number='H1'")
    # dec23 contract: release is record-based, not date-based — the fixture records the real
    # hold deferral exactly as the worker now does (original due date preserved for restore).
    a.db.execute("INSERT INTO hold_deferrals(hold_key,dot_number,queue_id,original_next_follow_up,created_at) VALUES('active','H1',0,'',?)", (ts,))
    a.db.commit()
    a.s.save_settings({"status_hold_active": ""})  # empty value = clearing the hold
    due = a.db.execute("SELECT next_follow_up FROM outreach_leads WHERE dot_number='H1'").fetchone()[0]
    today = a.s.now_iso()[:10]
    assert due == today, (due, today)
    print(f"hold-clear unparked deferred follow-up: due {due}")


def test_unrelated_deferred_leads_not_unparked(audit):
    """Leads parked for other reasons at the same +14d distance but DIFFERENT authority status
    stay parked when a hold on another status clears."""
    a = audit
    ts = a.s.now_iso()
    a.reg.execute("DELETE FROM leads")
    a.reg.execute("INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) VALUES('H2','hc2','hc2@example.com',1,'high_confidence',1,'withdrawn')")
    a.reg.commit()
    a.db.execute("DELETE FROM outreach_leads")
    a.db.execute("INSERT INTO outreach_leads(dot_number,status,current_step,next_follow_up,created_at,updated_at) VALUES('H2','follow_up',1,'2999-01-14',?,?)", (ts, ts))
    a.db.execute("UPDATE outreach_leads SET next_follow_up=substr(clockts('+14 days'),1,10) WHERE dot_number='H2'")
    a.db.commit()
    a.s.save_settings({"status_hold_active": ""})
    due = a.db.execute("SELECT next_follow_up FROM outreach_leads WHERE dot_number='H2'").fetchone()[0]
    today = a.s.now_iso()[:10]
    assert due != today, "wrong-status lead must stay parked"

def test_pinned_sender_never_substituted_when_unavailable(audit):
    """Multi-campaign integrity: a queue row pinned to a workspace-owned sender must use
    exactly that sender or defer. borrowing any other enabled account — even with capacity —
    would break workspace separation and bypass the campaign allowlist."""
    a = audit
    a.prepare()
    row = a.db.execute("SELECT id, sender_account_id FROM send_queue WHERE status='pending' LIMIT 1").fetchone()
    assert row, "fixture should produce one pending row"
    # pin to a sender that does not exist / is unusable while normal accounts have capacity
    a.db.execute("UPDATE send_queue SET sender_account_id=9999 WHERE id=?", (row[0],))
    a.db.commit()
    out = a.s.process_send_queue(1)
    assert a.calls == [], f"no provider call may happen when the pinned sender is unavailable — got {a.calls}"
    q = a.db.execute("SELECT status, error FROM send_queue WHERE id=?", (row[0],)).fetchone()
    assert q[0] == "pending" and "never substituted" in (q[1] or ""), f"row should defer pending, got {q[0]} {q[1]}"


def test_pinned_sender_used_exactly(audit):
    a = audit
    a.prepare()
    acct = a.db.execute("SELECT id FROM sender_accounts WHERE enabled=1 ORDER BY id LIMIT 1").fetchone()
    assert acct, "fixture needs an enabled sender"
    row = a.db.execute("SELECT id FROM send_queue WHERE status='pending' LIMIT 1").fetchone()
    a.db.execute("UPDATE send_queue SET sender_account_id=? WHERE id=?", (acct[0], row[0]))
    a.db.commit()
    out = a.s.process_send_queue(1)
    assert len(a.calls) == 1, f"pinned valid sender should send exactly once — got {a.calls}"
    sm = a.db.execute("SELECT sender_account_id FROM sent_messages ORDER BY id DESC LIMIT 1").fetchone()
    assert sm and int(sm[0]) == int(acct[0]), f"sent message must carry the pinned account, got {sm}"

