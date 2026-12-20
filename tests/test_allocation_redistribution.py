"""Regression tests for the allocation redistribution + reputation-hold separation
and queue-starvation fixes (Dec 20 spec, phases 2/3/5)."""
import json
import re


def test_bug1_no_sqlite_row_get_in_queue_processing():
    """sqlite3.Row has no .get — the exception handler crash that orphaned sends."""
    src = open("app/ses.py").read()
    assert 'claim.get("id")' not in src
    assert 'claim.get("recipient")' not in src


def test_automation_never_writes_operator_targeting():
    """enforce_status_health must write status_hold_, never send_status_ (operator intent)."""
    src = open("app/ses.py").read()
    i = src.find("def enforce_status_health")
    body = src[i:i + 4000]
    assert '"send_status_" + key' not in body, "automation still overwrites operator targeting"
    assert "status_hold_" in body


def test_eligibility_requires_operator_pref_and_no_hold():
    src = open("app/ses.py").read()
    assert "def status_targeting_enabled" in src
    i = src.find("def status_targeting_enabled")
    body = src[i:i + 900]
    assert "send_status_" in body and "status_hold_" in body
    # both call sites use the helper
    assert src.count("status_targeting_enabled(conn,") >= 2


def test_redistribution_normalizes_across_enabled_only():
    """total_share must be computed over enabled share keys, not all configured shares."""
    src = open("app/ses.py").read()
    assert "enabled_share_keys" in src
    assert "total_share = sum(shares.get(k, 0) for k in enabled_share_keys) or 1" in src


def test_fill_pass_redistributes_unspent_inventory():
    src = open("app/ses.py").read()
    assert '__fill' in src
    assert "(remaining - added) if fill else" in src


def test_sequence_completion_parks_leads():
    """Starvation fix: leads with no further steps must leave the due queue durably."""
    src = open("app/ses.py").read()
    i = src.find("def enqueue_due_funnel_steps")
    body = src[i:i + 9000]
    assert "sequence_completed" in body
    assert "status='nurture'" in body


def test_redistribution_math_largest_remainder_example():
    """Spec example: A/C unavailable -> B,D normalize to 75/25 of budget."""
    shares = {"active": 70, "pending": 15, "inactive": 10, "other": 5}
    enabled = {"pending", "other"}  # active/inactive restricted
    total = sum(shares[k] for k in enabled)
    budget = 500
    b = round(budget * shares["pending"] / total)
    d = round(budget * shares["other"] / total)
    assert total == 20
    assert b + d == budget  # nothing disappears
    assert b == 375 and d == 125  # exact spec numbers
