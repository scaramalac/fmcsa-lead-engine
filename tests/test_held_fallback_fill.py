"""Held-status fallback capacity fill (operator directive dec 30): even when authority-status
categories are on hold (auto or manual), the full available daily capacity must still be used.
Enabled/unheld pools fill first; when they are exhausted, held pools backfill the remainder
dynamically rather than the queue going idle. Holds remain recorded and monitored — they shape
priority, they never zero out the day's volume."""
from test_review import audit, env  # noqa: F401 — shared fixtures


def _reset_intake(a):
    a.db.execute("DELETE FROM outreach_leads")
    a.db.execute("DELETE FROM send_queue")
    a.db.execute("DELETE FROM outreach_events")
    a.db.execute("DELETE FROM settings WHERE key='last_auto_queue_date'")
    a.db.commit()


def test_held_pool_backfills_when_enabled_pools_exhausted(audit):
    """active is under a reputation hold AND pending is nearly empty — capacity must still fill
    from the deep held active pool rather than idling."""
    a = audit
    a.reg.execute("DELETE FROM leads")
    # one pending carrier (shallow unheld pool) + many active carriers (deep held pool)
    a.reg.execute(
        "INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) "
        "VALUES('P1','pend','pend@example.com',1,'high_confidence',1,'pending')")
    for i in range(20):
        a.reg.execute(
            "INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) "
            "VALUES(?,?,?,1,'high_confidence',1,'active')",
            (f"A{i}", f"act{i}", f"act{i}@example.com"))
    a.reg.commit()
    a.s.save_settings({
        "aq_share_active": "70", "aq_share_pending": "30", "aq_share_inactive": "0",
        "aq_share_other": "0", "auto_queue_daily": "10", "daily_limit": "100000",
        # the reputation hold on active — the exact production situation dec 30
        "status_hold_active": '{"since":"2026-12-25T17:16:31Z","bounce_rate":0.042,"auto":true}',
    })
    _reset_intake(a)

    added = a.s.auto_queue_leads()
    statuses = {r[0] for r in a.db.execute(
        "SELECT ol.status FROM outreach_leads ol").fetchall()} if added else set()
    dots = {r[0] for r in a.db.execute("SELECT dot_number FROM outreach_leads").fetchall()}
    # the pending carrier enrolls first (unheld priority)…
    assert "P1" in dots, f"unheld pool must fill first: {dots}"
    # …and held active carriers backfill the remaining capacity — no idle
    assert any(d.startswith("A") for d in dots), f"held pool must backfill: {dots}"
    assert added >= 5, f"capacity must be used despite the hold: added={added}"


def test_unheld_pools_still_take_priority_over_held(audit):
    """When unheld inventory is deep enough to fill capacity, held pools are NOT touched."""
    a = audit
    a.reg.execute("DELETE FROM leads")
    for i in range(30):
        a.reg.execute(
            "INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) "
            "VALUES(?,?,?,1,'high_confidence',1,'pending')",
            (f"P{i}", f"pend{i}", f"pend{i}@example.com"))
    for i in range(30):
        a.reg.execute(
            "INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) "
            "VALUES(?,?,?,1,'high_confidence',1,'active')",
            (f"A{i}", f"act{i}", f"act{i}@example.com"))
    a.reg.commit()
    a.s.save_settings({
        "aq_share_active": "0", "aq_share_pending": "100", "aq_share_inactive": "0",
        "aq_share_other": "0", "auto_queue_daily": "10", "daily_limit": "100000",
        "status_hold_active": '{"since":"2026-12-25T17:16:31Z","auto":true}',
    })
    _reset_intake(a)

    a.s.auto_queue_leads()
    dots = {r[0] for r in a.db.execute("SELECT dot_number FROM outreach_leads").fetchall()}
    assert not any(d.startswith("A") for d in dots), f"held pool untouched while unheld fills: {dots}"
    assert any(d.startswith("P") for d in dots)


def test_manual_disable_also_backfills(audit):
    """Operator-manual disables (send_status_<key>=0) backfill too — the directive covers
    'auto or manual' holds: capacity never idles."""
    a = audit
    a.reg.execute("DELETE FROM leads")
    for i in range(15):
        a.reg.execute(
            "INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) "
            "VALUES(?,?,?,1,'high_confidence',1,'active')",
            (f"A{i}", f"act{i}", f"act{i}@example.com"))
    a.reg.commit()
    a.s.save_settings({
        "aq_share_active": "100", "aq_share_pending": "0", "aq_share_inactive": "0",
        "aq_share_other": "0", "auto_queue_daily": "8", "daily_limit": "100000",
        "send_status_active": "0",  # manual disable
    })
    _reset_intake(a)

    added = a.s.auto_queue_leads()
    assert added >= 5, f"manual disable must not idle capacity: added={added}"
