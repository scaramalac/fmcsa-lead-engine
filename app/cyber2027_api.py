"""Operator API + live integration for the cyber2027 program.
Wires the pure engine into the shared submission path with tenant enforcement."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, HTTPException, Request

from app import cyber2027 as c27

router = APIRouter()
UTC = ZoneInfo("UTC")


def _conn():
    from app.outreach import connect
    conn = connect()
    return conn


def _enforce(conn, request, minimum="recruiter"):
    from app.google_auth import current_email
    from app.workspaces import require_workspace_role
    email = current_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    wsid = cyber_workspace_id(conn)
    try:
        require_workspace_role(conn, wsid, email, minimum)
    except PermissionError:
        raise HTTPException(status_code=403, detail=f"{minimum} role required in the cybersecurity workspace")
    return email, wsid


def cyber_workspace_id(conn) -> int:
    """Resolve through the tenant mapping — never hardcoded. Fail closed on ambiguity."""
    rows = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchall()
    if len(rows) != 1:
        rows = conn.execute("SELECT id FROM workspaces WHERE lower(name) LIKE '%cyber%'").fetchall()
    if len(rows) != 1:
        raise HTTPException(status_code=503, detail="cybersecurity workspace unresolvable or ambiguous — failing closed")
    return int(rows[0]["id"] if isinstance(rows[0], sqlite3.Row) else rows[0][0])


def eligibility_lookup(conn, dot: str) -> dict[str, Any] | None:
    """Registry evidence for a dot. Fail closed: an unresolvable registry means the
    lead is unverifiable — never crash, never treat as eligible."""
    try:
        from app.ses import ensure_fmcsa_attached
        if not ensure_fmcsa_attached(conn):
            return None
    except Exception:
        return None
    try:
        row = conn.execute("SELECT * FROM fmcsa.leads WHERE dot_number=?", (str(dot),)).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(row) if row else None


def opt_out_check(conn, biz) -> bool:
    """Stop automation: individual opt-out, domain suppression, human reply conversation,
    or an active deal. Human contact means a person, not a sequence, takes over."""
    email = (biz["email"] or "").strip().lower()
    dot = biz["dot_number"]
    try:
        lead = conn.execute("SELECT status FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
        if lead and lead["status"] in ("do_not_contact", "not_interested", "unsubscribed"):
            return True
    except Exception:
        pass
    try:
        from app.ses import is_blocked
        if is_blocked(conn, email):
            return True
    except Exception:
        pass
    try:
        rep = conn.execute(
            "SELECT count(*) c FROM replies WHERE dot_number=? AND coalesce(classification,'') NOT IN ('auto','oo','')",
            (dot,),
        ).fetchone()
        if rep and int(rep["c"] or 0) > 0:
            return True  # human reply — automation yields to the conversation
    except Exception:
        pass
    try:
        # workspace-scoped deal check (independent-audit P0): an open deal in the
        # truck-provider workspace must NOT stop a cybersecurity series — they're
        # different businesses, different conversations, different opt-in contexts.
        deal = conn.execute(
            "SELECT count(*) c FROM opportunities WHERE dot_number=? AND stage NOT IN ('won','lost') AND coalesce(workspace_id,0)=coalesce(?,0)",
            # sqlite3.Row has no .get — attribute access only; default to legacy workspace 0
            (dot, int((biz["workspace_id"] if "workspace_id" in (biz.keys() if hasattr(biz, "keys") else []) else (biz.get("workspace_id") if hasattr(biz, "get") else 0)) or 0)),
        ).fetchone()
        if deal and int(deal["c"] or 0) > 0:
            return True  # active deal — human sales motion owns the relationship
    except Exception:
        pass
    return False


def real_enqueue(conn, row: dict[str, Any]) -> bool:
    """Insert into the shared send_queue — the single authorized submission mechanism.
    Pinned to the cybersecurity workspace's sender account, idempotent on logical id,
    carrying the series reference for the send-time recheck hook."""
    wsid = int(row["workspace_id"])
    acct = conn.execute(
        "SELECT id FROM sender_accounts WHERE workspace_id=? AND enabled=1 ORDER BY id LIMIT 1", (wsid,)
    ).fetchone()
    if not acct:
        return False  # no verified sender for this workspace — hold everything
    ts = datetime.now(UTC).isoformat()
    from app.ses import campaign_id_for_workspace
    # step ordinal persisted at enqueue (independent-audit P0): the send path classifies
    # first-touch vs follow-up from step_order, and the audited code stored 0 for both
    # intro-3 and newsletter-1 — every cyber email was misclassified as a first touch.
    # ordinals: intros 1-4 = steps 1-4, newsletters 1-12 = steps 5-16.
    step_order = 0
    try:
        lid = str(row["logical_id"] or "")
        kindpart = lid.rsplit(":", 1)[-1]  # e.g. "i3" / "n1"
        kind, n = kindpart[0], int(kindpart[1:])
        if kind == "i":
            step_order = n
        elif kind == "n":
            step_order = 4 + n
    except Exception:
        step_order = 0
    cur = conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,attempts,error,created_at,updated_at,logical_id,sender_account_id,cyber2027_series_id,campaign_id,step_order)
           SELECT ?,?,?,?,'pending',?,0,'',?,?,?,?,?,?,?
           WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain','sent'))
             AND NOT EXISTS (SELECT 1 FROM send_attempts sa WHERE sa.logical_id=? AND sa.outcome='accepted')""",
        (row["dot_number"], row["recipient"], row["subject"], row["body"], ts, ts, ts, row["logical_id"],
         int(acct["id"] if isinstance(acct, sqlite3.Row) else acct[0]), row["series_id"],
         campaign_id_for_workspace(conn, wsid), step_order, row["logical_id"], row["logical_id"]),
    )
    conn.commit()
    return cur.rowcount > 0


def run_reconcile(conn, limit: int = 200, workspace_id: int | None = None) -> list[dict[str, Any]]:
    c27.ensure_cyber2027_schema(conn)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key='cyber2027_paused'").fetchone()
        if row and row["value"] in ("1", "true"):
            return [{"actions": ["program paused by operator — no reconcile passes"]}]
    except Exception:
        pass
    return c27.reconcile_all(conn, datetime.now(UTC), enqueue_fn=real_enqueue,
                             eligibility_lookup=eligibility_lookup, opt_out_check=opt_out_check, limit=limit,
                             workspace_id=workspace_id)


# ---------------------------------------------------------------------------
# endpoints — all tenant-enforced at the cybersecurity workspace boundary
# ---------------------------------------------------------------------------

@router.post("/api/cyber2027/import")
def import_endpoint(payload: dict[str, Any], request: Request):
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        email, wsid = _enforce(conn, request, "campaign_manager")
        manifest = payload.get("manifest")
        manifest_text = payload.get("manifest_text") or ""
        if not isinstance(manifest, dict):
            raise HTTPException(status_code=422, detail="manifest object required")
        if not manifest_text:
            manifest_text = json.dumps(manifest, ensure_ascii=False)
        result = c27.import_manifest(conn, wsid, manifest, manifest_text, email, datetime.now(UTC).isoformat())
        return result
    finally:
        conn.close()


@router.post("/api/cyber2027/approvals")
def approvals_endpoint(payload: dict[str, Any], request: Request):
    """Operator records content release approvals (c2a forecast verified, c3 pricing
    confirmed, c4 targets confirmed). Without these the affected steps hold forever."""
    conn = _conn()
    try:
        email, wsid = _enforce(conn, request, "campaign_manager")
        allowed = {"c2a_forecast_verified", "c3_pricing_confirmed", "c4_targets_confirmed"}
        row = conn.execute("SELECT value FROM settings WHERE key='cyber2027_content_approvals'").fetchone()
        current = json.loads(row["value"]) if row else {}
        for k, v in (payload or {}).items():
            if k in allowed:
                current[k] = bool(v)
        conn.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES('cyber2027_content_approvals',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (json.dumps(current), datetime.now(UTC).isoformat()),
        )
        conn.commit()
        return {"ok": True, "approvals": current, "recorded_by": email}
    finally:
        conn.close()


@router.get("/api/cyber2027/content")
def content_endpoint(request: Request):
    """The imported copy itself for operator review — read-only. Internal notes ARE shown
    here (they are operator guidance by design); they never reach outgoing mail."""
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        _enforce(conn, request, "viewer")
        rows = conn.execute(
            "SELECT content_id, kind, arm, step, subjects_json, body, internal_note FROM cyber2027_content WHERE program_key=? ORDER BY kind, step, content_id",
            (c27.PROGRAM_KEY,),
        ).fetchall()
        out = []
        for r in rows:
            try:
                subjects = json.loads(r["subjects_json"] or "[]")
                if not isinstance(subjects, list):
                    subjects = []
            except Exception:
                # one corrupted row must never kill the whole copy viewer — degrade that
                # row's subjects honestly rather than 500 the endpoint (OC-7 round-23 finding)
                subjects = []
            out.append({
                "content_id": r["content_id"], "kind": r["kind"], "arm": r["arm"], "step": r["step"],
                "subjects": subjects, "body": r["body"],
                "internal_note": r["internal_note"] or "",
            })
        return {"records": out}
    finally:
        conn.close()


@router.get("/api/cyber2027/status")
def status_endpoint(request: Request):
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        _, wsid = _enforce(conn, request, "viewer")
        counts = {}
        for row in conn.execute("SELECT status, count(*) c FROM cyber2027_business WHERE workspace_id=? GROUP BY status", (wsid,)).fetchall():
            counts[row["status"]] = int(row["c"])
        series = {}
        for row in conn.execute(
            "SELECT s.phase, count(*) c FROM cyber2027_series s JOIN cyber2027_business b ON b.id=s.business_id WHERE b.workspace_id=? GROUP BY s.phase", (wsid,)
        ).fetchall():
            series[row["phase"]] = int(row["c"])
        content_n = conn.execute("SELECT count(*) c FROM cyber2027_content WHERE program_key=?", (c27.PROGRAM_KEY,)).fetchone()["c"]
        imported = conn.execute("SELECT sha256, imported_at, actor FROM cyber2027_import ORDER BY id DESC LIMIT 1").fetchone()
        pending = conn.execute(
            """SELECT count(*) c FROM send_queue q JOIN cyber2027_series s ON s.id=q.cyber2027_series_id
               JOIN cyber2027_business b ON b.id=s.business_id
               WHERE q.cyber2027_series_id IS NOT NULL AND q.status='pending' AND b.workspace_id=?""", (wsid,)
        ).fetchone()["c"]
        return {
            "program_key": c27.PROGRAM_KEY, "business_counts": counts, "series_phases": series,
            "content_records": int(content_n), "content_complete": int(content_n) == 35,
            "last_import": dict(imported) if imported else None, "pending_queue_rows": int(pending),
        }
    finally:
        conn.close()


@router.post("/api/cyber2027/preview")
def preview_endpoint(payload: dict[str, Any], request: Request):
    """Dry-run audience preview: evaluates eligibility for candidate dots and returns
    the allowed/excluded/held breakdown with reasons. Never enrolls, never queues."""
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        _enforce(conn, request, "analyst")
        dots = payload.get("dot_numbers") or []
        if not dots or len(dots) > 500:
            raise HTTPException(status_code=422, detail="1-500 dot_numbers required")
        from datetime import date as _date
        out = {"eligible": [], "excluded": [], "held": []}
        for dot in dots:
            lead = eligibility_lookup(conn, str(dot).strip())
            if lead is None:
                out["held"].append({"dot_number": dot, "reasons": ["held: no registry record"]})
                continue
            decision = c27.evaluate_eligibility(lead, datetime.now(c27.BUSINESS_TZ).date(), warmup_active=c27.warmup_is_active(conn))
            bucket = out["eligible"] if decision["verdict"] == "eligible" else (out["excluded"] if decision["verdict"] == "excluded" else out["held"])
            entry = {"dot_number": dot, "legal_name": lead.get("legal_name"), "fleet": decision["evidence"].get("fleet")}
            if decision["reasons"]:
                entry["reasons"] = decision["reasons"]
            if decision["verdict"] == "eligible":
                key = c27.canonical_business_key(lead.get("legal_name") or "", lead.get("phy_street") or "", lead.get("phy_city") or "", lead.get("phy_state") or "")
                entry["arm"] = c27.assign_arm(key)
            bucket.append(entry)
        out["counts"] = {"eligible": len(out["eligible"]), "excluded": len(out["excluded"]), "held": len(out["held"])}
        return out
    finally:
        conn.close()


@router.post("/api/cyber2027/enroll")
def enroll_endpoint(payload: dict[str, Any], request: Request):
    """Manual enrollment of one verified business. Direct API calls cannot lower the
    50-truck minimum or bypass the policy — the same evaluate_eligibility decides here."""
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        email, wsid = _enforce(conn, request, "recruiter")
        dot = str(payload.get("dot_number") or "").strip()
        evidence = (payload.get("permission_evidence") or "").strip()
        if not dot:
            raise HTTPException(status_code=422, detail="dot_number required")
        lead = eligibility_lookup(conn, dot)
        if lead is None:
            raise HTTPException(status_code=404, detail="no registry record for this DOT")
        result = c27.enroll_business(conn, wsid, lead, evidence, f"manual:{email}",
                                     datetime.now(UTC).isoformat(), on_date=datetime.now(c27.BUSINESS_TZ).date())
        return result
    finally:
        conn.close()


@router.post("/api/cyber2027/reconcile")
def reconcile_endpoint(request: Request):
    """Operator-triggered reconcile pass (also runs automatically with queue processing)."""
    conn = _conn()
    try:
        _, wsid = _enforce(conn, request, "campaign_manager")
        traces = run_reconcile(conn, workspace_id=wsid)
        return {"ok": True, "series_processed": len(traces), "traces": traces[:50]}
    finally:
        conn.close()


@router.get("/api/cyber2027/panel")
def panel_endpoint(request: Request):
    """The operator surface data: exclusion breakdown with reasons, series pipeline,
    next-send preview with issue numbers, content-approval status, sender checks and
    per-arm KPIs. Unknown values stay unavailable — never fabricated."""
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        _enforce(conn, request, "viewer")
        wsid = cyber_workspace_id(conn)

        # exclusion breakdown with reasons aggregated
        breakdown: dict[str, dict[str, int]] = {"eligible": {}, "excluded": {}, "held": {}}
        for row in conn.execute("SELECT status, eligibility_json FROM cyber2027_business WHERE workspace_id=?", (wsid,)).fetchall():
            try:
                dec = json.loads(row["eligibility_json"] or "{}")
            except Exception:
                dec = {}
            status = row["status"] if row["status"] in ("active", "eligible") else row["status"]
            bucket = "eligible" if status in ("active", "eligible") else (status if status in breakdown else "held")
            for reason in dec.get("reasons") or ["(no reasons recorded)"]:
                key = reason.split(":")[0] + ": " + reason.split(": ")[-1][:60] if ":" in reason else reason[:60]
                breakdown.setdefault(bucket, {}).setdefault(key, 0)
                breakdown[bucket][key] += 1

        # pipeline: per-phase counts + next-send preview
        series_rows = conn.execute(
            """SELECT s.*, b.dot_number, b.legal_name, b.arm, b.email FROM cyber2027_series s
               JOIN cyber2027_business b ON b.id=s.business_id WHERE b.workspace_id=?""", (wsid,)
        ).fetchall()
        from datetime import date as _date
        today = datetime.now(c27.BUSINESS_TZ).date()
        upcoming = []
        phases: dict[str, int] = {}
        for r in series_rows:
            state = c27.series_state(r)
            phases[state["phase"]] = phases.get(state["phase"], 0) + 1
            action = c27.next_action(state, today)
            if action and action.get("due"):
                if state["phase"] == "intro":
                    cid = c27.intro_content_id(action["n"], r["arm"], max(today, action["due"]))
                else:
                    cid = c27.newsletter_content_id(action["n"], r["arm"])
                upcoming.append({
                    "dot_number": r["dot_number"], "legal_name": r["legal_name"], "arm": r["arm"],
                    "kind": action["kind"], "step_or_issue": action["n"], "content_id": cid,
                    "due": action["due"].isoformat(),
                    "overdue_days": max(0, (today - action["due"]).days),
                })
        upcoming.sort(key=lambda x: x["due"])

        # content approvals + release blockers
        row = conn.execute("SELECT value FROM settings WHERE key='cyber2027_content_approvals'").fetchone()
        approvals = json.loads(row["value"]) if row else {}
        gates = {
            "C2A": c27.content_release_blockers("C2A", approvals),
            "C3A": c27.content_release_blockers("C3A", approvals),
            "C3B": c27.content_release_blockers("C3B", approvals),
            "C4A": c27.content_release_blockers("C4A", approvals),
        }
        gates = {k: v for k, v in gates.items() if v}

        # sender checks
        senders = []
        for a in conn.execute("SELECT sender_email, sender_name, enabled, daily_limit FROM sender_accounts WHERE workspace_id=?", (wsid,)).fetchall():
            senders.append({"sender_email": a["sender_email"], "sender_name": a["sender_name"],
                            "enabled": bool(a["enabled"]), "daily_limit": a["daily_limit"]})
        postal_row = conn.execute("SELECT value FROM settings WHERE key='postal_address'").fetchone()

        # per-arm KPIs from evidence — unavailable values stay null
        kpis: dict[str, dict[str, Any]] = {}
        for arm in ("A", "B"):
            biz_ids = [r[0] for r in conn.execute("SELECT id FROM cyber2027_business WHERE workspace_id=? AND arm=?", (wsid, arm)).fetchall()]
            k: dict[str, Any] = {"assigned_businesses": len(biz_ids)}
            if biz_ids:
                total_acc = 0
                for bid in biz_ids[:500]:
                    srow = conn.execute("SELECT acceptances_json FROM cyber2027_series WHERE business_id=?", (bid,)).fetchone()
                    if srow:
                        total_acc += len(json.loads(srow["acceptances_json"] or "[]"))
                k["accepted_sends"] = total_acc
            else:
                k["accepted_sends"] = 0
            for metric, sql in (
                ("interested_replies", "SELECT count(*) c FROM replies r JOIN cyber2027_business b ON b.dot_number=r.dot_number WHERE b.workspace_id=? AND b.arm=? AND coalesce(r.classification,'') LIKE 'positive%'"),
                ("bounces", None), ("complaints", None), ("optouts", None),
                ("score_requests", None), ("meetings", None), ("proposals", None), ("customers", None),
            ):
                if sql:
                    try:
                        v = conn.execute(sql, (wsid, arm)).fetchone()
                        k[metric] = int(v["c"] or 0) if v else 0
                    except Exception:
                        k[metric] = None
                else:
                    k[metric] = None  # not yet measurable — unavailable, never fabricated
            kpis[arm] = k

        paused_row = conn.execute("SELECT value FROM settings WHERE key='cyber2027_paused'").fetchone()
        return {
            "program_key": c27.PROGRAM_KEY,
            "fleet_rule": f"active US freight motor carriers with {c27.MIN_TRUCKS}+ trucks/truck tractors; evidence within {c27.FLEET_EVIDENCE_MAX_AGE_MONTHS} months",
            "exclusion_breakdown": breakdown,
            "series_phases": phases,
            "upcoming": upcoming[:50],
            "content_approvals": approvals,
            "release_blockers": gates,
            "senders": senders,
            "postal_address_present": bool(postal_row and (postal_row["value"] or "").strip()),
            "program_paused": bool(paused_row and paused_row["value"] in ("1", "true")),
            "kpis_by_arm": kpis,
        }
    finally:
        conn.close()


@router.post("/api/cyber2027/pause")
def pause_endpoint(payload: dict[str, Any], request: Request):
    """Campaign-specific pause — distinct from the global sending pause. Paused state
    blocks reconcile enqueueing; it never cancels evidence already recorded."""
    conn = _conn()
    try:
        email, wsid = _enforce(conn, request, "campaign_manager")
        paused = bool((payload or {}).get("paused", True))
        conn.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES('cyber2027_paused',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ("1" if paused else "0", datetime.now(UTC).isoformat()),
        )
        conn.commit()
        return {"ok": True, "program_paused": paused, "recorded_by": email}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# autofill plan — read-only mass-eligibility scan over the registry.
# The plan phase NEVER enrolls anything; commit is a separate approval-gated surface.
# ---------------------------------------------------------------------------

def _run_plan_job(job_id: int) -> None:
    """Background driver: own connection (sqlite connections are thread-bound), batch loop
    until done or failed. A crash leaves the job row in 'running' — the next plan request
    can resume it because the cursor is batch-persisted."""
    conn = _conn()
    try:
        from app.ses import ensure_fmcsa_attached
        ensure_fmcsa_attached(conn)
        for _ in range(400):  # 400 batches x 500 = 200k scan ceiling — generous over registry size
            out = c27.autofill_scan_batch(conn, job_id, batch_size=500)
            if not out.get("ok") or out.get("done"):
                return
    except Exception as exc:
        try:
            conn.execute(
                "UPDATE cyber2027_autofill_job SET status='failed', error=?, updated_at=? WHERE id=?",
                (str(exc)[:300], datetime.now(UTC).isoformat(), int(job_id)),
            )
            conn.commit()
        except Exception:
            pass
    finally:
        conn.close()


# Adversarial-review finding (round 25): two near-simultaneous plan/commit requests used to
# spawn two worker threads on the SAME job — enrollment correctness survived via idempotent
# dedupe, but counts could double-count and the batch-persisted cursor could regress. This
# in-process guard makes job execution single-threaded per job id within one process.
import threading as _threading

_job_threads_lock = _threading.Lock()
_active_job_ids: set = set()


def _spawn_job_thread(job_id: int, target) -> bool:
    """Start target(job_id) in a daemon thread unless one is already running for this job.
    Returns False when a thread already owns the job — the caller response is unchanged
    either way (same job_id, same resume semantics)."""
    with _job_threads_lock:
        if int(job_id) in _active_job_ids:
            return False
        _active_job_ids.add(int(job_id))

    def runner():
        try:
            target(int(job_id))
        finally:
            with _job_threads_lock:
                _active_job_ids.discard(int(job_id))

    _threading.Thread(target=runner, daemon=True).start()
    return True


@router.post("/api/cyber2027/autofill/plan")
def autofill_plan_endpoint(request: Request):
    """Start (or resume) a read-only mass-eligibility scan. Idempotent per caller key:
    the same idempotency_key returns the existing job instead of duplicating the scan."""
    conn = _conn()
    try:
        email, wsid = _enforce(conn, request, "analyst")
        c27.ensure_cyber2027_schema(conn)
        from app.ses import ensure_fmcsa_attached
        if not ensure_fmcsa_attached(conn):
            raise HTTPException(status_code=503, detail="registry unavailable — cannot scan")
        idem = request.headers.get("x-idempotency-key") or ""
        if idem:
            existing = conn.execute(
                "SELECT id FROM cyber2027_autofill_job WHERE workspace_id=? AND idempotency_key=? AND mode='plan' ORDER BY id DESC LIMIT 1",
                (wsid, idem),
            ).fetchone()
            if existing:
                return {"job_id": existing["id"], "resumed": True}
        # one live plan per workspace — a running job is resumed, never duplicated
        running = conn.execute(
            "SELECT id FROM cyber2027_autofill_job WHERE workspace_id=? AND mode='plan' AND status='running' ORDER BY id DESC LIMIT 1",
            (wsid,),
        ).fetchone()
        if running:
            job_id = running["id"]
        else:
            ts = datetime.now(UTC).isoformat()
            cur = conn.execute(
                """INSERT INTO cyber2027_autofill_job(workspace_id, idempotency_key, mode, status, actor, created_at, updated_at)
                   VALUES(?,?,'plan','running',?,?,?)""",
                (wsid, idem or "", email or "", ts, ts),
            )
            conn.commit()
            job_id = cur.lastrowid
        _spawn_job_thread(job_id, _run_plan_job)
        return {"job_id": int(job_id), "resumed": bool(running)}
    finally:
        conn.close()


@router.get("/api/cyber2027/autofill/jobs/{job_id}")
def autofill_job_status(job_id: int, request: Request):
    conn = _conn()
    try:
        email, wsid = _enforce(conn, request, "analyst")
        c27.ensure_cyber2027_schema(conn)
        job = conn.execute(
            "SELECT * FROM cyber2027_autofill_job WHERE id=? AND workspace_id=?",
            (int(job_id), wsid),
        ).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="job not found in this workspace")
        counts = json.loads(job["counts_json"] or "{}")
        return {
            "job_id": job["id"], "status": job["status"], "mode": job["mode"],
            "counts": c27.autofill_plan_counts_public(counts),
            "samples": json.loads(job["samples_json"] or "{}"),
            "error": job["error"] or "", "actor": job["actor"] or "",
            "created_at": job["created_at"], "finished_at": job["finished_at"] or "",
        }
    finally:
        conn.close()


def _run_commit_job(job_id: int) -> None:
    conn = _conn()
    try:
        from app.ses import ensure_fmcsa_attached
        ensure_fmcsa_attached(conn)
        for _ in range(1000):  # 1000 x 200 = 200k ceiling, generous over registry size
            out = c27.autofill_commit_batch(conn, job_id, batch_size=200)
            if not out.get("ok") or out.get("done"):
                return
    except Exception as exc:
        try:
            conn.execute(
                "UPDATE cyber2027_autofill_job SET status='failed', error=?, updated_at=? WHERE id=?",
                (str(exc)[:300], datetime.now(UTC).isoformat(), int(job_id)),
            )
            conn.commit()
        except Exception:
            pass
    finally:
        conn.close()


@router.post("/api/cyber2027/autofill/commit")
async def autofill_commit_endpoint(request: Request):
    """Mass-enroll the eligible 15+ shortlist with one operator-entered blanket attestation
    (Stan-approved commit model, 2026-12-28). The same evidence string is recorded on every
    business row it creates — the per-business audit trail is honest about what it is:
    one batch attestation, not per-business permission. Fresh eligibility re-evaluation at
    commit time; enrollment dedupe makes the batch restartable and repeat-safe.
    campaign_manager+ only, evidence required, explicit confirm required."""
    conn = _conn()
    try:
        email, wsid = _enforce(conn, request, "campaign_manager")
        c27.ensure_cyber2027_schema(conn)
        from app.ses import ensure_fmcsa_attached
        if not ensure_fmcsa_attached(conn):
            raise HTTPException(status_code=503, detail="registry unavailable — cannot enroll")
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        evidence = (payload.get("permission_evidence") or "").strip()
        if len(evidence) < 10:
            raise HTTPException(status_code=400, detail="permission_evidence is required — the blanket attestation recorded on every enrolled business (min 10 chars)")
        if payload.get("confirm") is not True:
            raise HTTPException(status_code=400, detail="confirm must be exactly true — mass enrollment is a deliberate act")
        running = conn.execute(
            "SELECT id FROM cyber2027_autofill_job WHERE workspace_id=? AND mode='commit' AND status='running' ORDER BY id DESC LIMIT 1",
            (wsid,),
        ).fetchone()
        if running:
            job_id = running["id"]
            resumed = True
        else:
            ts = datetime.now(UTC).isoformat()
            cur = conn.execute(
                """INSERT INTO cyber2027_autofill_job(workspace_id, idempotency_key, mode, status, criteria_json, actor, created_at, updated_at)
                   VALUES(?,?,'commit','running',?,?,?,?)""",
                (wsid, "", json.dumps({"permission_evidence": evidence}), email or "", ts, ts),
            )
            conn.commit()
            job_id = cur.lastrowid
            resumed = False
        _spawn_job_thread(job_id, _run_commit_job)
        return {"job_id": int(job_id), "resumed": resumed}
    finally:
        conn.close()


@router.get("/api/cyber2027/header-scoring-preview")
def header_scoring_preview(request: Request):
    """Private feature-flagged preview of the web-security HTTP header subscore.
    Synthetic demonstration data only — no evidence collection exists yet. Accepts
    no input: no URLs, no header uploads, no scores. Gated behind the explicit
    cyber_header_preview settings flag; invisible without it. Workspace isolation
    enforced through the same cyber-viewer path as every other cyber endpoint."""
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        _enforce(conn, request, "viewer")
        flag = conn.execute("SELECT value FROM settings WHERE key='cyber_header_preview'").fetchone()
        if not flag or str(flag["value"] if isinstance(flag, sqlite3.Row) else flag[0]).strip() != "1":
            raise HTTPException(status_code=404, detail="not found")
        from app.cyber2027_scoring_preview import demonstration
        return demonstration()
    finally:
        conn.close()


@router.post("/api/cyber2027/copydrafts/load")
def copydrafts_load(request: Request):
    """Load the FleetScore v2 kit copy revisions as PENDING-REVIEW drafts. Never
    touches live copy — application is a separate approved step that does not exist yet."""
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        _enforce(conn, request, "campaign_manager")
        from pathlib import Path
        from app.cyber2027_copydraft import load_drafts
        path = Path(__file__).resolve().parents[1] / "docs" / "fleetscore-copy-draft.json"
        result = load_drafts(conn, str(path), c27.PROGRAM_KEY)
        return result
    finally:
        conn.close()


@router.get("/api/cyber2027/copydrafts")
def copydrafts_list(request: Request):
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        _enforce(conn, request, "viewer")
        from app.cyber2027_copydraft import list_drafts
        return {"drafts": list_drafts(conn, c27.PROGRAM_KEY)}
    finally:
        conn.close()


PDF_SETTING_FIELDS = (
    "report_title", "advisor_name", "advisor_title", "phone", "email",
    "website", "booking_url", "score_url", "brand_line", "disclaimer",
    "navy", "teal", "enabled", "sections", "template",
)


def _pdf_settings_key(wsid: int) -> str:
    return "pdf_report_settings_w%d" % wsid


def load_pdf_settings(conn, wsid: int) -> dict:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (_pdf_settings_key(wsid),)).fetchone()
    if row:
        try:
            import json as _j
            return _j.loads(row["value"] if isinstance(row, sqlite3.Row) else row[0])
        except Exception:
            return {}
    return {}


def save_pdf_settings(conn, wsid: int, payload: dict, actor: str) -> dict:
    import json as _j
    from datetime import datetime, timezone
    clean = {}
    for field in PDF_SETTING_FIELDS:
        if field in payload:
            v = payload[field]
            if field in ("booking_url", "score_url", "website"):
                v = str(v or "").strip()
                if v and not v.startswith("https://"):
                    raise HTTPException(status_code=422, detail="%s must be an https URL" % field)
                # booking CTA must lead to the video-first /book gate, never a direct
                # third-party calendar link (spec: booking requirements preserved)
                if field == "booking_url" and v:
                    from urllib.parse import urlparse as _up
                    path = _up(v).path.rstrip("/")
                    if path != "/book":
                        raise HTTPException(status_code=422, detail="booking_url must point at the video-first /book page")
            elif field == "template":
                v = str(v or "standard").strip().lower() or "standard"
                if v not in ("standard", "compact"):
                    raise HTTPException(status_code=422, detail="template must be one of: standard, compact")
            if field == "enabled":
                v = "1" if str(v) in ("1", "true", True) else "0"
            elif field in ("navy", "teal"):
                v = str(v or "").strip()
                if v and not (len(v) in (4, 7) and v.startswith("#")):
                    raise HTTPException(status_code=422, detail="%s must be a hex color" % field)
            else:
                v = str(v or "").strip()[:500]
            clean[field] = v
    prior = load_pdf_settings(conn, wsid)
    merged = dict(prior)
    merged.update(clean)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (_pdf_settings_key(wsid), _j.dumps(merged), now))
    hist_key = _pdf_settings_key(wsid) + "_history"
    hrow = conn.execute("SELECT value FROM settings WHERE key=?", (hist_key,)).fetchone()
    try:
        history = _j.loads((hrow["value"] if isinstance(hrow, sqlite3.Row) else hrow[0])) if hrow else []
    except Exception:
        history = []
    history.append({"at": now, "actor": actor, "settings": merged})
    history = history[-50:]
    conn.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (hist_key, _j.dumps(history), now))
    conn.commit()
    return merged


@router.get("/api/cyber2027/pdf-report-settings")
def pdf_report_settings_get(request: Request):
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        wsid = cyber_workspace_id(conn)
        _enforce(conn, request, "viewer")
        settings = load_pdf_settings(conn, wsid)
        hist_key = _pdf_settings_key(wsid) + "_history"
        import json as _j
        hrow = conn.execute("SELECT value FROM settings WHERE key=?", (hist_key,)).fetchone()
        try:
            history = _j.loads((hrow["value"] if isinstance(hrow, sqlite3.Row) else hrow[0])) if hrow else []
        except Exception:
            history = []
        return {"settings": settings, "version_count": len(history),
                "history": [{"at": h.get("at"), "actor": h.get("actor")} for h in reversed(history[-10:])]}
    finally:
        conn.close()


@router.post("/api/cyber2027/pdf-report-settings")
def pdf_report_settings_post(request: Request, payload: dict = Body(...)):
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        wsid = cyber_workspace_id(conn)
        email, _ = _enforce(conn, request, "campaign_manager")
        return {"settings": save_pdf_settings(conn, wsid, payload, str(email))}
    finally:
        conn.close()


@router.get("/api/cyber2027/pdf-report-preview")
def pdf_report_preview(request: Request):
    """Render the sample report with the operator's current settings applied —
    what-you-see-is-what-ships preview. Operator-only, in-memory, never stored."""
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        wsid = cyber_workspace_id(conn)
        _enforce(conn, request, "viewer")
        settings = load_pdf_settings(conn, wsid)
    finally:
        conn.close()
    from fastapi.responses import Response
    from app.fleetscore.pdfreport.engine import build_report, normalize_template
    from app.fleetscore.routes import SAMPLE_ROWS, SAMPLE_ROWS_HIGH, SAMPLE_ROWS_LOW
    variant = request.query_params.get("variant", "medium")
    template = request.query_params.get("template") or settings.get("template") or "standard"
    try:
        template = normalize_template(template)
    except ValueError:
        raise HTTPException(status_code=422, detail="template must be one of: standard, compact")
    rows = {"high": SAMPLE_ROWS_HIGH, "low": SAMPLE_ROWS_LOW}.get(variant, SAMPLE_ROWS)
    score = sum(r["value"] for r in rows)
    snap = {"domain": "sample-greatlakes-hauling.example.com", "rows": rows, "score": score,
            "receipt": "preview", "generated_at": "2026-12-29T12:00:00+00:00"}
    branding = dict(settings)
    branding["template"] = template
    pdf = build_report(snap, branding, template=template)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="report-preview.pdf"',
                             "Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@router.get("/api/cyber2027/pdf-report-metrics")
def pdf_report_metrics(request: Request):
    """Privacy-conscious aggregate report analytics (spec section 8): day-bucketed
    counters only — no domains, tokens, recipients or findings content. Operator-only."""
    conn = _conn()
    try:
        c27.ensure_cyber2027_schema(conn)
        cyber_workspace_id(conn)
        _enforce(conn, request, "viewer")
    finally:
        conn.close()
    import os, sqlite3 as _sq, time as _t
    path = os.environ.get("SCORE_DB", "score.db")
    out = {}
    try:
        mconn = _sq.connect(path, timeout=5)
        try:
            since = _t.strftime("%Y-%m-%d", _t.gmtime(_t.time() - 30 * 86400))
            for day, metric, count in mconn.execute(
                    "SELECT day, metric, count FROM report_metrics WHERE day >= ? ORDER BY day", (since,)):
                out.setdefault(day, {})[metric] = count
        finally:
            mconn.close()
    except Exception:
        pass  # metrics table may not exist yet — empty is honest
    days = sorted(out.keys())
    totals = {}
    for d in days:
        for k, v in out[d].items():
            totals[k] = totals.get(k, 0) + v
    gen = totals.get("reports_generated", 0)
    ms = totals.get("report_gen_ms_total", 0)
    return {
        "days": {d: out[d] for d in days},
        "totals": totals,
        "avg_generation_ms": round(ms / gen) if gen else None,
        "cta_conversion": (round(totals.get("cta_clicks", 0) / totals["assessments_completed"], 3)
                           if totals.get("assessments_completed") else None),
    }


# ---------------- P0 conversion funnel (spec sections 7/9) ----------------

FUNNEL_ORDER = [
    "page_view", "sample_report_click", "calculator_interaction", "assessment_started",
    "assessment_completed", "pdf_downloaded", "pro_report_downloaded", "booking_cta_click",
    "threat_scenario_opened", "faq_opened", "video_slot_click", "hero_cta_click", "calculator_cta_click",
]


def _funnel_conn():
    """The funnel store lives in score.db — the public surface's database — deliberately
    separate from outreach data. Read-only here."""
    import os as _os
    from pathlib import Path as _P
    path = _os.environ.get("SCORE_DB", str(_P.cwd() / "data" / "score.db"))
    if not _P(path).exists():
        return None
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


@router.get("/api/cyber2027/funnel")
def funnel_endpoint(request: Request, days: int = 7):
    """Complete conversion funnel with drop-off at every measured step, segmented by
    variant and campaign source. Anonymous pseudonymous events only — this endpoint
    can never expose domains, emails or findings because the store cannot hold them."""
    conn = _conn()
    try:
        _enforce(conn, request, "viewer")
    finally:
        conn.close()
    days = max(1, min(int(days or 7), 90))
    fc = _funnel_conn()
    if fc is None:
        return {"available": False, "reason": "no funnel data yet", "steps": [], "by_variant": {}, "by_src": {}}
    try:
        exists = fc.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='funnel_event'").fetchone()
        if not exists:
            return {"available": False, "reason": "no funnel data yet", "steps": [], "by_variant": {}, "by_src": {}}
        since = time.time() - days * 86400
        counts = {}
        visitors_by_step = {}
        for row in fc.execute("SELECT event, count(*) n, count(distinct visitor) v FROM funnel_event WHERE ts >= ? GROUP BY event", (since,)).fetchall():
            counts[row["event"]] = {"events": int(row["n"]), "unique_visitors": int(row["v"])}
        steps = []
        for ev in FUNNEL_ORDER:
            if ev in counts:
                steps.append({"event": ev, **counts[ev]})
        for ev in sorted(set(counts) - set(FUNNEL_ORDER)):
            steps.append({"event": ev, **counts[ev]})
        by_variant = {}
        for row in fc.execute(
            "SELECT variant, event, count(distinct visitor) v FROM funnel_event WHERE ts >= ? AND event IN ('page_view','assessment_completed','booking_cta_click') GROUP BY variant, event",
            (since,),
        ).fetchall():
            by_variant.setdefault(row["variant"] or "(none)", {})[row["event"]] = int(row["v"])
        by_src = {}
        for row in fc.execute(
            "SELECT src, count(distinct visitor) v, count(*) n FROM funnel_event WHERE ts >= ? AND src != '' GROUP BY src ORDER BY v DESC LIMIT 20",
            (since,),
        ).fetchall():
            by_src[row["src"]] = {"unique_visitors": int(row["v"]), "events": int(row["n"])}
        total_visitors = fc.execute("SELECT count(distinct visitor) v FROM funnel_event WHERE ts >= ?", (since,)).fetchone()["v"]
        return {
            "available": True, "days": days, "unique_visitors": int(total_visitors or 0),
            "steps": steps, "by_variant": by_variant, "by_src": by_src,
        }
    finally:
        fc.close()


# ---------------- testimonial management (P0 5H) — approval-gated, never manufactured ----------------
def _testimonial_conn():
    import os as _os
    from pathlib import Path as _P
    path = _os.environ.get("SCORE_DB", str(_P.cwd() / "data" / "score.db"))
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS testimonial(
             id TEXT PRIMARY KEY, quote TEXT NOT NULL, author TEXT NOT NULL,
             role TEXT NOT NULL DEFAULT '', company TEXT NOT NULL,
             status TEXT NOT NULL DEFAULT 'draft',
             created REAL NOT NULL, reviewed REAL, reviewed_by TEXT NOT NULL DEFAULT '')""")
    conn.commit()
    return conn


def _valid_testimonial_fields(body: dict) -> tuple[str, str, str, str]:
    quote = (body.get("quote") or "").strip()
    author = (body.get("author") or "").strip()
    role = (body.get("role") or "").strip()
    company = (body.get("company") or "").strip()
    if not (10 <= len(quote) <= 500):
        raise HTTPException(400, "quote must be 10-500 characters")
    if not (2 <= len(author) <= 100):
        raise HTTPException(400, "author name required (2-100 chars)")
    if not (2 <= len(company) <= 100):
        raise HTTPException(400, "company required (2-100 chars)")
    if len(role) > 100:
        raise HTTPException(400, "role too long")
    for field, val in (("quote", quote), ("author", author), ("company", company), ("role", role)):
        if "<" in val or ">" in val:
            raise HTTPException(400, f"{field}: angle brackets not allowed")
    return quote, author, role, company


@router.get("/api/cyber2027/testimonials")
async def list_testimonials(request: Request):
    conn = _conn()
    _enforce(conn, request, "viewer")
    tc = _testimonial_conn()
    try:
        rows = tc.execute("SELECT * FROM testimonial ORDER BY created DESC LIMIT 200").fetchall()
        return {"testimonials": [dict(r) for r in rows]}
    finally:
        tc.close()


@router.post("/api/cyber2027/testimonials")
async def create_testimonial(request: Request, body: dict = Body(...)):
    """Creates a DRAFT only — public visibility requires the separate approve action,
    so no single mistake or injection can publish anything."""
    conn = _conn()
    email, _ = _enforce(conn, request, "recruiter")
    quote, author, role, company = _valid_testimonial_fields(body)
    import time as _t
    import uuid as _u
    tid = _u.uuid4().hex[:16]
    tc = _testimonial_conn()
    try:
        tc.execute("INSERT INTO testimonial VALUES(?,?,?,?,?,'draft',?,?, '')",
                   (tid, quote, author, role, company, _t.time(), None))
        tc.commit()
        return {"id": tid, "status": "draft"}
    finally:
        tc.close()


@router.post("/api/cyber2027/testimonials/{tid}/review")
async def review_testimonial(request: Request, tid: str, body: dict = Body(...)):
    """Approve or reject. The operator attests implicitly by approving: this is a real
    quote from a real customer who gave permission. Rejected/approved are both review
    outcomes; re-review is allowed so mistakes are correctable."""
    conn = _conn()
    email, _ = _enforce(conn, request, "recruiter")
    action = (body.get("action") or "").strip()
    if action not in ("approve", "reject", "unpublish"):
        raise HTTPException(400, "action must be approve, reject or unpublish")
    if not isinstance(tid, str) or len(tid) > 32:
        raise HTTPException(400, "invalid id")
    tc = _testimonial_conn()
    try:
        row = tc.execute("SELECT id, status FROM testimonial WHERE id=?", (tid,)).fetchone()
        if not row:
            raise HTTPException(404, "not found")
        newstatus = {"approve": "approved", "reject": "rejected", "unpublish": "draft"}[action]
        import time as _t
        tc.execute("UPDATE testimonial SET status=?, reviewed=?, reviewed_by=? WHERE id=?",
                   (newstatus, _t.time(), email or "", tid))
        tc.commit()
        return {"id": tid, "status": newstatus}
    finally:
        tc.close()


# ---------------- content management (P0 section 12): draft/publish/version/rollback ----------------
CMS_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{1,60}$")


def _cms_conn():
    import os as _os
    from pathlib import Path as _P
    conn = sqlite3.connect(_os.environ.get("SCORE_DB", str(_P.cwd() / "data" / "score.db")), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS content_record(
             key TEXT PRIMARY KEY, draft TEXT NOT NULL DEFAULT '', published TEXT NOT NULL DEFAULT '',
             version INTEGER NOT NULL DEFAULT 0, updated_by TEXT NOT NULL DEFAULT '',
             updated REAL NOT NULL DEFAULT 0, published_at REAL NOT NULL DEFAULT 0)""")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS content_version(
             key TEXT NOT NULL, version INTEGER NOT NULL, text TEXT NOT NULL,
             published_by TEXT NOT NULL DEFAULT '', published_at REAL NOT NULL,
             PRIMARY KEY(key, version))""")
    conn.commit()
    return conn


@router.get("/api/cyber2027/content")
async def cms_list(request: Request):
    conn = _conn()
    _enforce(conn, request, "viewer")
    cc = _cms_conn()
    try:
        rows = cc.execute("SELECT * FROM content_record ORDER BY key").fetchall()
        return {"records": [dict(r) for r in rows]}
    finally:
        cc.close()


@router.put("/api/cyber2027/content/{key}")
async def cms_save_draft(request: Request, key: str, body: dict = Body(...)):
    """Save draft text. Drafts never affect the public page — only publish does.
    Angle brackets rejected: content renders via textContent everywhere, so markup
    in copy is always a mistake, never a feature."""
    conn = _conn()
    email, _ = _enforce(conn, request, "recruiter")
    if not CMS_KEY_RE.fullmatch(key or ""):
        raise HTTPException(400, "invalid key shape")
    text = body.get("text")
    if not isinstance(text, str) or not (1 <= len(text.strip()) <= 2000):
        raise HTTPException(400, "text must be 1-2000 characters")
    if "<" in text or ">" in text:
        raise HTTPException(400, "angle brackets not allowed in copy")
    import time as _t
    cc = _cms_conn()
    try:
        cc.execute(
            "INSERT INTO content_record(key, draft, updated_by, updated) VALUES(?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET draft=excluded.draft, updated_by=excluded.updated_by, updated=excluded.updated",
            (key, text.strip(), email or "", _t.time()))
        cc.commit()
        return {"key": key, "draft_saved": True}
    finally:
        cc.close()


@router.post("/api/cyber2027/content/{key}/publish")
async def cms_publish(request: Request, key: str):
    """Publish the current draft: archives the prior published text as a version,
    increments version, copies draft→published. Atomic per key."""
    conn = _conn()
    email, _ = _enforce(conn, request, "recruiter")
    if not CMS_KEY_RE.fullmatch(key or ""):
        raise HTTPException(400, "invalid key shape")
    import time as _t
    cc = _cms_conn()
    try:
        row = cc.execute("SELECT * FROM content_record WHERE key=?", (key,)).fetchone()
        if not row or not row["draft"].strip():
            raise HTTPException(409, "no draft to publish")
        now = _t.time()
        if row["published"]:
            cc.execute(
                "INSERT OR REPLACE INTO content_version(key, version, text, published_by, published_at) VALUES(?,?,?,?,?)",
                (key, row["version"], row["published"], row["updated_by"], row["published_at"]))
        newversion = row["version"] + 1
        cc.execute(
            "UPDATE content_record SET published=draft, version=?, published_at=? WHERE key=?",
            (newversion, now, key))
        cc.commit()
        return {"key": key, "version": newversion, "published": True}
    finally:
        cc.close()


@router.get("/api/cyber2027/content/{key}/versions")
async def cms_versions(request: Request, key: str):
    conn = _conn()
    _enforce(conn, request, "viewer")
    cc = _cms_conn()
    try:
        rows = cc.execute(
            "SELECT version, text, published_by, published_at FROM content_version WHERE key=? ORDER BY version DESC LIMIT 50",
            (key,)).fetchall()
        return {"key": key, "versions": [dict(r) for r in rows]}
    finally:
        cc.close()


@router.post("/api/cyber2027/content/{key}/rollback/{version}")
async def cms_rollback(request: Request, key: str, version: int):
    """Rollback = publish an archived version as the new current version. Never rewrites
    history — rollback itself is a new version, so the audit trail stays complete."""
    conn = _conn()
    email, _ = _enforce(conn, request, "recruiter")
    import time as _t
    cc = _cms_conn()
    try:
        archived = cc.execute(
            "SELECT text FROM content_version WHERE key=? AND version=?", (key, version)).fetchone()
        if not archived:
            raise HTTPException(404, "version not found")
        row = cc.execute("SELECT * FROM content_record WHERE key=?", (key,)).fetchone()
        if not row:
            raise HTTPException(404, "key not found")
        now = _t.time()
        cc.execute(
            "INSERT OR REPLACE INTO content_version(key, version, text, published_by, published_at) VALUES(?,?,?,?,?)",
            (key, row["version"], row["published"], row["updated_by"], row["published_at"]))
        newversion = row["version"] + 1
        cc.execute(
            "UPDATE content_record SET published=?, draft=?, version=?, published_at=?, updated_by=? WHERE key=?",
            (archived["text"], archived["text"], newversion, now, email or "", key))
        cc.commit()
        return {"key": key, "version": newversion, "rolled_back_to": version}
    finally:
        cc.close()


# ---------------- booking reconciliation (P0: uncertain bookings need operator resolution) ----------------
def _score_conn():
    import os
    from pathlib import Path
    path = os.environ.get("SCORE_DB", str(Path.cwd() / "data" / "score.db"))
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_resolution_cols(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(booking_attempt)").fetchall()}
    if not cols:
        return False
    for col, ddl in (("resolved_at", "ALTER TABLE booking_attempt ADD COLUMN resolved_at REAL"),
                     ("resolved_by", "ALTER TABLE booking_attempt ADD COLUMN resolved_by TEXT NOT NULL DEFAULT ''"),
                     ("resolution_note", "ALTER TABLE booking_attempt ADD COLUMN resolution_note TEXT NOT NULL DEFAULT ''")):
        if col not in cols:
            conn.execute(ddl)
    conn.commit()
    return True


@router.get("/api/cyber2027/bookings")
async def list_bookings(request: Request, status: str = "", limit: int = 100):
    """Operator booking reconciliation list — default view surfaces the uncertain
    queue first since those are the ones needing human resolution."""
    conn = _conn()
    _enforce(conn, request, "viewer")
    limit = max(1, min(500, limit))
    sc = _score_conn()
    try:
        if not _ensure_resolution_cols(sc):
            return {"attempts": [], "note": "no booking attempts recorded yet"}
        base = "SELECT id, email, slot_start, timezone, status, provider_event_uri, error, created, updated, resolved_at, resolved_by, resolution_note FROM booking_attempt"
        params: tuple = ()
        if status:
            if status not in ("pending", "confirmed", "uncertain", "failed"):
                raise HTTPException(400, "unknown status")
            rows = sc.execute(base + " WHERE status=? ORDER BY updated DESC LIMIT ?", (status, limit)).fetchall()
        else:
            rows = sc.execute(base + " ORDER BY CASE status WHEN 'uncertain' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END, updated DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["created_iso"] = datetime.fromtimestamp(d["created"], tz=UTC).isoformat()
            d["updated_iso"] = datetime.fromtimestamp(d["updated"], tz=UTC).isoformat()
            out.append(d)
        counts = {row[0]: row[1] for row in sc.execute("SELECT status, COUNT(*) FROM booking_attempt GROUP BY status").fetchall()}
        return {"attempts": out, "counts": counts}
    finally:
        sc.close()


@router.post("/api/cyber2027/bookings/{attempt_id}/resolve")
async def resolve_booking(request: Request, attempt_id: str, body: dict = Body(...)):
    """Operator resolves an uncertain booking after manually verifying with the provider.
    Resolution is only possible FROM uncertain — confirmed/failed are terminal, and a
    resolved attempt records who resolved it for audit. Never auto-resolve: the whole
    point of uncertain is that a human checks the provider side."""
    conn = _conn()
    email, _wsid = _enforce(conn, request, "recruiter")
    resolution = (body.get("resolution") or "").strip()
    if resolution not in ("confirmed", "failed"):
        raise HTTPException(400, "resolution must be 'confirmed' or 'failed'")
    note = (body.get("note") or "")[:400]
    if not isinstance(attempt_id, str) or len(attempt_id) > 64:
        raise HTTPException(400, "invalid id")
    sc = _score_conn()
    try:
        if not _ensure_resolution_cols(sc):
            raise HTTPException(404, "no booking attempts")
        row = sc.execute("SELECT id, status FROM booking_attempt WHERE id=?", (attempt_id,)).fetchone()
        if not row:
            raise HTTPException(404, "attempt not found")
        if row["status"] != "uncertain":
            raise HTTPException(409, f"only uncertain attempts can be resolved (current: {row['status']})")
        import time as _t
        sc.execute(
            "UPDATE booking_attempt SET status=?, resolved_at=?, resolved_by=?, resolution_note=?, updated=? WHERE id=? AND status='uncertain'",
            (resolution, _t.time(), email or "", note, _t.time(), attempt_id))
        if sc.total_changes == 0:
            raise HTTPException(409, "attempt was resolved concurrently")
        sc.commit()
        return {"resolved": True, "id": attempt_id, "status": resolution}
    finally:
        sc.close()
