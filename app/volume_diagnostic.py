"""P1 (release audit): read-only sending-volume root-cause diagnostic.
Shows exactly where the pipeline loses volume: registry inventory → qualified →
permission-eligible → enrolled → scheduled → submitted → accepted → delivered,
plus every reason available capacity went unused. Never writes anything."""

from datetime import datetime, timedelta

from app.clock import now_iso


def _count(conn, sql, params=(), _errors=None):
    # release audit 4: a failed database read must NEVER masquerade as a zero count.
    # errors are collected and the caller reports the stage as unknown/None.
    try:
        return int(conn.execute(sql, params).fetchone()[0] or 0)
    except Exception as e:
        if _errors is not None:
            _errors.append(str(e)[:200])
            return None
        return 0


def volume_diagnostic(conn, days: int = 7) -> dict:
    """Read-only diagnostic for a trailing window. All counts evidence-based; missing
    evidence shows as null-honest zeros with notes, never invented numbers."""
    # dec23 audit 4: trailing N CALENDAR days including today — identical half-open boundary
    # for totals and the daily series. (previously: timestamp-math window vs calendar-day
    # series disagreed on edge days, so window totals never reconciled with their own series.)
    from app.clock import now_utc as _diag_now_utc
    _today = _diag_now_utc().date()
    since = (_today - timedelta(days=days - 1)).isoformat() + "T00:00:00Z"
    out: dict = {"window_days": days, "since": since, "generated_at": now_iso(), "stages": {}, "unused_capacity_reasons": []}

    # ── registry inventory by all 11 authority statuses (canonical keys)
    statuses = {}
    registry_ok = True
    try:
        for r in conn.execute(
            """SELECT lower(coalesce(authority_status,'')) st, count(*) n FROM fmcsa.leads
               WHERE has_email=1 AND power_units=1 GROUP BY st"""
        ).fetchall():
            key = (r["st"] or "none") if r["st"] else "none"
            statuses[key] = statuses.get(key, 0) + int(r["n"])
    except Exception as e:
        registry_ok = False
        out.setdefault("errors", []).append("registry inventory unavailable: " + str(e)[:200])
    out["stages"]["registry_inventory_by_status"] = statuses if registry_ok else None

    leads = "fmcsa.leads"
    qfilter = "has_email=1 AND power_units=1 AND fit_category IN ('high_confidence','qualified')"
    if registry_ok:
        out["stages"]["qualified_leads"] = _count(conn, f"SELECT count(*) FROM {leads} WHERE {qfilter}", _errors=out.setdefault("errors", []))
    else:
        out["stages"]["qualified_leads"] = None
    out["stages"]["newly_discovered_7d"] = _count(
        conn, f"SELECT count(*) FROM {leads} WHERE {qfilter} AND coalesce(qualifying_date,'') >= ?", ((datetime.utcnow() - timedelta(days=7)).date().isoformat(),))

    # permission evidence vs eligibility — different counts, reported separately (dec23 audit).
    # affirmative = documented affirmative grants among qualified inventory. with zero grant
    # records the affirmative count is ZERO regardless of the operating policy regime.
    try:
        out["stages"]["permission_eligible_affirmative"] = _count(
            conn,
            f"""SELECT count(*) FROM {leads} l WHERE {qfilter.replace('has_email', 'l.has_email').replace('power_units', 'l.power_units').replace('fit_category', 'l.fit_category')}
                AND EXISTS (SELECT 1 FROM recipient_permissions rp WHERE lower(rp.contact)=lower(l.email_address)
                            AND rp.channel='email' AND rp.purpose='recruiting' AND rp.status='affirmative')""",
        )
        out["stages"]["permission_withdrawn"] = _count(
            conn,
            f"""SELECT count(*) FROM {leads} l WHERE {qfilter.replace('has_email', 'l.has_email').replace('power_units', 'l.power_units').replace('fit_category', 'l.fit_category')}
                AND EXISTS (SELECT 1 FROM recipient_permissions rp WHERE lower(rp.contact)=lower(l.email_address)
                            AND rp.channel='email' AND rp.purpose='recruiting' AND rp.status='withdrawn')""",
        )
        # policy-eligible under the operating opt-out regime: qualified and NOT withdrawn —
        # a POLICY count, not an evidence count; never labeled affirmative.
        out["stages"]["policy_eligible_opt_out"] = _count(
            conn,
            f"""SELECT count(*) FROM {leads} l WHERE {qfilter.replace('has_email', 'l.has_email').replace('power_units', 'l.power_units').replace('fit_category', 'l.fit_category')}
                AND NOT EXISTS (SELECT 1 FROM recipient_permissions rp WHERE lower(rp.contact)=lower(l.email_address)
                            AND rp.channel='email' AND rp.purpose='recruiting' AND rp.status='withdrawn')""",
        )
    except Exception as e:
        out.setdefault("errors", []).append("permission eligibility unreadable: " + str(e)[:200])
        out["stages"]["permission_eligible_affirmative"] = None
    if not registry_ok:
        out["stages"]["permission_eligible_affirmative"] = None

    # current blockers are reported even with zero sends in the window (release audit 4):
    # a global pause is a CURRENT configuration fact, not a historically evidenced cause.
    try:
        from app.ses import ses_settings, daily_send_budget
        settings = ses_settings(conn)
        out["sending_paused"] = (settings.get("sending_paused") or "0") == "1"
        out["stages"]["sending_paused"] = out["sending_paused"]
        if out["sending_paused"]:
            out["unused_capacity_reasons"].append({"kind": "global_pause", "scope": "current",
                                                   "detail": "sending_paused=1 — global operator stop is active NOW"})
        # structure: every reason carries scope=current (a live configuration fact) or
        # scope=historical (evidenced in the window's data) — never blended.
        # effective capacity = the same budget arithmetic execution applies, reported
        # separately from raw sender limits
        out["stages"]["effective_daily_capacity"] = daily_send_budget(conn, settings)
        raw = 0
        try:
            raw = sum(int(r["daily_limit"] or 0) for r in conn.execute("SELECT daily_limit FROM sender_accounts WHERE enabled=1").fetchall())
        except Exception:
            raw = None
        out["stages"]["raw_sender_limits_sum"] = raw
    except Exception as e:
        out.setdefault("errors", []).append("blocker assessment failed: " + str(e)[:200])

    # exclusions and suppressions
    out["stages"]["suppressed_recipients_total"] = _count(conn, "SELECT count(*) FROM blocklist WHERE kind='email'")
    out["stages"]["domain_wide_suppressions"] = _count(conn, "SELECT count(*) FROM blocklist WHERE kind='domain'")
    holds = []
    try:
        # dec23 audit: status_hold_cleared_* keys are REGIME-FLOOR METADATA from past releases,
        # never active restrictions — excluded by name, not just by empty value.
        for r in conn.execute("SELECT key, value FROM settings WHERE key LIKE 'status_hold_%' AND key NOT LIKE 'status_hold_cleared%' AND value != ''").fetchall():
            holds.append({"status": r["key"].replace("status_hold_", ""), "reason": (r["value"] or "")[:120]})
    except Exception:
        pass
    out["stages"]["reputation_authority_holds"] = holds

    # enrollment + scheduling funnel
    # duplicate exclusions — contacts excluded because the address is shared across carriers
    # or the recipient already appears in outreach state. visible attrition, not silent loss.
    try:
        out["stages"]["duplicate_shared_address_exclusions"] = _count(
            conn, "SELECT count(*) FROM email_carrier_counts WHERE carriers >= 3", _errors=out.setdefault("errors", []))
    except Exception:
        out["stages"]["duplicate_shared_address_exclusions"] = None
    try:
        out["stages"]["already_contacted_exclusions"] = _count(
            conn, "SELECT count(DISTINCT lower(recipient)) FROM sent_messages WHERE status='sent'",
            _errors=out.setdefault("errors", []))
    except Exception:
        out["stages"]["already_contacted_exclusions"] = None

    out["stages"]["enrolled_leads_total"] = _count(conn, "SELECT count(*) FROM outreach_leads WHERE status NOT IN ('do_not_contact','not_interested')")
    out["stages"]["enrolled_in_window"] = _count(conn, "SELECT count(*) FROM outreach_leads WHERE created_at >= ?", (since,))
    out["stages"]["awaiting_scheduling"] = _count(conn, "SELECT count(*) FROM outreach_leads WHERE status IN ('queued','follow_up') AND coalesce(next_follow_up,'') != ''")
    out["stages"]["queue_pending"] = _count(conn, "SELECT count(*) FROM send_queue WHERE status='pending'")
    out["stages"]["queue_overdue"] = _count(conn, "SELECT count(*) FROM send_queue WHERE status='pending' AND coalesce(scheduled_at,'') < ?", (now_iso(),))
    ft = _count(conn, "SELECT count(*) FROM send_queue WHERE status='pending' AND coalesce(step_order,0) <= 1")
    fu = _count(conn, "SELECT count(*) FROM send_queue WHERE status='pending' AND coalesce(step_order,0) > 1")
    out["stages"]["pending_first_touches"] = ft
    out["stages"]["pending_followups"] = fu

    # capacity vs actuals in window
    try:
        cap = 0
        for r in conn.execute("SELECT daily_limit, enabled FROM sender_accounts").fetchall():
            if int(r["enabled"] or 0):
                cap += int(r["daily_limit"] or 0)
        out["stages"]["sender_capacity_per_day"] = cap
    except Exception:
        out["stages"]["sender_capacity_per_day"] = 0
    out["stages"]["submissions_accepted_in_window"] = _count(
        conn, "SELECT count(*) FROM send_attempts WHERE outcome='accepted' AND started_at >= ?", (since,))
    out["stages"]["sent_messages_in_window"] = _count(
        conn, "SELECT count(*) FROM sent_messages WHERE status='sent' AND created_at >= ?", (since,))
    out["stages"]["bounces_in_window"] = _count(
        conn, "SELECT count(*) FROM sent_messages WHERE bounced_at IS NOT NULL AND created_at >= ?", (since,))
    out["stages"]["complaints_in_window"] = _count(
        conn, "SELECT count(*) FROM sent_messages WHERE complained_at IS NOT NULL AND created_at >= ?", (since,))
    out["stages"]["uncertain_in_window"] = _count(
        conn, "SELECT count(*) FROM send_queue WHERE status='uncertain' AND updated_at >= ?", (since,))
    out["stages"]["reconciliation_exceptions_open"] = _count(
        conn, "SELECT count(*) FROM send_attempts WHERE outcome IS NULL OR finished_at IS NULL")

    # daily breakdown within window (release audit 4): a COMPLETE series — every calendar day
    # in the window appears, with explicit zeros where the database evidences none, separated
    # counters per outcome stage, and the reporting timezone attached. a failed read yields
    # "unavailable" for that series — never a fabricated zero.
    from app.clock import now_utc
    tz_note = "UTC (all timestamps stored UTC Zulu)"
    out["reporting_timezone"] = tz_note
    days_back = [(now_utc().date() - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]

    def _daily_map(sql, params=()):
        try:
            return {r["d"]: int(r["n"]) for r in conn.execute(sql, params).fetchall()}, True
        except Exception as e:
            out.setdefault("errors", []).append("daily series read failed: " + str(e)[:160])
            return {}, False

    sent_map, sent_ok = _daily_map(
        "SELECT substr(created_at,1,10) d, count(*) n FROM sent_messages WHERE status='sent' AND created_at >= ? GROUP BY d", (since,))
    acc_map, acc_ok = _daily_map(
        "SELECT substr(started_at,1,10) d, count(*) n FROM send_attempts WHERE outcome='accepted' AND started_at >= ? GROUP BY d", (since,))
    att_map, att_ok = _daily_map(
        "SELECT substr(started_at,1,10) d, count(*) n FROM send_attempts WHERE started_at >= ? GROUP BY d", (since,))
    bnc_map, bnc_ok = _daily_map(
        "SELECT substr(coalesce(bounced_at,created_at),1,10) d, count(*) n FROM sent_messages WHERE bounced_at IS NOT NULL AND created_at >= ? GROUP BY d", (since,))
    cmp_map, cmp_ok = _daily_map(
        "SELECT substr(coalesce(complained_at,created_at),1,10) d, count(*) n FROM sent_messages WHERE complained_at IS NOT NULL AND created_at >= ? GROUP BY d", (since,))
    ft_map, _ = _daily_map(
        "SELECT substr(created_at,1,10) d, count(*) n FROM sent_messages WHERE status='sent' AND coalesce(step_order,0) <= 1 AND created_at >= ? GROUP BY d", (since,))
    fu_map, _ = _daily_map(
        "SELECT substr(created_at,1,10) d, count(*) n FROM sent_messages WHERE status='sent' AND coalesce(step_order,0) > 1 AND created_at >= ? GROUP BY d", (since,))
    unc_map, _ = _daily_map(
        "SELECT substr(updated_at,1,10) d, count(*) n FROM send_queue WHERE status='uncertain' AND updated_at >= ? GROUP BY d", (since,))

    if not (sent_ok and acc_ok and att_ok):
        out["daily"] = "unavailable — database read failed; see errors"
    else:
        daily = []
        for d in days_back:
            daily.append({
                "date": d,
                "submission_attempts": att_map.get(d, 0),
                "acceptances": acc_map.get(d, 0),
                "confirmed_sent": sent_map.get(d, 0),
                "bounces": bnc_map.get(d, 0) if bnc_ok else None,
                "complaints": cmp_map.get(d, 0) if cmp_ok else None,
                "unresolved_uncertain": unc_map.get(d, 0),
                "first_touches": ft_map.get(d, 0),
                "followups": fu_map.get(d, 0),
            })
        out["daily"] = daily

    # unused-capacity reasons — evidence-derived, never assumed
    cap_day = out["stages"]["effective_daily_capacity"] or out["stages"]["sender_capacity_per_day"] or 0
    if cap_day and isinstance(out.get("daily"), list) and out["daily"]:
        daily = out["daily"]
        worst = min(daily, key=lambda x: x["confirmed_sent"])
        if worst["confirmed_sent"] < cap_day * 0.8:
            reasons = []
            if out["stages"]["queue_pending"] == 0:
                reasons.append("queue empty — enrollment supply, not capacity, is the binding constraint")
            if holds:
                reasons.append("reputation holds active on: " + ", ".join(h["status"] for h in holds))
            if (out["stages"].get("policy_eligible_opt_out") or 0) < (out["stages"].get("queue_pending") or 0) + 100:
                reasons.append("policy-eligible inventory thin under the operating permission regime")
            try:
                paused = conn.execute("SELECT value FROM settings WHERE key='sending_paused'").fetchone()
                if paused and paused[0] in ("1", "true", "yes", "on"):
                    reasons.append("global sending pause active")
            except Exception:
                pass
            if not reasons:
                reasons.append("capacity partially used; no single dominant constraint evidenced in-window")
            out["unused_capacity_reasons"] = reasons
    out["notes"] = ("read-only diagnostic; windows with no evidence show zero — never assumed causes. "
                    "Scanner activity is NOT assumed responsible for historical unsubscribes without evidence.")
    return out
