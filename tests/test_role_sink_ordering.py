"""Role-sink ordering fix (production defect dec 30): engagement/recency ordering surfaced
role-addresses at the top of every limited candidate batch — the in-loop deterministic-quality
filter then killed them, so intake enrolled ~nothing even with thousands of eligible leads below
the cutoff. The quality filter must live in the candidate SQL itself: role/typo addresses never
enter the batch, so ordering+LIMIT only ever see genuinely eligible leads."""
from test_review import audit, env  # noqa: F401 — shared fixtures


def test_role_addresses_cannot_starve_intake(audit):
    """Registry: many NEWER role-address pending carriers (would top the ordering) + one OLDER
    non-role pending carrier. Budget 1. Pre-fix: the role batch fills the candidate window and
    everything is dropped in-loop — zero enrollment. Post-fix: the non-role lead enrolls."""
    a = audit
    a.reg.execute("DELETE FROM leads")
    for i in range(30):
        a.reg.execute(
            "INSERT INTO leads(dot_number,legal_name,email_address,power_units,has_email,fit_category,qualifying_date,authority_status) "
            "VALUES(?,?,?,1,1,'high_confidence',?,'pending')",
            (f"ROLE{i}", f"role{i}", f"info{i}@example.com", "2026-12-2%d" % (i % 10)))
    # make them actual role locals: info0@ is not in ROLE_ADDRESSES — use real role locals
    for i, local in enumerate(["info", "sales", "dispatch", "office", "admin", "support",
                               "contact", "mail", "billing", "operations"] * 3):
        a.reg.execute("UPDATE leads SET email_address=? WHERE dot_number=?",
                      (local + "@carrier" + str(i) + ".com", f"ROLE{i}"))
    a.reg.execute(
        "INSERT INTO leads(dot_number,legal_name,email_address,power_units,has_email,fit_category,qualifying_date,authority_status) "
        "VALUES('GOOD1','good','john.owner@goodcarrier.com',1,1,'high_confidence','2026-11-01','pending')")
    a.reg.commit()
    from test_review import grant_synthetic_permission
    grant_synthetic_permission(a.db, "john.owner@goodcarrier.com")
    a.s.save_settings({
        "aq_share_active": "0", "aq_share_pending": "100", "aq_share_inactive": "0",
        "aq_share_other": "0", "auto_queue_daily": "1", "daily_limit": "100000",
    })
    a.db.execute("DELETE FROM outreach_leads")
    a.db.execute("DELETE FROM outreach_events")
    a.db.execute("DELETE FROM settings WHERE key='last_auto_queue_date'")
    a.db.commit()

    added = a.s.auto_queue_leads()
    dots = [r[0] for r in a.db.execute("SELECT dot_number FROM outreach_leads").fetchall()]
    assert added >= 1, f"intake must not starve behind role-sink ordering: added={added}"
    assert "GOOD1" in dots, f"the eligible non-role lead must enroll: {dots}"
    assert not any(d.startswith("ROLE") for d in dots), f"role addresses never enroll: {dots}"
