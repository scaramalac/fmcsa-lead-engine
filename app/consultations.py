"""Consultation reminders: 24h/1h pre-appointment touches through the standard compliant
send machinery. Records arrive via the operator API today and the Calendly webhook later —
the machinery is source-agnostic. Each reminder is recorded exactly once (column flags);
the sweep is idempotent and safe to run every worker cycle."""
import sqlite3
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()

DDL = """CREATE TABLE IF NOT EXISTS consultations(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    contact_email TEXT NOT NULL,
    dot_number TEXT NOT NULL DEFAULT '',
    contact_name TEXT NOT NULL DEFAULT '',
    appointment_ts TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    source TEXT NOT NULL DEFAULT 'manual',
    remind24_queued INTEGER NOT NULL DEFAULT 0,
    remind1h_queued INTEGER NOT NULL DEFAULT 0,
    workspace_id INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL)"""


def now_iso() -> str:
    from app.clock import now_iso as _clock_now_iso
    return _clock_now_iso()


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute(DDL)


def _parse_ts(raw: str) -> datetime | None:
    try:
        return datetime.fromisoformat((raw or "").replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def record_consultation(conn, contact_email: str, appointment_ts: str, dot_number: str = "",
                        contact_name: str = "", source: str = "manual", workspace_id: int = 1,
                        notes: str = "") -> dict:
    """Idempotent insert: same email+appointment_ts+source dedupes (Calendly retries)."""
    ensure(conn)
    email = (contact_email or "").strip().lower()
    if not email or "@" not in email:
        return {"ok": False, "error": "valid contact_email required"}
    if not _parse_ts(appointment_ts):
        return {"ok": False, "error": "appointment_ts must be ISO-8601"}
    ts = now_iso()
    # dedupe scope includes workspace (independent-audit P0): the same contact at the same
    # time in TWO different businesses are independent appointments — cross-workspace
    # coalescing silently dropped one tenant's consultation and its reminders.
    existing = conn.execute(
        "SELECT id FROM consultations WHERE contact_email=? AND appointment_ts=? AND source=? AND workspace_id=?",
        (email, appointment_ts, source, int(workspace_id or 1))).fetchone()
    if existing:
        return {"ok": True, "id": existing["id"], "duplicate": True}
    cur = conn.execute(
        """INSERT INTO consultations(contact_email,dot_number,contact_name,appointment_ts,status,source,workspace_id,notes,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (email, (dot_number or "").strip(), (contact_name or "").strip(), appointment_ts,
         "scheduled", source, int(workspace_id or 1), (notes or "")[:500], ts, ts))
    return {"ok": True, "id": int(cur.lastrowid)}


def sweep_consultation_reminders(conn) -> int:
    """Queue due reminders. Returns rows queued. Never raises past the table-ensure —
    a consultations failure must never break the send worker."""
    ensure(conn)
    try:
        from app.ses import get_setting
        t24 = (get_setting(conn, "consult_remind24_template_id") or "").strip()
        t1h = (get_setting(conn, "consult_remind1h_template_id") or "").strip()
    except Exception:
        return 0
    if not (t24.isdigit() or t1h.isdigit()):
        return 0  # not configured — activation is an operator decision
    now = datetime.now(timezone.utc)
    ts = now_iso()
    queued = 0
    for c in conn.execute("SELECT * FROM consultations WHERE status='scheduled'").fetchall():
        appt = _parse_ts(c["appointment_ts"])
        if not appt:
            continue
        if appt.tzinfo is None:
            appt = appt.replace(tzinfo=timezone.utc)
        hours_left = (appt - now).total_seconds() / 3600.0
        if hours_left < -2:
            # long past — no point reminding; leave for operator review/completion
            continue
        dot = c["dot_number"] or ("consult-" + str(c["id"]))
        for flag, tid, horizon in (("remind24_queued", t24, 24.5), ("remind1h_queued", t1h, 1.2)):
            if c[flag] or not tid.isdigit():
                continue
            if hours_left > horizon or hours_left < 0:
                continue
            tpl = conn.execute("SELECT subject,body,channel FROM templates WHERE id=? AND active=1", (int(tid),)).fetchone()
            if not tpl:
                break  # template missing/inactive — no further reminders can fire either
            try:
                if (tpl["channel"] or "email") != "email":
                    # send_queue rows are emails — an sms-channel template would go out as a
                    # blank-subject email. sms reminders need the sms machinery; until then the
                    # reminder is skipped honestly rather than sent malformed.
                    conn.execute(f"UPDATE consultations SET {flag}=1, updated_at=? WHERE id=?", (ts, c["id"]))
                    continue
            except (KeyError, IndexError):
                pass  # older fixture schemas without channel column: treat as email
            body = (tpl["body"] or "").replace("{{appointment_time}}", c["appointment_ts"]).replace("{{contact_name}}", c["contact_name"] or "there")
            subject = (tpl["subject"] or "").replace("{{contact_name}}", c["contact_name"] or "there")
            dup = conn.execute(
                "SELECT 1 FROM send_queue WHERE recipient=? AND subject=? AND status IN ('pending','processing','sent') LIMIT 1",
                (c["contact_email"], subject)).fetchone()
            if not dup:
                conn.execute(
                    """INSERT INTO send_queue(dot_number,template_id,recipient,subject,body,status,scheduled_at,created_at,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (dot, int(tid), c["contact_email"], subject, body, "pending", ts, ts, ts))
                queued += 1
            conn.execute(f"UPDATE consultations SET {flag}=1, updated_at=? WHERE id=?", (ts, c["id"]))
    conn.commit()
    return queued


class ConsultationIn(BaseModel):
    contact_email: str
    appointment_ts: str
    dot_number: str = ""
    contact_name: str = ""
    source: str = "manual"
    notes: str = ""


def _conn():
    from app.outreach import connect
    return connect()


@router.post("/api/consultations")
def create_consultation(payload: ConsultationIn):
    conn = _conn()
    try:
        out = record_consultation(conn, payload.contact_email, payload.appointment_ts,
                                  payload.dot_number, payload.contact_name, payload.source,
                                  notes=payload.notes)
        conn.commit()
        if not out.get("ok"):
            from fastapi import HTTPException
            raise HTTPException(status_code=400, detail=out.get("error", "invalid"))
        return out
    finally:
        conn.close()


@router.get("/api/consultations")
def list_consultations(status: str = ""):
    conn = _conn()
    try:
        ensure(conn)
        if status:
            rows = conn.execute("SELECT * FROM consultations WHERE status=? ORDER BY appointment_ts LIMIT 500", (status,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM consultations ORDER BY appointment_ts LIMIT 500").fetchall()
        return {"rows": [dict(r) for r in rows]}
    finally:
        conn.close()


@router.post("/api/consultations/{cid}/status")
def set_consultation_status(cid: int, payload: dict):
    conn = _conn()
    try:
        ensure(conn)
        st = (payload.get("status") or "").strip()
        if st not in ("scheduled", "completed", "cancelled", "no_show"):
            from fastapi import HTTPException
            raise HTTPException(status_code=400, detail="status must be scheduled/completed/cancelled/no_show")
        conn.execute("UPDATE consultations SET status=?, updated_at=? WHERE id=?", (st, now_iso(), cid))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()
