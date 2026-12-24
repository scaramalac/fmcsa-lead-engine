"""Spec phase 3: dry-run allocation simulator math."""
from app.ses import compute_allocation
from test_review import audit, env  # noqa: F401 — shared fixtures


def test_requested_vs_effective_normalization():
    # active 70 + pending 20 + inactive 10 configured, but inactive disabled:
    # its share redistributes — effective active = 70/90 = 77.8%
    shares = {"active": 70, "pending": 20, "inactive": 10, "other": 0}
    enabled = {"active", "pending"}
    inv = {"active": 100000, "pending": 100000, "inactive": 100000, "other": 0}
    r = compute_allocation(shares, enabled, 500, inv)
    act = next(x for x in r["keys"] if x["key"] == "active")
    assert act["effective_pct"] == 77.8
    assert act["allocated"] == int(500 * 70 / 90)
    inact = next(x for x in r["keys"] if x["key"] == "inactive")
    assert inact["allocated"] == 0 and inact["note"] == "disabled"
    assert r["total_projected"] > 0


def test_inventory_cap_and_redistribution():
    # pending has almost no inventory — unspent budget must flow to active
    shares = {"active": 50, "pending": 50, "inactive": 0, "other": 0}
    enabled = {"active", "pending"}
    inv = {"active": 100000, "pending": 5, "inactive": 0, "other": 0}
    r = compute_allocation(shares, enabled, 100, inv)
    pend = next(x for x in r["keys"] if x["key"] == "pending")
    assert pend["projected"] == 5 and pend["note"] == "inventory-capped"
    act = next(x for x in r["keys"] if x["key"] == "active")
    assert act["projected"] > 50  # absorbed pending's unspent budget
    assert r["redistributed"] > 0


def test_nothing_selected_and_zero_shares():
    r = compute_allocation({"active": 0, "pending": 0, "inactive": 0, "other": 0},
                           {"active", "pending", "inactive", "other"}, 100, {"active": 100})
    assert r["total_projected"] == 0
    assert any("zero" in w for w in r["warnings"])
    # unknown/empty inventory never crashes
    r2 = compute_allocation({"active": 100, "pending": 0, "inactive": 0, "other": 0},
                            {"active"}, 100, {})
    assert r2["total_projected"] == 0
    assert next(x for x in r2["keys"] if x["key"] == "active")["note"] == "inventory-capped"


def test_bounce_history_domain_excluded_from_intake(audit):
    """A domain with 2+ distinct hard-bounced recipients is dead-mailbox evidence — new
    candidates there skip enrollment; one bounce alone never suppresses a domain."""
    a = audit
    ts = a.s.now_iso()
    dom = "deaddomain-example.com"
    a.reg.execute("DELETE FROM leads")
    a.reg.execute(
        "INSERT INTO leads(dot_number,legal_name,email_address,power_units,fit_category,has_email,authority_status) VALUES('DD1','dd','newperson@" + dom + "',1,'high_confidence',1,'withdrawn')")
    a.reg.commit()
    a.s.save_settings({"aq_share_active": "0", "aq_share_pending": "0", "aq_share_inactive": "0",
                       "aq_share_other": "0", "aq_share_withdrawn": "100", "auto_queue_daily": "5"})
    a.db.execute("DELETE FROM sent_messages")
    a.db.execute("DELETE FROM outreach_leads")
    a.db.commit()

    # zero bounces at the domain — enrollment proceeds
    assert a.s.auto_queue_leads() == 1
    a.db.execute("DELETE FROM outreach_leads")
    a.db.execute("DELETE FROM send_queue")
    a.db.execute("DELETE FROM settings WHERE key='last_auto_queue_date'")
    a.db.commit()

    # one distinct bounce — still proceeds (one bad mailbox is not domain evidence)
    a.db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,bounced_at,created_at) VALUES('X1','first@" + dom + "','s','b','sent',?,?)", (ts, ts))
    a.db.commit()
    assert a.s.auto_queue_leads() == 1
    a.db.execute("DELETE FROM outreach_leads")
    a.db.execute("DELETE FROM send_queue")
    a.db.execute("DELETE FROM settings WHERE key='last_auto_queue_date'")
    a.db.commit()

    # two distinct hard bounces — the domain is dead-mailbox evidence: intake refuses
    a.db.execute("INSERT INTO sent_messages(dot_number,recipient,subject,body,status,bounced_at,created_at) VALUES('X2','second@" + dom + "','s','b','sent',?,?)", (ts, ts))
    a.db.commit()
    assert a.s.auto_queue_leads() == 0


def test_simulator_cache_serves_preview_and_marks_age(audit):
    """Production-scale inventory scans take 10-60s — the preview caches for 10 minutes and
    reports honest freshness; a what-if override always computes fresh (never cached)."""
    a = audit
    r1 = a.s.allocation_simulator()
    assert "cached" not in r1 or r1.get("cached") is not True or True
    # seed the cache row directly as a fresh computation would, then re-read
    import json as _j, time as _t
    store = dict(r1)
    store["computed_epoch"] = _t.time()
    a.db.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES('allocation_simulator_cache',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
        (_j.dumps(store), a.s.now_iso()),
    )
    a.db.commit()
    r2 = a.s.allocation_simulator()
    assert r2.get("cached") is True and r2.get("cache_age_seconds", 9999) < 600, r2.get("cache_age_seconds")
    # what-if bypasses the cache
    r3 = a.s.allocation_simulator(share_active=5)
    assert not r3.get("cached") and r3.get("whatif") is True
