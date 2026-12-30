"""Synthetic functional checks for PR #3, reviewed at 7367446.

Place beside test_review.py, test_fmcsa_release.py and test_broadcast_identity.py.
Run from a disposable checkout with the project's test dependencies installed.
TZ=UTC AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_fmcsa_dec23.py
Uses isolated databases, local test doubles and the prior suite's offline guard.
No live sends, provider checks, domain lookups or production data are required.
Some tests intentionally fail on the reviewed commit. Adapt field names to a
documented replacement contract without weakening the behavioral requirements.
"""
from datetime import datetime, timedelta
import pytest

from test_review import audit, env, grant_synthetic_permission  # noqa: F401
from test_fmcsa_release import offline  # noqa: F401


def single(a, status="active", address="driver@example.com"):
    a.reg.execute("DELETE FROM leads WHERE dot_number!='A1'")
    a.reg.execute("UPDATE leads SET authority_status=?,email_address=?", (status, address))
    a.reg.commit()
    grant_synthetic_permission(a.db, address)


@pytest.mark.parametrize("key", ["discontinued", "cancelled", "unknown"])
@pytest.mark.parametrize("selected", [True, False], ids=["only-selected", "explicitly-disabled"])
def test_selection_reaches_enrollment(audit, key, selected):
    a = audit
    single(a, key)
    settings = {"send_status_" + k: "0" for k in a.s.AUTHORITY_STATUSES}
    settings.update({"send_status_" + key: "1" if selected else "0",
                     "send_status_other": "0" if selected else "1",
                     "aq_share_active": "0", "aq_share_inactive": "0",
                     "aq_share_pending": "0", "aq_share_other": "100"})
    a.s.save_settings(settings)
    assert a.s.status_targeting_enabled(a.db, key) == selected
    assert a.s.status_targeting_enabled(a.db, "other") != selected
    n = a.s.auto_queue_leads()
    actual = a.db.execute("SELECT count(*) FROM outreach_leads WHERE dot_number='A1'").fetchone()[0]
    # Operator directive dec 30: capacity never idles — when the only inventory sits in an
    # explicitly-disabled status, it backfills as fallback rather than the day going idle.
    # What the switch still controls is PRIORITY (unheld pools fill first), which this
    # single-carrier fixture cannot observe; strict ordering pins live in
    # tests/test_held_fallback_fill.py.
    assert (n, actual) == (1, 1), (key, selected, n, actual)


@pytest.mark.parametrize("bounces", [0, 1, 2])
def test_shared_mail_provider_keeps_unrelated_mailboxes_separate(audit, bounces):
    a = audit
    # Provider classification uses the domain. No network calls are made.
    single(a, address="offline-eligible-001@gmail.com")
    for i in range(bounces):
        a.db.execute("""INSERT INTO sent_messages(dot_number,recipient,subject,body,status,
                    created_at,bounced_at) VALUES(?,?,'test','test','sent',
                    '2020-01-01T00:00:00Z','2020-01-02T00:00:00Z')""",
                     (f"OLD{i}", f"offline-old-{i}@gmail.com"))
    a.db.commit()
    added = a.s.auto_queue_leads()
    assert added == 1, (bounces, added)
    assert a.db.execute("SELECT dot_number FROM outreach_leads").fetchone()[0] == "A1"


def test_hold_release_leaves_independent_due_date_intact(audit):
    a = audit
    single(a)
    a.s.save_settings({"status_hold_active": '{"reason":"fixture pause"}'})
    a.db.execute("""INSERT INTO outreach_leads(dot_number,status,current_step,next_follow_up,
                 notes,created_at,updated_at) VALUES('A1','follow_up',1,substr(clockts('+14 days'),1,10),
                 'Carrier requested a later call', clockts(),clockts())""")
    a.db.commit()
    def due():
        return a.db.execute("SELECT next_follow_up FROM outreach_leads WHERE dot_number='A1'").fetchone()[0]
    before = due()
    a.s.save_settings({"status_hold_active": ""})
    assert due() == before, (before, due())


def test_cleared_hold_is_not_a_current_restriction(audit):
    a = audit
    a.s.save_settings({"status_hold_active": '{"reason":"fixture pause"}'})
    a.s.save_settings({"status_hold_active": ""})
    holds = a.s.volume_diagnostic_api(7)["stages"]["reputation_authority_holds"]
    assert not holds, holds


def test_missing_grant_is_never_labeled_affirmative(audit):
    a = audit
    assert a.db.execute("SELECT count(*) FROM recipient_permissions").fetchone()[0] == 0
    preview = a.s.permission_impact_preview()
    stages = a.s.volume_diagnostic_api(7)["stages"]
    # This does not dictate the policy. Eligibility and evidence are different counts.
    assert stages["permission_eligible_affirmative"] == 0, (stages["permission_eligible_affirmative"], preview["impact_summary"])


def test_all_accounts_disabled_means_zero_effective_capacity(audit):
    a = audit
    a.db.execute("UPDATE sender_accounts SET enabled=0")
    a.db.commit()
    s = a.s.volume_diagnostic_api(7)["stages"]
    assert s["effective_daily_capacity"] == 0, (s["raw_sender_limits_sum"], s["effective_daily_capacity"])


@pytest.mark.parametrize("days", [7, 30, 90])
def test_window_total_matches_daily_series(audit, monkeypatch, days):
    from app import clock, volume_diagnostic
    fixed = datetime(2026, 12, 23, 12, 0, 0)
    class Frozen(datetime):
        @classmethod
        def utcnow(cls):
            return fixed
    monkeypatch.setattr(clock, "clock_override", fixed)
    monkeypatch.setattr(volume_diagnostic, "datetime", Frozen)
    a = audit
    for idx, at in enumerate([fixed - timedelta(hours=1), fixed - timedelta(days=days, hours=-1)]):
        a.db.execute("""INSERT INTO sent_messages(dot_number,recipient,subject,body,status,created_at)
                     VALUES(?,'test@example.com','s','b','sent',?)""",
                     (str(idx), at.strftime("%Y-%m-%dT%H:%M:%SZ")))
    a.db.commit()
    r = a.s.volume_diagnostic_api(days)
    total = r["stages"]["sent_messages_in_window"]
    series = sum(row["confirmed_sent"] for row in r["daily"])
    assert total == series and series > 0, (days, total, series)


@pytest.mark.parametrize("mode", ["correct", "wrong-target", "unknown-selector"])
def test_configuration_evidence_for_ses_dkim(monkeypatch, mode):
    from app import deliverability as d
    selectors = [] if mode == "unknown-selector" else ["fixture"]
    monkeypatch.setattr(d, "ses_dkim_tokens", lambda domain: selectors)
    def fake_txt(name):
        return ["v=DKIM1; p=fixture"] if name == "google._domainkey.example.com" else []
    monkeypatch.setattr(d, "dns_txt", fake_txt)
    target = "fixture.dkim.amazonses.com." if mode == "correct" else "wrong.example.net."
    monkeypatch.setattr(d, "dns_cname", lambda name: [target])
    result = d.check_domain_auth("example.com")
    assert (result["dkim"] == "pass") == (mode == "correct"), result


def test_repeated_broadcast_after_acceptance_preserves_identity(audit):
    from test_broadcast_identity import _setup
    from app.outreach import create_broadcast
    a = audit
    db, template, _ = _setup(a)
    grant_synthetic_permission(db, "bc@example.com")
    db.execute("UPDATE outreach_leads SET tags='fixture-group' WHERE dot_number='B1'")
    db.commit()
    # Membership remains stable after the worker changes the lead status to contacted.
    # If job IDs are introduced, reuse the identical job and idempotency key both times.
    def submit():
        return create_broadcast(a.req, {"template_id": template, "audience": "tag", "tag": "fixture-group"})
    assert submit()["queued"] == 1
    expected = db.execute("SELECT logical_id FROM send_queue WHERE step_order=98").fetchone()[0]
    assert expected
    a.s.process_send_queue(1)
    assert a.calls == ["bc@example.com"]
    first = db.execute("SELECT logical_id FROM send_attempts WHERE outcome='accepted'").fetchone()
    # The same request is retried by the operator after the provider accepted.
    queued = submit()["queued"]
    a.s.process_send_queue(1)
    assert (first[0], queued, len(a.calls)) == (expected, 0, 1), (expected, first[0], queued, a.calls)


@pytest.mark.parametrize("key,raw", [
    ("active", "Active"), ("pending", "Pending"), ("inactive", "Inactive"),
    ("withdrawn", "Withdrawn"), ("revoked", "Revoked"), ("suspended", "Suspended"),
    ("none", ""), ("other", "Fixture_unmapped_status"),
])
def test_single_status_positive_controls(audit, key, raw):
    a = audit
    single(a, raw)
    settings = {"send_status_" + k: "0" for k in a.s.AUTHORITY_STATUSES}
    settings["send_status_" + key] = "1"
    for group in ("active", "pending", "inactive", "other"):
        settings["aq_share_" + group] = "100"
    a.s.save_settings(settings)
    assert a.s.auto_queue_leads() == 1, key
    assert a.db.execute("SELECT dot_number FROM outreach_leads").fetchone()[0] == "A1"


def test_positive_control_valid_grant_counts_once(audit):
    a = audit
    single(a)
    stats = a.s.volume_diagnostic_api(7)["stages"]
    assert stats["permission_eligible_affirmative"] == 1


def test_positive_control_active_sender_respects_global_ceiling(audit):
    a = audit
    a.s.save_settings({"daily_limit": "15"})
    assert a.s.volume_diagnostic_api(7)["stages"]["effective_daily_capacity"] == 15


def test_activation_median_for_an_even_cohort(audit):
    from app.profitability import profitability_report
    a = audit
    for dot, end in (("A1", "2026-11-03"), ("A2", "2026-11-11")):
        for kind, day in (("signed", "2026-11-01"), ("activated", end)):
            a.db.execute("""INSERT INTO recruiting_facts(dot_number,event_kind,event_date,source,
                         dedupe_key,created_at) VALUES(?,?,?,'test',?,?)""",
                         (dot, kind, day, dot + kind, day))
    a.db.commit()
    result = profitability_report(a.db)
    assert result["activated"] == 2
    assert result["median_activation_days"] == 6, result["median_activation_days"]


def test_campaign_economics_exclude_unrelated_enrollments(audit):
    from app.profitability import profitability_report
    a = audit
    for dot, campaign in (("A1", 11), ("A2", 22)):
        a.db.execute("""INSERT INTO outreach_leads(dot_number,status,campaign_id,created_at,updated_at)
                     VALUES(?,'queued',?,'2026-11-01','2026-11-01')""", (dot, campaign))
        a.db.execute("""INSERT INTO recruiting_facts(dot_number,campaign_id,event_kind,event_date,
                     amount,source,dedupe_key,created_at) VALUES(?,?,'revenue','2026-11-02',
                     100,'test',?,'2026-11-02')""", (dot, campaign, dot + '-revenue'))
    a.db.commit()
    result = profitability_report(a.db, since="2026-11-01", until="2026-11-30", campaign_id=11)
    assert result["carriers_with_facts"] == 1
    assert result["eligible_carriers"] == 1, result["eligible_carriers"]
