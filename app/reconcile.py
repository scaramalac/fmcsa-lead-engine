"""Spec 06/02.5: independent reconciliation and the historical discrepancy report.

Purpose:
- Compare provider acceptance evidence (`send_attempts`) against local records
  (`sent_messages`), and surface duplicate/uncertain/unresolved/mismatched states
  for operator review over a time window.

Called by:
- Operators/tools that need a read-only exceptions report (e.g. reconciliation
  endpoints or manual diagnostics).

What it may NEVER do:
- Auto-replay sends, auto-resubmit, or rewrite/repair historical rows.
- It is read-only by design: it reports evidence and proposes corrections for a
  human to apply.

Invariants / notes:
- Each exception is evidence-oriented (kind/source/expected/observed/difference/
  age_hours/evidence/proposed_correction as available); absence of a source table
  or a query error causes that check to be skipped (best-effort).
- Time window defaults to the last 24 hours when `since`/`until` are empty.
- `age_hours` is computed against `datetime.utcnow()` and returns None on parse
  failure (actual behavior; mixed timestamp formats are tolerated by stripping
  trailing 'Z').
"""
import sqlite3
from datetime import datetime, timedelta


def reconcile_window(conn, since: str = "", until: str = "") -> dict:
    """Build a read-only reconciliation exceptions report for a time window.

    Args:
        conn: Open sqlite3 connection. Read-only usage; tables consulted include
            send_attempts, sent_messages, send_queue, replies, outreach_leads,
            recipient_permissions (missing tables/errors skip that check).
        since: Inclusive lower bound ISO-ish timestamp string. Empty string means
            default to (utcnow - 24h) with 'Z' suffix.
        until: Inclusive upper bound ISO-ish timestamp string. Empty string means
            default to utcnow with 'Z' suffix.

    Returns:
        Dict containing:
        - window: {"since","until"} effective window.
        - totals: windowed counts (attempts_accepted, sent_messages_recorded,
          bounces, complaints, replies, unsubscribes) plus acceptance_gap
          (accepted attempts minus recorded sent_messages).
        - exceptions: list of exception dicts (evidence; may be truncated per check).
        - exception_count: len(exceptions).
        - note: explicit statement that output is read-only / no auto-replay.

    Behavior / invariants:
    - Never mutates data. Per-check exceptions are swallowed so the report is
      best-effort and still returns partial evidence.
    - Proposed corrections are advisory text only; operator review required.
    """
    if not since:
        since = (datetime.utcnow() - timedelta(hours=24)).isoformat(timespec="seconds") + "Z"
    if not until:
        until = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    exceptions: list[dict] = []
    now = datetime.utcnow()

    def age_hours(tsv):
        """Compute age in hours from a timestamp value relative to window-eval time.

        Accepts a timestamp-like value (stringified); strips a trailing 'Z' before
        `fromisoformat`. Returns a rounded float (hours) or None on any parse error.
        """
        try:
            return round((now - datetime.fromisoformat(str(tsv).replace("Z", ""))).total_seconds() / 3600, 1)
        except Exception:
            return None

    # 1. accepted attempts missing a local sent record — the audit's false-failure class
    try:
        rows = conn.execute(
            """SELECT a.id, a.queue_id, a.recipient, a.provider_message_id, a.finished_at
               FROM send_attempts a
               WHERE a.outcome='accepted' AND a.provider_message_id != '' AND a.started_at >= ? AND a.started_at <= ?
               AND NOT EXISTS (SELECT 1 FROM sent_messages sm WHERE sm.provider_message_id=a.provider_message_id AND sm.status='sent')""",
            (since, until),
        ).fetchall()
        for r in rows:
            exceptions.append({
                "kind": "acceptance_without_sent_record", "source": "send_attempts",
                "expected": "one sent_messages row per accepted attempt", "observed": "none",
                "evidence": f"attempt {r['id']} queue {r['queue_id']} recipient {r['recipient']} provider id {r['provider_message_id']}",
                "age_hours": age_hours(r["finished_at"]),
                "proposed_correction": "insert the missing sent_messages row from attempt evidence — operator review required, never automatic",
            })
    except Exception:
        pass

    # 2. sent rows missing provider IDs — acceptance evidence incomplete
    try:
        rows = conn.execute(
            "SELECT id, recipient, created_at FROM sent_messages WHERE status='sent' AND (provider_message_id IS NULL OR provider_message_id='') AND created_at >= ? AND created_at <= ?",
            (since, until),
        ).fetchall()
        for r in rows[:200]:
            exceptions.append({
                "kind": "sent_without_provider_id", "source": "sent_messages",
                "expected": "provider message id on every accepted send", "observed": "empty",
                "evidence": f"sent id {r['id']} recipient {r['recipient']}",
                "age_hours": age_hours(r["created_at"]),
                "proposed_correction": "match against send_attempts correlation evidence where present",
            })
    except Exception:
        pass

    # 2b. logical-identity duplicates — the same enrollment+step accepted more than once across
    # ANY entry point (the identity exists precisely so this check is path-independent)
    try:
        for r in conn.execute(
            """SELECT logical_id, count(*) n, group_concat(DISTINCT queue_id) qids
               FROM send_attempts WHERE outcome='accepted' AND logical_id != ''
               GROUP BY logical_id HAVING n > 1"""
        ).fetchall():
            exceptions.append({
                "kind": "logical_identity_duplicate", "source": "send_attempts",
                "detail": f"logical step {r['logical_id']} accepted {r['n']} times across queue rows {r['qids']} — a true duplicate handoff occurred",
                "proposed_correction": "operator review — confirm with provider which acceptances happened; suppress one downstream record",
            })
    except Exception:
        pass

    # 3. duplicate submissions — same recipient+template accepted more than once in window
    try:
        rows = conn.execute(
            """SELECT recipient, template_id, count(*) c, group_concat(id) ids, min(created_at) first_at
               FROM sent_messages WHERE status='sent' AND created_at >= ? AND created_at <= ?
               GROUP BY recipient, template_id HAVING c > 1""",
            (since, until),
        ).fetchall()
        for r in rows:
            exceptions.append({
                "kind": "duplicate_submission", "source": "sent_messages",
                "expected": "one acceptance per recipient+template per window", "observed": int(r["c"]),
                "difference": int(r["c"]) - 1,
                "evidence": f"recipient {r['recipient']} template {r['template_id']} ids {r['ids']}",
                "age_hours": age_hours(r["first_at"]),
                "proposed_correction": "no automatic action — investigate which acceptance was the duplicate",
            })
    except Exception:
        pass

    # 4. unresolved uncertain queue items — need human reconciliation
    try:
        rows = conn.execute(
            "SELECT id, recipient, dot_number, error, updated_at FROM send_queue WHERE status='uncertain'"
        ).fetchall()
        for r in rows[:200]:
            exceptions.append({
                "kind": "uncertain_handoff_unresolved", "source": "send_queue",
                "expected": "zero unresolved uncertain items", "observed": "quarantined",
                "evidence": f"queue {r['id']} recipient {r['recipient']} — {(r['error'] or '')[:120]}",
                "age_hours": age_hours(r["updated_at"]),
                "proposed_correction": "check provider events for the recipient+time; if acceptance confirmed, record it and advance the lead; otherwise safe to requeue manually",
            })
    except Exception:
        pass

    # 5. unfinished attempts with no queue resolution — crash evidence
    try:
        rows = conn.execute(
            """SELECT a.id, a.queue_id, a.recipient, a.started_at FROM send_attempts a
               WHERE a.finished_at IS NULL"""
        ).fetchall()
        for r in rows[:200]:
            exceptions.append({
                "kind": "attempt_never_closed", "source": "send_attempts",
                "expected": "every attempt closes with an outcome", "observed": "open",
                "evidence": f"attempt {r['id']} queue {r['queue_id']} recipient {r['recipient']} started {r['started_at']}",
                "age_hours": age_hours(r["started_at"]),
                "proposed_correction": "evidence of a crash mid-handoff — reconcile with provider events before any resubmission",
            })
    except Exception:
        pass

    # 6. leads whose replies say positive but CRM stage never moved — pipeline integrity
    try:
        rows = conn.execute(
            """SELECT r.dot_number, r.created_at FROM replies r
               JOIN outreach_leads ol ON ol.dot_number=r.dot_number
               WHERE r.classification LIKE 'positive%' AND ol.status IN ('queued','follow_up','nurture')
               AND r.created_at >= ? AND r.created_at <= ?""",
            (since, until),
        ).fetchall()
        for r in rows[:100]:
            exceptions.append({
                "kind": "positive_reply_not_in_pipeline", "source": "replies",
                "expected": "positive replies surface in the positive pipeline stage", "observed": "lead in pre-contact stage",
                "evidence": f"dot {r['dot_number']} reply at {r['created_at']}",
                "age_hours": age_hours(r["created_at"]),
                "proposed_correction": "review lead stage — automation should have escalated",
            })
    except Exception:
        pass

    # totals for the window — the operator can reconcile counts directly
    def count(q, p=()):
        """Execute a scalar count query and return an int, or 0 on any error.

        Used for best-effort totals; missing tables/columns return 0 rather than
        failing the whole report.
        """
        try:
            return int(conn.execute(q, p).fetchone()[0] or 0)
        except Exception:
            return 0
    totals = {
        "window": {"since": since, "until": until},
        "attempts_accepted": count("SELECT count(*) FROM send_attempts WHERE outcome='accepted' AND started_at >= ? AND started_at <= ?", (since, until)),
        "sent_messages_recorded": count("SELECT count(*) FROM sent_messages WHERE status='sent' AND created_at >= ? AND created_at <= ?", (since, until)),
        "bounces": count("SELECT count(*) FROM sent_messages WHERE bounced_at IS NOT NULL AND created_at >= ? AND created_at <= ?", (since, until)),
        "complaints": count("SELECT count(*) FROM sent_messages WHERE complained_at IS NOT NULL AND created_at >= ? AND created_at <= ?", (since, until)),
        "replies": count("SELECT count(*) FROM replies WHERE created_at >= ? AND created_at <= ?", (since, until)),
        "unsubscribes": count("SELECT count(*) FROM recipient_permissions WHERE status='withdrawn' AND withdrawn_ts >= ? AND withdrawn_ts <= ?", (since, until)),
    }
    totals["acceptance_gap"] = totals["attempts_accepted"] - totals["sent_messages_recorded"]
    return {
        "window": {"since": since, "until": until},
        "totals": totals,
        "exceptions": exceptions,
        "exception_count": len(exceptions),
        "note": "read-only evidence — no automatic historical replay; corrections require operator review",
    }
