"""Round-5 Part B API surface: workspace/campaign context endpoints.
Every scoped read and mutation enforces membership SERVER-side — never a browser-only filter.
Cybersecurity content stays unconfigured/disabled; all campaign creation starts as draft."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.outreach import OUTREACH_DB_PATH
from app.workspaces import FMCSA_DB_PATH
from app.ses import now_iso
from app.audit import log_audit, read_audit
from app.tags import add_tag, remove_tag, tags_for_email, emails_with_tag, tag_counts
from app.assignments import assign_thread, unassign_thread, set_thread_status, assignments_map, my_assignments
from app.workspaces import (
    archive_campaign, wizard_start, wizard_update, wizard_review, wizard_complete, bootstrap_base_workspaces, campaign_senders, create_campaign, duplicate_campaign_structure,
    enroll_contact, ensure_workspace_schema, migrate_legacy_to_workspaces, pause_campaign,
    require_workspace_role, restore_campaign_to_draft, rollback_workspace_migration, shared_frequency_check, user_role,
)

router = APIRouter()


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(OUTREACH_DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    ensure_workspace_schema(conn)
    return conn


def actor_email(request: Request) -> str:
    try:
        from app.google_auth import current_email
        em = current_email(request) or ""
    except Exception:
        em = ""
    return em.lower()


def _memberships(conn, email: str) -> list[dict]:
    rows = conn.execute(
        """SELECT w.id, w.slug, w.name, w.brand_label, w.status, w.visual_color, w.configured, w.postal_address, w.signature_block, m.role
           FROM workspaces w JOIN workspace_memberships m ON m.workspace_id=w.id
           WHERE m.user_email=? ORDER BY w.id""",
        (email,),
    ).fetchall()
    return [dict(r) for r in rows]


@router.get("/api/workspaces")
def list_workspaces(request: Request):
    """B1: the operator's workspace switcher context — only workspaces they belong to,
    each with its campaign list and honest configuration state."""
    email = actor_email(request)
    conn = connect()
    try:
        ws_ids = bootstrap_base_workspaces(conn)
        # bootstrap owner membership for the primary operator on first use (truck provider only)
        primary = ""
        try:
            from app.ses import connect as sc, ses_settings
            c2 = sc()
            try:
                primary = (ses_settings(c2).get("operator_email") or ses_settings(c2).get("alert_email") or "").lower()
            finally:
                c2.close()
        except Exception:
            pass
        if email and email == primary:
            conn.execute(
                "INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,datetime('now'))",
                (ws_ids["truck-provider"], email, "owner"),
            )
            conn.commit()
        memberships = _memberships(conn, email)
        for m in memberships:
            camps = conn.execute(
                """SELECT c.id, c.name, l.lifecycle, l.sending_enabled, l.auto_enroll_enabled, l.purpose, l.audience_autofill, l.audience_min_trucks,
                          (SELECT count(*) FROM enrollments e WHERE e.campaign_id=c.id AND e.status='active') active_enrollments
                   FROM campaigns c JOIN campaign_workspace_link l ON l.campaign_id=c.id
                   WHERE l.workspace_id=? ORDER BY c.id""",
                (m["id"],),
            ).fetchall()
            m["campaigns"] = [dict(c) for c in camps]
        return {"workspaces": memberships, "actor": email}
    finally:
        conn.close()


@router.post("/api/workspaces")
def create_workspace_api(payload: dict, request: Request):
    """P16/P20 foundation: self-service workspace provisioning. any authenticated operator
    can create a business workspace — they become its owner. born DISABLED and unconfigured:
    safety invariants are structural, not courtesy. slug is immutable once chosen."""
    import re as _re
    email = actor_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="authentication required")
    conn = connect()
    try:
        ensure_workspace_schema(conn)
        name = (payload.get("name") or "").strip()[:120]
        if len(name) < 2:
            raise HTTPException(status_code=400, detail="workspace name required (2+ characters)")
        slug = (payload.get("slug") or "").strip().lower() or _re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        if not _re.match(r"^[a-z][a-z0-9-]{1,60}$", slug):
            raise HTTPException(status_code=400, detail="slug must be 2-61 chars, lowercase letters/digits/dashes, starting with a letter")
        if slug in ("truck-provider", "cybersecurity", "admin", "system", "api"):
            raise HTTPException(status_code=409, detail="slug reserved")
        existing = conn.execute("SELECT id FROM workspaces WHERE slug=?", (slug,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="slug already taken")
        ts = now_iso()
        cur = conn.execute(
            "INSERT INTO workspaces(slug,name,brand_label,status,visual_color,configured,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (slug, name, name, "disabled", "#6b7280", 0, ts, ts),
        )
        wsid = int(cur.lastrowid)
        if not (email or "").strip():
            conn.rollback()
            raise HTTPException(status_code=403, detail="authenticated identity required — empty actors cannot own workspaces")
        conn.execute(
            "INSERT INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
            (wsid, email.strip().lower(), "owner", ts),
        )
        conn.commit()
        log_audit(conn, email, "workspace.create", "workspace", wsid, workspace_id=wsid,
                  detail={"slug": slug, "name": name, "note": "born disabled+unconfigured by structural default"})
        return {"workspace_id": wsid, "slug": slug, "status": "disabled", "configured": False,
                "note": "born disabled — configure senders, brand and templates, then activate deliberately"}
    finally:
        conn.close()


@router.post("/api/workspaces/{workspace_id}/brand")
def update_workspace_brand_api(workspace_id: int, payload: dict[str, Any], request: Request):
    """P07: per-workspace brand identity — CAN-SPAM postal address, signature block, brand label.
    owner-only: the postal address is a legal compliance identity, not a cosmetic setting."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "owner")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        from app.workspaces import ensure_workspace_schema, now_iso as _ws_now
        ensure_workspace_schema(conn)
        postal = (payload.get("postal_address") or "").strip()[:300]
        sig = (payload.get("signature_block") or "").strip()[:600]
        label = (payload.get("brand_label") or "").strip()[:120]
        conn.execute(
            "UPDATE workspaces SET postal_address=?, signature_block=?, brand_label=?, updated_at=? WHERE id=?",
            (postal, sig, label, _ws_now(), workspace_id),
        )
        conn.commit()
        log_audit(conn, email, "workspace.brand_update", "workspace", workspace_id, workspace_id=workspace_id,
                  detail={"postal_set": bool(postal), "signature_set": bool(sig), "brand_label": label})
        return {"ok": True, "workspace_id": workspace_id, "postal_address": postal, "signature_block": sig, "brand_label": label}
    finally:
        conn.close()


@router.post("/api/workspaces/{workspace_id}/campaigns")
def create_campaign_api(workspace_id: int, payload: dict[str, Any], request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            cid = create_campaign(
                conn, workspace_id, (payload.get("name") or "").strip() or "Untitled campaign",
                payload.get("purpose") or "", email, objective=payload.get("objective") or "",
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        log_audit(conn, email, "campaign.create", "campaign", cid, workspace_id=workspace_id)
        return {"campaign_id": cid, "lifecycle": "draft", "sending_enabled": False, "auto_enroll_enabled": False}
    finally:
        conn.close()


@router.post("/api/campaigns/{campaign_id}/duplicate")
def duplicate_campaign_api(campaign_id: int, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            cid = duplicate_campaign_structure(conn, campaign_id, email)
            log_audit(conn, email, "campaign.duplicate", "campaign", cid, detail={"source_campaign_id": campaign_id})
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return {"campaign_id": cid, "lifecycle": "draft", "note": "no enrollments, recipients, queued work, secrets, events or approvals carried"}
    finally:
        conn.close()


@router.post("/api/campaigns/{campaign_id}/enroll")
def enroll_api(campaign_id: int, payload: dict[str, Any], request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            res = enroll_contact(
                conn, campaign_id, str(payload.get("dot_number") or "").strip(),
                payload.get("email") or "", email,
                sequence_id=payload.get("sequence_id"),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return res
    finally:
        conn.close()


@router.get("/api/campaigns/{campaign_id}/context")
def campaign_context_api(campaign_id: int, request: Request):
    """B1: server-validated context for any page that can change or send outreach — current
    business, campaign, stage, sender state and audience counts. stale tabs get authoritative
    state, never a browser-only filter."""
    email = actor_email(request)
    conn = connect()
    try:
        link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        if not link:
            raise HTTPException(status_code=404, detail="campaign not found")
        try:
            role = require_workspace_role(conn, int(link["workspace_id"]), email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        w = conn.execute("SELECT * FROM workspaces WHERE id=?", (link["workspace_id"],)).fetchone()
        stats = conn.execute(
            """SELECT count(*) total,
                      sum(case when status='active' then 1 else 0 end) active,
                      sum(case when status='closed' then 1 else 0 end) closed
               FROM enrollments WHERE campaign_id=?""",
            (campaign_id,),
        ).fetchone()
        senders = campaign_senders(conn, campaign_id)
        return {
            "campaign": {"id": campaign_id, "name": camp["name"] if camp else "", "lifecycle": link["lifecycle"],
                         "sending_enabled": bool(link["sending_enabled"]), "auto_enroll_enabled": bool(link["auto_enroll_enabled"]),
                         "purpose": link["purpose"], "approved_revision": link["approved_revision"]},
            "workspace": {"id": w["id"], "slug": w["slug"], "name": w["name"], "brand_label": w["brand_label"],
                          "status": w["status"], "configured": bool(w["configured"]), "visual_color": w["visual_color"]},
            "actor_role": role,
            "audience": {"total": int(stats["total"] or 0), "active": int(stats["active"] or 0), "closed": int(stats["closed"] or 0)},
            "sender_allowlist": senders,
        }
    finally:
        conn.close()


@router.post("/api/admin/workspace-migration")
def run_workspace_migration_api(payload: dict[str, Any], request: Request):
    """B5: dry-run by default. the forward migration maps legacy outreach to Truck Provider;
    never starts a campaign, never touches suppressions."""
    email = actor_email(request)
    conn = connect()
    try:
        ws_ids = bootstrap_base_workspaces(conn)
        require_workspace_role(conn, ws_ids["truck-provider"], email, "owner")
    except PermissionError as exc:
        conn.close()
        raise HTTPException(status_code=403, detail=str(exc))
    try:
        if payload.get("direction") == "rollback":
            return {"rollback": rollback_workspace_migration(conn)}
        return {"migration": migrate_legacy_to_workspaces(conn, dry_run=bool(payload.get("dry_run", True)))}
    finally:
        conn.close()


@router.get("/api/campaigns/{campaign_id}/frequency-check")
def frequency_check_api(campaign_id: int, email_addr: str, request: Request):
    """B4: overlap/frequency preview — authorized owners see the real reason; the guard
    defers the second touch, never cancels either enrollment."""
    email = actor_email(request)
    conn = connect()
    try:
        link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        if not link:
            raise HTTPException(status_code=404, detail="campaign not found")
        try:
            require_workspace_role(conn, int(link["workspace_id"]), email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        return shared_frequency_check(conn, email_addr, int(link["workspace_id"]))
    finally:
        conn.close()


@router.post("/api/campaigns/{campaign_id}/pause")
def pause_campaign_api(campaign_id: int, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            result = pause_campaign(conn, campaign_id, email)
            log_audit(conn, email, "campaign.pause", "campaign", campaign_id)
            return result
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    finally:
        conn.close()


@router.post("/api/campaigns/{campaign_id}/archive")
def archive_campaign_api(campaign_id: int, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            result = archive_campaign(conn, campaign_id, email)
            log_audit(conn, email, "campaign.archive", "campaign", campaign_id)
            return result
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    finally:
        conn.close()


@router.post("/api/campaigns/{campaign_id}/restore")
def restore_campaign_api(campaign_id: int, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            result = restore_campaign_to_draft(conn, campaign_id, email)
            log_audit(conn, email, "campaign.restore_draft", "campaign", campaign_id)
            return result
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    finally:
        conn.close()


@router.post("/api/workspaces/{workspace_id}/wizard")
def wizard_start_api(workspace_id: int, payload: dict, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            return wizard_start(conn, workspace_id, email,
                                (payload.get("name") or "Untitled campaign").strip()[:120],
                                payload.get("purpose") or "recruiting")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
    finally:
        conn.close()


@router.post("/api/campaigns/{campaign_id}/wizard/complete")
def wizard_complete_api(campaign_id: int, payload: dict, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            return wizard_complete(conn, campaign_id, email, int(payload.get("confirm_revision") or 0))
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@router.post("/api/campaigns/{campaign_id}/wizard/{step}")
def wizard_update_api(campaign_id: int, step: str, payload: dict, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            return wizard_update(conn, campaign_id, email, step, payload or {})
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@router.get("/api/campaigns/{campaign_id}/wizard")
def wizard_review_api(campaign_id: int, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            return wizard_review(conn, campaign_id, email)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    finally:
        conn.close()


@router.get("/api/campaigns/{campaign_id}/wizard/preview/{step_order}")
def wizard_preview_api(campaign_id: int, step_order: int, request: Request):
    """B1 depth: render the final email for a wizard-configured campaign through the SAME
    renderer and preflight as delivery — sample carrier data, compliance footer applied,
    unexpanded placeholders and blocking findings visible before anything can activate.
    Read-only: rendering a preview never creates sends, enrollments or evidence."""
    email = actor_email(request)
    conn = connect()
    try:
        link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        if not link:
            raise HTTPException(status_code=404, detail="campaign not found")
        wiz = conn.execute("SELECT state_json FROM campaign_wizard_state WHERE campaign_id=?", (campaign_id,)).fetchone()
        import json as _json
        state = {}
        try:
            state = _json.loads((wiz["state_json"] if wiz else "") or "{}")
        except Exception:
            state = {}
        tids = state.get("template_ids") or []
        subject_raw = body_raw = ""
        if tids:
            idx = min(max(0, int(step_order) - 1), len(tids) - 1)
            trow = conn.execute("SELECT subject, body FROM templates WHERE id=?", (int(tids[idx]),)).fetchone()
            if trow:
                subject_raw = trow["subject"] or ""
                body_raw = trow["body"] or ""
        if not subject_raw and not body_raw:
            raise HTTPException(status_code=404, detail="no template content yet — complete the templates step first")
        # synthetic sample carrier — never real recipient data
        sample = {"company": "Sample Carrier LLC", "state": "TX", "dot_number": "0000000",
                  "first_name": "Sam", "email": "sam@example.test", "power_units": "1"}
        from app.ses import render_text, spintax, apply_compliance_footer, message_preflight, ses_settings
        settings = ses_settings(conn)
        subject = render_text(subject_raw, sample, sample)
        body = render_text(body_raw, sample, sample)
        if (settings.get("spintax_enabled") or "0") == "1":
            subject = spintax(subject)
            body = spintax(body)
        unsub = "https://preview.invalid/unsubscribe/sample-token"
        # preview uses the CAMPAIGN's workspace postal identity — what a real send would carry
        _postal = ""
        try:
            _link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
            if _link:
                from app.workspaces import workspace_postal
                _postal = workspace_postal(conn, int(_link["workspace_id"]))
        except Exception:
            pass
        body_final = apply_compliance_footer(body.replace("{{unsubscribe_url}}", unsub), settings, unsub, _postal)
        findings = message_preflight(subject, body_final, settings, is_followup=int(step_order) > 1)
        blocking = [f for f in findings if f.get("severity") == "block"]
        warnings = [f for f in findings if f.get("severity") == "warning"]
        return {
            "step_order": step_order,
            "subject": subject,
            "body_html": body_final,
            "sample_data": sample,
            "blocking_findings": blocking,
            "warnings": warnings,
            "sendable_preview": not blocking,
            "note": "synthetic sample data only — preview never sends, enrolls or records evidence",
        }
    finally:
        conn.close()


def workspace_sender_capacity(conn, workspace_id: int) -> int:
    """Warmup-effective daily capacity of a workspace's enabled senders — the honest
    measure of what the operation can actually work today, not the nominal ceiling."""
    cap = 0
    try:
        conn.row_factory = sqlite3.Row
        from app.ses import effective_daily_cap
        for r in conn.execute("SELECT daily_limit, enabled, warmup_enabled, ramp_start, created_at FROM sender_accounts WHERE workspace_id=? AND enabled=1", (workspace_id,)).fetchall():
            cap += effective_daily_cap(dict(r))
    except Exception:
        # fixture/legacy schemas without warmup columns fall back to nominal limits
        try:
            for r in conn.execute("SELECT daily_limit FROM sender_accounts WHERE workspace_id=? AND enabled=1", (workspace_id,)).fetchall():
                cap += int((r["daily_limit"] if hasattr(r, "keys") else r[0]) or 0)
        except Exception:
            cap = 0
    return cap


def fill_audience(conn, campaign_id: int, workspace_id: int, min_trucks: int = 50, max_rows: int = 100000) -> dict:
    """Biggest-fleets-first pipeline fill — extracted so both the manual endpoint and the
    automatic top-up worker share exactly one implementation. enrollment only, never sends.
    requires the registry already attached as 'fmcsa' by the caller."""
    cap = workspace_sender_capacity(conn, workspace_id)
    tranche = max(200, cap * 30)
    tranche = min(tranche, max_rows)
    already = int(conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=?", (campaign_id,)).fetchone()[0] or 0)
    remaining = max(0, tranche - already)
    inserted = 0
    if remaining:
        ts = now_iso()
        supp_sql = ""
        try:
            conn.execute("SELECT 1 FROM suppressions LIMIT 1")
            supp_sql = " AND NOT EXISTS(SELECT 1 FROM suppressions s WHERE lower(s.email)=lower(l.email_address))"
        except Exception:
            pass
        try:
            camp_row = conn.execute("SELECT sequence_id, statuses_include FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        except sqlite3.OperationalError:
            # pre-migration databases without statuses_include: no status contract exists, so
            # no filter applies — same behavior as an empty statuses_include.
            camp_row = conn.execute("SELECT sequence_id FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        camp_seq = int(camp_row["sequence_id"]) if camp_row and camp_row["sequence_id"] else None
        # statuses_include is the campaign's authoritative audience contract (independent-audit
        # P0): the fill admitted carriers of EVERY authority status even when the campaign was
        # configured active-only — inactive/revoked/withdrawn/no-status leads enrolled and
        # received copy written for active carriers. preview and fill must agree exactly.
        status_sql, status_params = "", []
        try:
            try:
                _si_raw = camp_row["statuses_include"] if camp_row else ""
            except (IndexError, KeyError):
                _si_raw = ""
            inc = [s.strip().lower() for s in ((_si_raw or "")).split(",") if s.strip()]
            if inc:
                ph = ",".join("?" for _ in inc)
                status_sql = " AND lower(coalesce(l.authority_status,'')) IN (" + ph + ")"
                status_params = inc
        except Exception:
            status_sql, status_params = "", []
        # P17: the campaign's persisted tag spec narrows the fill — identical semantics to
        # audience_preview so what the operator previewed is what actually enrolls.
        tag_sql, tag_params = "", []
        try:
            link_row = conn.execute("SELECT audience_tags_include, audience_tags_exclude FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
            conn.execute("SELECT 1 FROM contact_tags LIMIT 1")
            if link_row and "audience_tags_include" in link_row.keys():
                tags_inc = [t.strip().lower() for t in (link_row["audience_tags_include"] or "").split(",") if t.strip()]
                tags_exc = [t.strip().lower() for t in (link_row["audience_tags_exclude"] or "").split(",") if t.strip()]
                if tags_inc:
                    ph = ",".join("?" for _ in tags_inc)
                    tag_sql += " AND EXISTS(SELECT 1 FROM contact_tags cti WHERE cti.workspace_id=? AND lower(cti.email)=lower(l.email_address) AND lower(cti.tag) IN (" + ph + "))"
                    tag_params.append(workspace_id)
                    tag_params.extend(tags_inc)
                if tags_exc:
                    phx = ",".join("?" for _ in tags_exc)
                    tag_sql += " AND NOT EXISTS(SELECT 1 FROM contact_tags ctx WHERE ctx.workspace_id=? AND lower(ctx.email)=lower(l.email_address) AND lower(ctx.tag) IN (" + phx + "))"
                    tag_params.append(workspace_id)
                    tag_params.extend(tags_exc)
        except Exception:
            tag_sql, tag_params = "", []
        rows_out = conn.execute(
            """
            SELECT l.dot_number, l.email_address, l.power_units FROM fmcsa.leads l
            WHERE l.power_units >= ? AND l.email_address IS NOT NULL AND l.email_address != ''
              AND NOT EXISTS(SELECT 1 FROM enrollments e WHERE e.campaign_id=? AND e.dot_number=l.dot_number)
            """ + supp_sql + status_sql + tag_sql + """
            ORDER BY l.power_units DESC, l.dot_number ASC
            LIMIT ?
            """,
            [int(min_trucks), campaign_id] + status_params + tag_params + [remaining],
        ).fetchall()
        for r in rows_out:
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO enrollments(workspace_id,campaign_id,dot_number,contact_email,status,sequence_id,enrolled_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (workspace_id, campaign_id, r["dot_number"], (r["email_address"] or "").lower(), "active", camp_seq, ts, ts),
                )
                inserted += 1
            except Exception:
                pass
        conn.commit()
    total = int(conn.execute("SELECT count(*) FROM enrollments WHERE campaign_id=?", (campaign_id,)).fetchone()[0] or 0)
    return {"inserted": inserted, "total_enrolled": total, "tranche": tranche, "capacity_per_day": cap}


def auto_fill_due_campaigns(conn_factory=None) -> dict:
    """Stan's spec: the pipeline auto-fills based on sending capability — no manual button
    needed. runs on the worker cadence; for every campaign whose workspace link wants
    automatic enrollment AND is live, top up to the capacity-proportional tranche using
    the campaign's audience floor. no-op when the tranche is full or nothing qualifies."""
    if conn_factory is None:
        conn_factory = connect
    results = []
    conn = conn_factory()
    try:
        conn.row_factory = sqlite3.Row
        # audience_autofill is deliberately NOT auto_enroll_enabled: the legacy recruiting
        # engine already reads the latter, and production campaign 1 runs live with it —
        # filling that pipeline with 50+ truck mega-fleets would corrupt it. this machinery
        # only acts on campaigns explicitly opted into biggest-first audience autofill.
        try:
            links = conn.execute(
                "SELECT campaign_id, workspace_id, audience_min_trucks FROM campaign_workspace_link WHERE audience_autofill=1 AND lifecycle='active'"
            ).fetchall()
        except Exception:
            return {"filled": [], "note": "link schema not ready"}
        if not links:
            return {"filled": []}
        from pathlib import Path as _P
        fmcsa_path = _P(str(FMCSA_DB_PATH))
        if not fmcsa_path.is_absolute():
            fmcsa_path = _P(__file__).resolve().parent.parent / str(FMCSA_DB_PATH)
        if not fmcsa_path.exists():
            return {"filled": [], "note": "registry not built"}
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(fmcsa_path),))
        for link in links:
            try:
                min_trucks = int(link["audience_min_trucks"] or 50) if "audience_min_trucks" in link.keys() else 50
                r = fill_audience(conn, int(link["campaign_id"]), int(link["workspace_id"]), min_trucks=min_trucks)
                if r["inserted"]:
                    results.append({"campaign_id": int(link["campaign_id"]), **r})
            except Exception:
                continue
    finally:
        conn.close()
    return {"filled": results}


@router.post("/api/campaigns/{campaign_id}/audience-fill")
def audience_fill_api(campaign_id: int, request: Request, min_trucks: int = 50, max_rows: int = 100000):
    """Fill the campaign pipeline from the registry, biggest fleets first — enrollment
    records only, never sends. Capacity at send time is governed by the workspace's own
    configured senders; this tranche sizes the visible pipeline to what the operation
    can actually work. Idempotent: the enrollment unique key prevents duplicates."""
    email = actor_email(request)
    conn = connect()
    try:
        link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        if not link:
            raise HTTPException(status_code=404, detail="campaign not found")
        try:
            require_workspace_role(conn, int(link["workspace_id"]), email, "campaign_manager")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        from pathlib import Path as _P
        fmcsa_path = _P(str(FMCSA_DB_PATH))
        if not fmcsa_path.is_absolute():
            fmcsa_path = _P(__file__).resolve().parent.parent / str(FMCSA_DB_PATH)
        if not fmcsa_path.exists():
            raise HTTPException(status_code=503, detail="registry not built")
        conn.execute("ATTACH DATABASE ? AS fmcsa", (str(fmcsa_path),))
        wid = int(link["workspace_id"])
        # one shared implementation with the automatic worker fill — never diverge.
        r = fill_audience(conn, campaign_id, wid, min_trucks=min_trucks, max_rows=max_rows)
        return {"ok": True, "inserted": r["inserted"], "total_enrolled": r["total_enrolled"], "tranche": r["tranche"],
                "capacity_per_day": r["capacity_per_day"], "min_trucks": int(min_trucks),
                "note": "enrollment only — nothing sends until senders are configured, the campaign is approved and sending is enabled"}
    finally:
        conn.close()


@router.post("/api/campaigns/{campaign_id}/audience-autofill")
def audience_autofill_config_api(campaign_id: int, request: Request, payload: dict):
    """Opt a campaign into/out of automatic biggest-first pipeline filling. deliberately
    separate from auto_enroll_enabled (the legacy recruiting engine reads that one).
    enrollment only — never sends."""
    email = actor_email(request)
    conn = connect()
    try:
        link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        if not link:
            raise HTTPException(status_code=404, detail="campaign not found")
        wid = int(link["workspace_id"])
        try:
            require_workspace_role(conn, wid, email, "owner")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        enabled = 1 if payload.get("enabled") else 0
        min_trucks = max(1, min(50000, int(payload.get("min_trucks") or 50)))
        # P17: tag-driven audience spec — stored on the link, applied identically by preview and fill
        tags_inc = _clean_tags(payload.get("tags_include"))
        tags_exc = _clean_tags(payload.get("tags_exclude"))
        conn.execute(
            "UPDATE campaign_workspace_link SET audience_autofill=?, audience_min_trucks=?, audience_tags_include=?, audience_tags_exclude=?, updated_at=? WHERE campaign_id=?",
            (enabled, min_trucks, tags_inc, tags_exc, now_iso(), campaign_id),
        )
        conn.commit()
        log_audit(conn, email, "campaign.autofill_on" if enabled else "campaign.autofill_off", "campaign", campaign_id, workspace_id=wid, detail=f"min_trucks={min_trucks}")
        return {"ok": True, "campaign_id": campaign_id, "audience_autofill": bool(enabled), "min_trucks": min_trucks, "tags_include": tags_inc, "tags_exclude": tags_exc}
    finally:
        conn.close()


@router.get("/api/campaigns/{campaign_id}/enrollments")
def campaign_enrollments_api(campaign_id: int, request: Request, limit: int = 200, status: str = ""):
    """Who is actually in this campaign — the pipeline made visible. membership-enforced.
    joins the registry for company identity when available; biggest-first ordering matches
    the fill policy so the operator sees the same priority the engine uses."""
    email = actor_email(request)
    conn = connect()
    try:
        from app.workspaces import require_workspace_role
        link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        if not link:
            raise HTTPException(status_code=404, detail="campaign not found")
        wid = int(link["workspace_id"])
        try:
            require_workspace_role(conn, wid, email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        limit = max(1, min(1000, int(limit)))
        where = "WHERE e.campaign_id=?"
        params: list = [campaign_id]
        if status:
            where += " AND e.status=?"
            params.append(status)
        rows = conn.execute(
            f"""SELECT e.id, e.dot_number, e.contact_email, e.status, e.step, e.cycle,
                       e.next_follow_up, e.enrolled_at, e.sequence_id
                FROM enrollments e {where}
                ORDER BY e.enrolled_at ASC LIMIT ?""",
            (*params, limit),
        ).fetchall()
        out_rows = [dict(r) for r in rows]
        # best-effort registry identity enrichment — never required, never blocks
        try:
            fmcsa_path = Path(str(FMCSA_DB_PATH))
            if fmcsa_path.exists():
                conn.execute("ATTACH DATABASE ? AS fmcsa", (str(fmcsa_path),))
                dots = [r["dot_number"] for r in out_rows]
                if dots:
                    ph = ",".join("?" for _ in dots)
                    idrows = conn.execute(
                        f"SELECT dot_number, legal_name, power_units, email_address FROM leads WHERE dot_number IN ({ph})",
                        dots,
                    ).fetchall()
                    by_dot = {r["dot_number"]: r for r in idrows}
                    for r in out_rows:
                        ident = by_dot.get(r["dot_number"])
                        if ident:
                            r["legal_name"] = ident["legal_name"]
                            r["power_units"] = ident["power_units"]
        except Exception:
            pass
        counts = conn.execute(
            "SELECT status, count(*) c FROM enrollments WHERE campaign_id=? GROUP BY status",
            (campaign_id,),
        ).fetchall()
        return {
            "campaign_id": campaign_id,
            "counts": {r["status"]: int(r["c"]) for r in counts},
            "enrollments": out_rows,
        }
    finally:
        conn.close()


@router.post("/api/enrollments/{enrollment_id}/status")
def enrollment_status_api(enrollment_id: int, request: Request, payload: dict):
    """Operator control over individual enrollments: pause (dormant, resumable), resume,
    or close (terminal). closing or pausing also cancels that enrollment's pending queue
    rows — a paused enrollment must not keep sending what is already staged."""
    email = actor_email(request)
    conn = connect()
    try:
        from app.workspaces import require_workspace_role
        enr = conn.execute("SELECT * FROM enrollments WHERE id=?", (enrollment_id,)).fetchone()
        if not enr:
            raise HTTPException(status_code=404, detail="enrollment not found")
        wid = int(enr["workspace_id"])
        try:
            require_workspace_role(conn, wid, email, "campaign_manager")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        target = (payload.get("status") or "").strip()
        if target not in ("paused", "active", "closed"):
            raise HTTPException(status_code=400, detail="status must be paused, active or closed")
        ts = now_iso()
        cancelled = 0
        if target == "closed":
            conn.execute(
                "UPDATE enrollments SET status='closed', close_reason='operator_removed', closed_at=?, updated_at=? WHERE id=? AND status != 'closed'",
                (ts, ts, enrollment_id),
            )
        elif target == "paused":
            conn.execute(
                "UPDATE enrollments SET status='paused', updated_at=? WHERE id=? AND status='active'",
                (ts, enrollment_id),
            )
        else:
            conn.execute(
                "UPDATE enrollments SET status='active', updated_at=? WHERE id=? AND status='paused'",
                (ts, enrollment_id),
            )
        if target in ("closed", "paused"):
            # enrollment-scoped cancellation: rows stamped with this enrollment's id are cancelled
            # exactly; legacy unstamped rows (NULL enrollment_id, predating the column) fall back to
            # the dot+campaign predicate. A different contact or re-enrollment cycle in the same
            # campaign must never lose its rows to this enrollment's pause/close.
            cur = conn.execute(
                """UPDATE send_queue SET status='cancelled', error='enrollment ' || ? || ' by operator', updated_at=?
                   WHERE status IN ('pending','processing') AND (
                       enrollment_id=?
                       OR (enrollment_id IS NULL AND dot_number=? AND campaign_id=?)
                   )""",
                (target, ts, enrollment_id, enr["dot_number"], int(enr["campaign_id"])),
            )
            cancelled = cur.rowcount if cur.rowcount is not None else 0
        rewound = 0
        if target == "active":
            # resume restores the cancelled-but-never-sent step: advancement happened at enqueue
            # time, so a cancelled staged row would otherwise be silently skipped. rewind the step
            # counter past each unconsumed cancelled step (at most one per pause cycle in practice)
            # and mark those rows consumed so a later pause/resume cannot rewind them twice.
            rows = conn.execute(
                """SELECT DISTINCT step_order FROM send_queue
                   WHERE enrollment_id=? AND status='cancelled' AND error LIKE 'enrollment paused%'
                     AND error NOT LIKE '%+rewound' ORDER BY step_order""",
                (enrollment_id,),
            ).fetchall()
            for row in rows:
                so = int(row["step_order"])
                prev = conn.execute(
                    "SELECT MAX(step_order) AS p FROM sequence_steps WHERE sequence_id=? AND step_order<?",
                    (enr["sequence_id"] or 0, so),
                ).fetchone()
                back_to = int(prev["p"]) if prev and prev["p"] is not None else 0
                conn.execute(
                    "UPDATE enrollments SET step=?, updated_at=? WHERE id=? AND step>=?",
                    (back_to, ts, enrollment_id, so),
                )
                conn.execute(
                    "UPDATE send_queue SET error=error||'+rewound', updated_at=? WHERE enrollment_id=? AND status='cancelled' AND step_order=? AND error LIKE 'enrollment paused%' AND error NOT LIKE '%+rewound'",
                    (ts, enrollment_id, so),
                )
                rewound += 1
        conn.commit()
        log_audit(conn, email, f"enrollment.{target}", "enrollment", enrollment_id, workspace_id=wid,
                  detail={"dot": enr["dot_number"], "queue_cancelled": cancelled, "steps_rewound": rewound})
        return {"ok": True, "enrollment_id": enrollment_id, "status": target, "queue_cancelled": cancelled, "steps_rewound": rewound}
    finally:
        conn.close()


@router.get("/api/outbox")
def outbox_api(request: Request, workspace: int = 0, limit: int = 100):
    """What is about to go out — the queue made visible. workspace-scoped with membership
    enforcement: rows carrying a campaign_id belong to that campaign's workspace; legacy
    null-campaign rows (the recruiting funnel) are visible only in the truck-provider
    legacy context — they predate multi-workspace and ARE that business."""
    email = actor_email(request)
    conn = connect()
    try:
        from app.workspaces import require_workspace_role
        wid = int(workspace or 0)
        if wid <= 0:
            # default: the first workspace the actor belongs to
            row = conn.execute("SELECT workspace_id FROM workspace_memberships WHERE user_email=? ORDER BY workspace_id LIMIT 1", ((email or "").lower(),)).fetchone()
            wid = int(row["workspace_id"]) if row else 0
        if wid <= 0:
            raise HTTPException(status_code=403, detail="no workspace membership")
        try:
            require_workspace_role(conn, wid, email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        limit = max(1, min(500, int(limit)))
        # rows in scope: campaigns linked to this workspace, OR legacy rows when wid is the legacy home
        legacy_home = conn.execute("SELECT id FROM workspaces WHERE slug='truck-provider'").fetchone()
        legacy_wid = int(legacy_home["id"]) if legacy_home else 1
        rows = conn.execute(
            """SELECT sq.id, sq.dot_number, sq.recipient, sq.subject, sq.status, sq.scheduled_at, sq.attempts,
                      sq.step_order, sq.campaign_id, sq.error,
                      c.name AS campaign_name, l.lifecycle
               FROM send_queue sq
               LEFT JOIN campaign_workspace_link l ON l.campaign_id = sq.campaign_id
               LEFT JOIN campaigns c ON c.id = sq.campaign_id
               WHERE sq.status IN ('pending','processing')
                 AND (l.workspace_id = ? OR (sq.campaign_id IS NULL AND ? = ?))
               ORDER BY sq.scheduled_at ASC LIMIT ?""",
            (wid, wid, legacy_wid, limit),
        ).fetchall()
        counts = conn.execute(
            """SELECT sq.status, count(*) c FROM send_queue sq
               LEFT JOIN campaign_workspace_link l ON l.campaign_id = sq.campaign_id
               WHERE l.workspace_id = ? OR (sq.campaign_id IS NULL AND ? = ?)
               GROUP BY sq.status""",
            (wid, wid, legacy_wid),
        ).fetchall()
        sent_today = 0
        try:
            from app.ses import business_day_bounds_utc
            bs, be = business_day_bounds_utc()
            r = conn.execute(
                """SELECT count(*) c FROM send_queue sq
                   LEFT JOIN campaign_workspace_link l ON l.campaign_id = sq.campaign_id
                   WHERE sq.status='sent' AND sq.updated_at>=? AND sq.updated_at<?
                     AND (l.workspace_id = ? OR (sq.campaign_id IS NULL AND ? = ?))""",
                (bs, be, wid, wid, legacy_wid),
            ).fetchone()
            sent_today = int(r["c"] or 0)
        except Exception:
            sent_today = 0
        uncertain = conn.execute(
            """SELECT sq.id, sq.dot_number, sq.recipient, sq.subject, sq.status, sq.scheduled_at, sq.attempts,
                      sq.step_order, sq.campaign_id, sq.error, sq.updated_at,
                      c.name AS campaign_name
               FROM send_queue sq
               LEFT JOIN campaign_workspace_link l ON l.campaign_id = sq.campaign_id
               LEFT JOIN campaigns c ON c.id = sq.campaign_id
               WHERE sq.status = 'uncertain'
                 AND (l.workspace_id = ? OR (sq.campaign_id IS NULL AND ? = ?))
               ORDER BY sq.updated_at ASC LIMIT 50""",
            (wid, wid, legacy_wid),
        ).fetchall()
        return {
            "workspace_id": wid,
            "sent_today": sent_today,
            "counts": {r["status"]: int(r["c"]) for r in counts},
            "upcoming": [dict(r) for r in rows],
            "uncertain": [dict(r) for r in uncertain],
        }
    finally:
        conn.close()


@router.post("/api/campaigns/{campaign_id}/sending-enabled")
def sending_enabled_api(campaign_id: int, request: Request, payload: dict):
    """The final human-intent switch that starts (or stops) actual mail flow. enable is
    owner-only and re-validates the activation gate fresh; disable is the safe direction."""
    email = actor_email(request)
    conn = connect()
    try:
        from app.workspaces import set_sending_enabled
        link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        if not link:
            raise HTTPException(status_code=404, detail="campaign not found")
        wid = int(link["workspace_id"])
        try:
            res = set_sending_enabled(conn, campaign_id, email, bool(payload.get("enabled")),
                                      confirm_revision=payload.get("confirm_revision"))
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        if res.get("refused"):
            raise HTTPException(status_code=409, detail={"reason": res.get("reason"), "gate": res.get("gate"), "detail": res.get("detail")})
        enabled = bool(res["sending_enabled"])
        log_audit(conn, email, "campaign.sending_on" if enabled else "campaign.sending_off", "campaign", campaign_id, workspace_id=wid, detail="deliberate operator intent")
        return {"ok": True, "campaign_id": campaign_id, "sending_enabled": enabled}
    finally:
        conn.close()


def _clean_tags(v):
    """lowercase, trim, dedupe, cap at 64 chars and 20 tags — identical normalization on every path."""
    items = v if isinstance(v, list) else str(v or "").split(",")
    out = []
    for t in items:
        t = str(t).strip().lower()
        if t and len(t) <= 64 and t not in out:
            out.append(t)
    return ",".join(out[:20])


@router.get("/api/campaigns/{campaign_id}/audience-preview")
def audience_preview_api(campaign_id: int, request: Request, statuses: str = "", state: str = "",
                         min_power_units: int | None = None, max_power_units: int | None = None,
                         tags_include: str = "", tags_exclude: str = ""):
    """read-only audience delta: new records vs already-enrolled vs previously-closed for the
    proposed filters. never enrolls, never writes — inspect overlap BEFORE deciding.
    tags: explicit params win; absent params fall back to the link's stored autofill spec so
    the preview honestly reflects what a fill would do right now (browser-verified gap: the
    HTTP layer was structurally tag-blind while fill applied tags — the two diverged)."""
    email = actor_email(request)
    conn = connect()
    try:
        from app.workspaces import audience_preview, require_workspace_role
        link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        if not link:
            raise HTTPException(status_code=404, detail="campaign not found")
        try:
            require_workspace_role(conn, int(link["workspace_id"]), email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        # registry attachment: the preview query reads fmcsa.leads — same attach discipline
        # as the fill path (structural defect found by regression test: preview 500'd on
        # 'no such table: fmcsa.leads' whenever the caller hadn't attached).
        try:
            from pathlib import Path as _P
            fmcsa_path = _P(str(FMCSA_DB_PATH))
            if not fmcsa_path.is_absolute():
                fmcsa_path = _P(__file__).resolve().parent.parent / str(FMCSA_DB_PATH)
            if fmcsa_path.exists():
                conn.execute("ATTACH DATABASE ? AS fmcsa", (str(fmcsa_path),))
        except Exception:
            pass
        # stored spec fallback: what would fill do right now, unless the caller probes
        # alternative tags explicitly. _clean_tags applies identical normalization on both paths.
        stored_inc = stored_exc = ""
        try:
            spec = conn.execute(
                "SELECT audience_tags_include, audience_tags_exclude FROM campaign_workspace_link WHERE campaign_id=?",
                (campaign_id,),
            ).fetchone()
            if spec:
                stored_inc = spec["audience_tags_include"] or ""
                stored_exc = spec["audience_tags_exclude"] or ""
        except Exception:
            pass
        filters = {
            "statuses": [s.strip().lower() for s in statuses.split(",") if s.strip()] or None,
            "state": state or None,
            "min_power_units": min_power_units,
            "max_power_units": max_power_units,
            "tags_include": _clean_tags(tags_include) if tags_include else _clean_tags(stored_inc),
            "tags_exclude": _clean_tags(tags_exclude) if tags_exclude else _clean_tags(stored_exc),
        }
        return audience_preview(conn, campaign_id, filters)
    finally:
        conn.close()


@router.get("/api/workspaces/{workspace_id}/audit-log")
def audit_log_api(workspace_id: int, request: Request, limit: int = 200):
    """P15: append-only audit trail — owner-visible record of who changed what."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "owner")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        return {"entries": read_audit(conn, workspace_id=workspace_id, limit=min(limit, 500))}
    finally:
        conn.close()


@router.post("/api/workspaces/{workspace_id}/tags")
def add_tag_api(workspace_id: int, payload: dict, request: Request):
    """P17: attach a segmentation tag to a contact within this workspace."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "campaign_manager")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        try:
            tag = add_tag(conn, workspace_id, payload.get("email") or "", payload.get("tag") or "")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        log_audit(conn, email, "contact.tag_add", "contact", payload.get("email") or "", workspace_id=workspace_id, detail={"tag": tag})
        return {"ok": True, "tag": tag}
    finally:
        conn.close()


@router.delete("/api/workspaces/{workspace_id}/tags")
def remove_tag_api(workspace_id: int, email_addr: str, tag: str, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "campaign_manager")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        remove_tag(conn, workspace_id, email_addr, tag)
        return {"ok": True}
    finally:
        conn.close()


@router.get("/api/workspaces/{workspace_id}/tags")
def list_tags_api(workspace_id: int, request: Request, email_addr: str = "", tag: str = ""):
    """Segmentation reads: tag cloud counts, tags for one contact, or contacts for one tag."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if email_addr:
            return {"email": email_addr.lower(), "tags": tags_for_email(conn, workspace_id, email_addr)}
        if tag:
            return {"tag": tag, "emails": emails_with_tag(conn, workspace_id, tag)}
        return {"tags": tag_counts(conn, workspace_id)}
    finally:
        conn.close()


@router.post("/api/workspaces/{workspace_id}/assignments")
def assign_thread_api(workspace_id: int, payload: dict, request: Request):
    """P22: assign a conversation thread (contact email) to a team member."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "recruiter")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        try:
            assign_thread(conn, workspace_id, payload.get("thread_key") or "", payload.get("assignee") or "", email)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        log_audit(conn, email, "thread.assign", "thread", payload.get("thread_key") or "", workspace_id=workspace_id,
                  detail={"assignee": (payload.get("assignee") or "").lower()})
        return {"ok": True}
    finally:
        conn.close()


@router.delete("/api/workspaces/{workspace_id}/assignments")
def unassign_thread_api(workspace_id: int, thread_key: str, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "recruiter")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        unassign_thread(conn, workspace_id, thread_key)
        return {"ok": True}
    finally:
        conn.close()


@router.post("/api/workspaces/{workspace_id}/assignments/status")
def thread_status_api(workspace_id: int, payload: dict, request: Request):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "recruiter")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        try:
            set_thread_status(conn, workspace_id, payload.get("thread_key") or "", payload.get("status") or "")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True}
    finally:
        conn.close()


@router.get("/api/workspaces/{workspace_id}/assignments")
def list_assignments_api(workspace_id: int, request: Request, mine: bool = False):
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if mine:
            return {"assignments": my_assignments(conn, workspace_id, email)}
        return {"assignments": assignments_map(conn, workspace_id)}
    finally:
        conn.close()


@router.get("/api/workspaces/{workspace_id}/readiness")
def workspace_readiness_api(workspace_id: int, request: Request):
    """What does this workspace still need before it can send? Structured checklist —
    honest about every gap, so 'unconfigured' is actionable rather than a dead label."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        conn.row_factory = sqlite3.Row
        ws_row = conn.execute("SELECT * FROM workspaces WHERE id=?", (workspace_id,)).fetchone()
        if not ws_row:
            raise HTTPException(status_code=404, detail="workspace not found")
        checks = []

        senders = conn.execute(
            "SELECT count(*) c, sum(CASE WHEN COALESCE(enabled,1)=1 THEN 1 ELSE 0 END) en FROM sender_accounts WHERE workspace_id=?",
            (workspace_id,),
        ).fetchone()
        nsenders = int(senders["c"] or 0)
        sender_label = f"{nsenders} sender account{'s' if nsenders != 1 else ''} assigned"
        # warmup truth: an enabled-but-ramping sender is real capacity, just small —
        # say so honestly instead of implying full volume is available day one.
        try:
            conn.row_factory = sqlite3.Row
            warm_rows = conn.execute(
                "SELECT daily_limit, warmup_enabled, ramp_start, created_at FROM sender_accounts WHERE workspace_id=? AND enabled=1",
                (workspace_id,),
            ).fetchall()
            if warm_rows:
                from app.ses import effective_daily_cap
                eff = sum(effective_daily_cap(dict(r)) for r in warm_rows)
                nominal = sum(int(r["daily_limit"] or 0) for r in warm_rows)
                if 0 < eff < nominal:
                    sender_label += f" — warming up: {eff}/day effective today, ramps toward {nominal}/day"
        except Exception:
            pass
        checks.append({
            "key": "senders", "ok": nsenders > 0,
            "label": sender_label,
            "action": "assign sending mailboxes/domains to this workspace" if not nsenders else "",
        })

        postal = (ws_row["postal_address"] or "").strip() if "postal_address" in ws_row.keys() else ""
        try:
            from app.ses import ses_settings, connect as sconn
            c2 = sconn()
            try:
                global_postal = (ses_settings(c2).get("postal_address") or "").strip()
            finally:
                c2.close()
        except Exception:
            global_postal = ""
        postal_ok = bool(postal) or bool(global_postal and "[add" not in global_postal.lower())
        checks.append({
            "key": "postal", "ok": postal_ok,
            "label": "CAN-SPAM postal identity " + ("workspace-specific" if postal else ("global fallback" if postal_ok else "missing")),
            "action": "" if postal_ok else "set the brand postal address (brand button)",
        })

        templates = conn.execute(
            "SELECT count(*) c FROM templates WHERE workspace_id=?", (workspace_id,)
        ).fetchone()
        ntemplates = int(templates["c"] or 0) if templates else 0
        checks.append({
            "key": "templates", "ok": ntemplates > 0,
            "label": f"{ntemplates} template{'s' if ntemplates != 1 else ''}",
            "action": "create templates in this workspace's context" if not ntemplates else "",
        })

        camps = conn.execute(
            """SELECT l.lifecycle, count(*) c FROM campaigns c JOIN campaign_workspace_link l ON l.campaign_id=c.id
               WHERE l.workspace_id=? GROUP BY l.lifecycle""",
            (workspace_id,),
        ).fetchall()
        by_lifecycle = {r["lifecycle"]: int(r["c"]) for r in camps}
        checks.append({
            "key": "campaigns", "ok": bool(by_lifecycle),
            "label": ", ".join(f"{v} {k}" for k, v in sorted(by_lifecycle.items())) or "no campaigns yet",
            "action": "" if by_lifecycle else "create a campaign with the New campaign wizard",
        })

        ready = all(c["ok"] for c in checks) and ws_row["status"] == "active"
        return {
            "workspace_id": workspace_id, "status": ws_row["status"],
            "configured": bool(ws_row["configured"]), "ready": ready,
            "checks": checks,
        }
    finally:
        conn.close()


@router.post("/api/workspaces/{workspace_id}/activate")
def workspace_activate_api(workspace_id: int, request: Request):
    """The missing terminal step of workspace onboarding: flips the workspace from
    disabled/unconfigured to active/configured when its identity and sending infrastructure
    genuinely exist. deliberately owner-only, deliberate, and audit-logged — activation is
    a decision, never a side effect of filling in forms. the bar: at least one assigned
    sender (they are born-disabled by design — enablement is the separate warmup step) and
    a postal identity somewhere (workspace or global). templates/campaigns are NOT part of
    the bar: they are campaign-level concerns with their own gates."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "owner")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        ws_row = conn.execute("SELECT * FROM workspaces WHERE id=?", (workspace_id,)).fetchone()
        if not ws_row:
            raise HTTPException(status_code=404, detail="workspace not found")
        gaps = []
        # only genuinely usable mailboxes count: a sender row with an empty/whitespace/
        # malformed address is not sending infrastructure (OC-1 QWEN-049 proof)
        nsenders = int((conn.execute(
            "SELECT count(*) c FROM sender_accounts WHERE workspace_id=? AND sender_email IS NOT NULL AND trim(sender_email) != '' AND trim(sender_email) LIKE '%@%'", (workspace_id,)
        ).fetchone()["c"]) or 0)
        if nsenders == 0:
            gaps.append({"key": "senders", "detail": "assign at least one sending mailbox first (senders button)"})
        postal = (ws_row["postal_address"] or "").strip() if "postal_address" in ws_row.keys() else ""
        global_postal = ""
        try:
            prow = conn.execute("SELECT value FROM settings WHERE key='postal_address'").fetchone()
            global_postal = (prow["value"] or "").strip() if prow else ""
        except Exception:
            global_postal = ""
        if not postal and (not global_postal or "[add" in global_postal.lower()):
            gaps.append({"key": "postal", "detail": "CAN-SPAM requires a postal identity — set the workspace brand postal address (brand button) or a global fallback"})
        if gaps:
            return {"ok": False, "activated": False, "gaps": gaps}
        ts = now_iso()
        conn.execute(
            "UPDATE workspaces SET status='active', configured=1, updated_at=? WHERE id=?",
            (ts, workspace_id),
        )
        conn.commit()
        log_audit(conn, email, "workspace.activate", "workspace", workspace_id, workspace_id=workspace_id,
                  detail="deliberate owner activation — identity and sending infrastructure verified present")
        return {"ok": True, "activated": True, "workspace_id": workspace_id, "status": "active"}
    finally:
        conn.close()


def _valid_email(e: str) -> bool:
    import re
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", (e or "").strip()))


@router.post("/api/workspaces/{workspace_id}/senders")
def add_sender_api(workspace_id: int, payload: dict, request: Request):
    """Onboard a sending mailbox into this workspace. owner-only — sender identity is
    a compliance-critical resource. the app password is write-only: never returned by any endpoint."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "owner")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        sender = (payload.get("sender_email") or "").strip().lower()
        if not _valid_email(sender):
            raise HTTPException(status_code=400, detail="valid sender_email required")
        app_password = (payload.get("app_password") or "").strip()
        if not app_password:
            raise HTTPException(status_code=400, detail="app_password required — the mailbox's Google app password")
        daily = payload.get("daily_limit")
        try:
            daily = max(0, min(500, int(daily if daily is not None else 40)))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="daily_limit must be a number 0-500")
        existing = conn.execute("SELECT id, workspace_id FROM sender_accounts WHERE sender_email=?", (sender,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="sender already exists — reassignment is a separate deliberate action")
        from app.outreach import now_iso as _now_iso
        conn.execute(
            """INSERT INTO sender_accounts(label, sender_email, sender_name, smtp_username, app_password, reply_to, daily_limit, enabled, workspace_id, warmup_enabled, ramp_start, created_at)
               VALUES(?,?,?,?,?,?,?,0,?,1,'',?)""",
            (
                (payload.get("label") or "").strip()[:120],
                sender,
                (payload.get("sender_name") or "").strip()[:120],
                (payload.get("smtp_username") or sender).strip(),
                app_password,
                (payload.get("reply_to") or sender).strip(),
                daily,
                workspace_id,
                _now_iso(),
            ),
        )
        conn.commit()
        new_id = conn.execute("SELECT id FROM sender_accounts WHERE sender_email=?", (sender,)).fetchone()["id"]
        log_audit(conn, email, "sender.add", "sender", new_id, workspace_id=workspace_id,
                  detail={"sender_email": sender, "daily_limit": daily, "note": "created disabled — enable after DNS/warmup verification"})
        return {"ok": True, "sender_id": new_id, "enabled": False,
                "note": "created DISABLED — verify DNS and enable deliberately; new domains need warmup"}
    finally:
        conn.close()


@router.post("/api/workspaces/{workspace_id}/senders/{sender_id}/toggle")
def toggle_sender_api(workspace_id: int, sender_id: int, request: Request, payload: dict | None = None):
    """Enable/disable a workspace sender. enabling is a deliberate compliance action —
    disabled senders contribute zero capacity everywhere (P02 semantics).

    P16 anti-abuse gate: enabling requires the sender domain to actually publish SPF.
    No legitimate Google Workspace sender lacks it, and enabling without it guarantees
    spam-folder placement or worse. DKIM/DMARC gaps are surfaced as warnings (they hurt
    reputation but don't make delivery impossible). force=true in the payload overrides
    for deliberate edge cases — audit-logged, never silent."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "owner")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT id, enabled, workspace_id, sender_email FROM sender_accounts WHERE id=?", (sender_id,)).fetchone()
        if not row or int(row["workspace_id"] or 0) != workspace_id:
            raise HTTPException(status_code=404, detail="sender not found in this workspace")
        new_state = 0 if int(row["enabled"] or 0) else 1
        dns_warnings = []
        if new_state:
            force = bool((payload or {}).get("force"))
            try:
                from app.dnsverify import check_domain
                domain = (row["sender_email"] or "").split("@")[-1]
                dns = check_domain(domain)
            except Exception as exc:
                dns = {"error": str(exc)[:120], "spf": {"present": False}, "dkim": {"present": False}, "dmarc": {"present": False}}
            spf_ok = bool((dns.get("spf") or {}).get("present"))
            # content over presence: 'v=spf1 -all' authorizes NOBODY — mail fails SPF
            # everywhere. presence alone is not evidence of sendability.
            spf_record = ((dns.get("spf") or {}).get("record") or "").lower()
            if spf_ok and "-all" in spf_record and "include:" not in spf_record and "ip4:" not in spf_record and "ip6:" not in spf_record and " a " not in spf_record and " mx" not in spf_record:
                spf_ok = False
                spf_deny_all = True
            else:
                spf_deny_all = False
            if spf_deny_all and not force:
                raise HTTPException(
                    status_code=422,
                    detail=f"cannot enable: SPF for {domain} is 'v=spf1 -all' — the domain explicitly authorizes NO senders, so mail fails everywhere. publish 'v=spf1 include:_spf.google.com ~all' instead, then enable. (force=true overrides, audit-logged)")
            if spf_deny_all and force:
                log_audit(conn, email, "sender.enable_forced_spf_deny_all", "sender", sender_id, workspace_id=workspace_id, detail=domain)
            if not spf_ok and not spf_deny_all and not force:
                raise HTTPException(
                    status_code=422,
                    detail=f"cannot enable: no SPF record found for {domain} — publish 'v=spf1 include:_spf.google.com ~all' first, verify with the DNS check, then enable. (force=true overrides, audit-logged)")
            if not spf_ok and force:
                log_audit(conn, email, "sender.enable_forced_no_spf", "sender", sender_id, workspace_id=workspace_id, detail=domain)
            for key, label in (("dkim", "DKIM"), ("dmarc", "DMARC")):
                if not (dns.get(key) or {}).get("present"):
                    dns_warnings.append(f"{label} not found for {domain} — reputation suffers without it")
        if new_state:
            # first activation starts the warmup clock — never before, so a sender
            # created weeks ago but enabled today still ramps from 8/day. ramp_start
            # is set exactly once; disabling/re-enabling does not reset it.
            from app.outreach import now_iso as _now_iso
            conn.execute(
                "UPDATE sender_accounts SET enabled=1, ramp_start=CASE WHEN coalesce(ramp_start,'')='' AND warmup_enabled=1 THEN ? ELSE ramp_start END WHERE id=?",
                (_now_iso()[:10], sender_id),
            )
        else:
            conn.execute("UPDATE sender_accounts SET enabled=0 WHERE id=?", (sender_id,))
        conn.commit()
        log_audit(conn, email, "sender.enable" if new_state else "sender.disable", "sender", sender_id, workspace_id=workspace_id)
        return {"ok": True, "sender_id": sender_id, "enabled": bool(new_state), "dns_warnings": dns_warnings}
    finally:
        conn.close()


@router.get("/api/workspaces/{workspace_id}/senders")
def list_senders_api(workspace_id: int, request: Request):
    """Workspace sender inventory — secrets never included."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, label, sender_email, sender_name, reply_to, daily_limit, enabled, warmup_enabled, ramp_start, created_at FROM sender_accounts WHERE workspace_id=? ORDER BY id",
            (workspace_id,),
        ).fetchall()
        # surface warmup truth so operators can watch the ramp instead of guessing:
        # today's effective cap per sender.
        from app.ses import effective_daily_cap
        senders = []
        for r in rows:
            d = dict(r)
            d["effective_cap"] = effective_daily_cap(d) if d.get("enabled") else 0
            d.pop("warmup_enabled", None)  # internal mechanics; the cap is the actionable truth
            senders.append(d)
        return {"senders": senders}
    finally:
        conn.close()


@router.get("/api/workspaces/{workspace_id}/dns-check")
def dns_check_api(workspace_id: int, request: Request):
    """DNS truth for every domain this workspace sends from — SPF/DKIM/DMARC actually
    validated, not assumed. on-demand (lookups are network-bound), never cached stale."""
    email = actor_email(request)
    conn = connect()
    try:
        try:
            require_workspace_role(conn, workspace_id, email, "viewer")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT sender_email FROM sender_accounts WHERE workspace_id=?", (workspace_id,)).fetchall()
        from app.dnsverify import check_domain, domains_for_senders
        domains = domains_for_senders([r["sender_email"] for r in rows])
        results = [check_domain(d) for d in domains[:10]]
        return {"domains": results, "all_ready": bool(results) and all(r.get("ready") for r in results)}
    finally:
        conn.close()
