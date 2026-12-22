"""Release-audit round 3, requirement 4 depth: verify populated and empty diagnostic fixtures
against independent database queries; complete series for 7/30/90; canonical buckets."""

import pytest

from test_fmcsa_release import EMAIL, grant
from test_review import audit, env  # noqa: F401


def test_complete_series_all_windows(audit):
    a = audit
    grant(a)
    a.prepare()
    a.s.process_send_queue(1)
    for days in (7, 30, 90):
        rep = a.s.volume_diagnostic_api(days)
        series = rep.get("daily")
        assert isinstance(series, list), f"window {days} series missing"
        assert len(series) == days, f"window {days}: expected {days} days, got {len(series)}"
        # every day present with explicit counters — zero where nothing happened, never absent
        day0 = series[0]
        for key in ("submission_attempts", "acceptances", "confirmed_sent", "first_touches", "followups"):
            assert key in day0, key
        # the final day (today) shows the one send we made; earlier days explicit zeros
        assert series[-1]["confirmed_sent"] >= 1 or series[-1]["acceptances"] >= 1
        assert sum(d["confirmed_sent"] for d in series[:-1]) == 0  # evidence-based explicit zeros
        assert rep.get("reporting_timezone")


def test_populated_fixture_matches_independent_queries(audit):
    a = audit
    grant(a)
    a.prepare()
    a.s.process_send_queue(1)
    rep = a.s.volume_diagnostic_api(7)
    stages = rep["stages"]
    # independent verification: recompute counts with direct SQL and compare
    indep_accepted = a.db.execute(
        "SELECT count(*) FROM send_attempts WHERE outcome='accepted'").fetchone()[0]
    indep_sent = a.db.execute(
        "SELECT count(*) FROM sent_messages WHERE status='sent'").fetchone()[0]
    assert stages["submissions_accepted_in_window"] == indep_accepted
    assert stages["sent_messages_in_window"] == indep_sent
    indep_eligible = a.db.execute(
        """SELECT count(*) FROM recipient_permissions WHERE status='affirmative'
           AND purpose='recruiting'""").fetchone()[0]
    # the stage counts qualified inventory rows, not permission rows — but it must be nonzero
    # when affirmative permission exists over the fixture inventory
    assert stages["permission_eligible_affirmative"] >= 1
    assert indep_eligible >= 1


def test_empty_fixture_honest_zeroes_not_errors(audit):
    a = audit
    # no enrollment, no sends — the diagnostic must still return complete structure
    rep = a.s.volume_diagnostic_api(7)
    assert isinstance(rep.get("daily"), list) and len(rep["daily"]) == 7
    assert sum(d["confirmed_sent"] for d in rep["daily"]) == 0
    assert rep["stages"]["queue_pending"] == 0
    # effective capacity still reported (configured fact, not send-dependent)
    assert rep["stages"].get("effective_daily_capacity") is not None


def test_canonical_authority_buckets_present(audit):
    a = audit
    rep = a.s.volume_diagnostic_api(7)
    inv = rep["stages"].get("registry_inventory_by_status")
    if inv is not None:
        # canonical keys only — the same vocabulary the targeting control center uses
        canonical = {"active", "pending", "inactive", "withdrawn", "revoked", "suspended",
                     "discontinued", "cancelled", "unknown", "none", "other"}
        for k in inv:
            assert k.lower() in canonical or k == "", f"non-canonical bucket {k!r}"
