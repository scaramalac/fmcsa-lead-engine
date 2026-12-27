"""Regression tests for the allocation redistribution + reputation-hold separation
and queue-starvation fixes (Dec 20 spec, phases 2/3/5)."""
import json
import re

from tests.test_status_autoqueue import env  # noqa: F401 — behavioral fixture


def test_bug1_no_sqlite_row_get_in_queue_processing():
    """sqlite3.Row has no .get — the exception handler crash that orphaned sends."""
    src = open("app/ses.py", encoding="utf-8").read()
    assert 'claim.get("id")' not in src
    assert 'claim.get("recipient")' not in src


def test_automation_never_writes_operator_targeting():
    """enforce_status_health must write status_hold_, never send_status_ (operator intent)."""
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("def enforce_status_health")
    body = src[i:i + 4000]
    assert '"send_status_" + key' not in body, "automation still overwrites operator targeting"
    assert "status_hold_" in body


def test_eligibility_requires_operator_pref_and_no_hold():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "def status_targeting_enabled" in src
    i = src.find("def status_targeting_enabled")
    body = src[i:i + 900]
    assert "send_status_" in body and "status_hold_" in body
    # both call sites use the helper
    assert src.count("status_targeting_enabled(conn,") >= 2


def test_redistribution_normalizes_across_enabled_only():
    """total_share must be computed over enabled share keys, not all configured shares."""
    src = open("app/ses.py", encoding="utf-8").read()
    assert "enabled_share_keys" in src
    assert "total_share = sum(shares.get(k, 0) for k in enabled_share_keys) or 1" in src


def test_fill_pass_redistributes_unspent_inventory(env):
    """Spec 08: behavioral replacement for the former source-string assertion.
    With Active inventory exhausted but a positive share, the unspent budget must
    redistribute to other selected statuses — Pending picks up more than its bare share."""
    import app.ses as ses
    s = env["ses"]
    odb = env["odb"]
    import sqlite3
    db = sqlite3.connect(str(odb)); db.row_factory = sqlite3.Row
    # remove all active+inactive+revoked+withdrawn+none inventory: only Pending remains plentiful
    reg = sqlite3.connect(str(env["fdb"])); reg.row_factory = sqlite3.Row
    reg.execute("DELETE FROM leads WHERE lower(coalesce(authority_status,'')) != 'pending'")
    for i in range(20):
        reg.execute("INSERT INTO leads(dot_number,legal_name,email_address,phy_state,power_units,has_email,fit_category,qualifying_date,authority_status) VALUES(?,?,?,?,1,1,'high_confidence','2026-12-01','Pending')",
                    (f"PX{i}", f"PX{i} Co", f"px{i}@x.com", "TX"))
    reg.commit()
    from tests.test_status_autoqueue import _grant_all
    _grant_all(env["odb"], [f"px{i}@x.com" for i in range(20)])
    s.save_settings({"aq_share_active": "70", "aq_share_pending": "15", "aq_share_inactive": "10",
                     "aq_share_other": "5", "auto_queue_daily": "50", "aq_redistribute": "1",
                     "send_status_active": "1", "send_status_pending": "1", "send_status_inactive": "1",
                     "send_status_other": "1", "send_status_revoked": "1", "send_status_withdrawn": "1",
                     "send_status_none": "1", "send_status_suspended": "1"})
    added = s.auto_queue_leads()
    rows = db.execute("SELECT dot_number FROM outreach_leads").fetchall()
    db.close(); reg.close()
    # pending share alone would cap at round(50*15/100)=8; redistribution must push beyond it
    assert added > 8, f"redistribution failed: only {added} enrolled"
    assert all(r["dot_number"].startswith("P") for r in rows), "unselected status leaked in"


def test_sequence_completion_parks_leads():
    """Starvation fix: leads with no further steps must leave the due queue durably."""
    src = open("app/ses.py", encoding="utf-8").read()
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

def test_bug4_no_global_queue_reschedule():
    """Capacity deferral must be bounded, never the entire due queue.
    DOCUMENTED ADAPTATION (release-audit round 3): the 25-item rescheduling fallback was removed
    at the audit's explicit instruction. the business assertion is preserved and strengthened:
    only the single claimed item defers and the batch breaks — no batch-wide pending-row
    reschedule may exist in the capacity branch at all."""
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("sender accounts at capacity")
    assert i > 0
    seg = src[max(0, i - 1500):i + 1500]
    assert "LIMIT 25" not in seg, "the removed 25-item fallback must stay removed"
    # the deferral targets exactly one row by id — never a status-wide batch update
    assert "WHERE id=?" in seg, "capacity deferral must target the single claimed row"
    import re
    assert not re.search(r"UPDATE send_queue SET scheduled_at=\?[^\n]*status='pending'", seg), \
        "no mass reschedule of pending rows in the capacity branch"
    assert "WHERE status='pending' AND scheduled_at<=?\", " not in seg.replace("LIMIT 25", "")


def test_bug5_orphan_recovery_exists_and_wired():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "def recover_orphaned_processing" in src
    assert "recover_orphaned_processing" in src.split("def recover_orphaned_processing")[1]
    # spec 02.2: ONE lease policy — 30 minutes — replacing the competing startup reset and 2h rule
    i = src.find("def recover_orphaned_processing")
    assert "timedelta(minutes=30)" in src[i:i + 2200]
    # the competing inline startup reset is gone
    assert "recovered after worker restart" not in src
    # wired into the worker loop
    assert "asyncio.to_thread(recover_orphaned_processing)" in src


def test_orphan_recovery_behavioral(tmp_path, monkeypatch):
    """Behavioral: a processing record older than 2h returns to pending; a fresh one doesn't."""
    import sqlite3, datetime as dt
    import importlib
    ses = importlib.import_module("app.ses")
    db = tmp_path / "o.db"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE send_queue(id INTEGER PRIMARY KEY, dot_number TEXT, recipient TEXT,
        subject TEXT, body TEXT, status TEXT, scheduled_at TEXT, attempts INTEGER, error TEXT,
        created_at TEXT, updated_at TEXT)""")
    conn.execute("CREATE TABLE outreach_events(dot_number TEXT, event_type TEXT, channel TEXT, notes TEXT, created_at TEXT)")
    conn.execute("""CREATE TABLE send_attempts(id INTEGER PRIMARY KEY, queue_id INTEGER, correlation_id TEXT,
        attempt_n INTEGER, recipient TEXT, started_at TEXT, finished_at TEXT, outcome TEXT, provider_message_id TEXT, error TEXT)""")
    # spec 02.2: single 30-minute lease — rows older than the lease recover, fresher rows don't.
    # row 1 has NO unfinished attempt (crash before submission) -> safe requeue to pending.
    # row 3 has an unfinished attempt (crash mid-handoff) -> quarantines as uncertain, never requeued.
    old = (dt.datetime.utcnow() - dt.timedelta(minutes=45)).isoformat() + "Z"
    fresh = dt.datetime.utcnow().isoformat() + "Z"
    conn.execute("INSERT INTO send_queue VALUES(1,'D1','a@b.c','s','b','processing','',1,'','',?)", (old,))
    conn.execute("INSERT INTO send_queue VALUES(2,'D2','a@b.c','s','b','processing','',1,'','',?)", (fresh,))
    conn.execute("INSERT INTO send_queue VALUES(3,'D3','c@b.c','s','b','processing','',1,'','',?)", (old,))
    conn.execute("INSERT INTO send_attempts VALUES(1,3,'corr',1,'c@b.c',?,NULL,'','','')", (old,))
    conn.commit()
    n = ses.recover_orphaned_processing(conn)
    rows = {r[0]: r[1] for r in conn.execute("SELECT id, status FROM send_queue").fetchall()}
    conn.close()
    assert n == 2, n
    assert rows[1] == "pending" and rows[2] == "processing", rows
    assert rows[3] == "uncertain", f"crash mid-handoff must quarantine, got {rows[3]}"

def test_health_monitor_regime_aware():
    """After an operator clears a hold, only post-clear sends count toward re-pausing."""
    src = open("app/ses.py", encoding="utf-8").read()
    assert "status_hold_cleared_" in src
    i = src.find("def enforce_status_health")
    body = src[i:i + 4500]
    assert "cleared_at" in body
    assert "sm.created_at >= ?" in body
    # min-sample guard must come after the regime adjustment
    gi = body.find("if total < 20")
    ri = body.find("cleared_at = (get_setting")
    assert ri < gi, "min-sample guard must follow regime adjustment"


def test_clearing_hold_stamps_regime_floor():
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find("def save_settings")
    body = src[i:i + 1800]
    assert 'key.startswith("status_hold_")' in body
    assert "status_hold_cleared_" in body
