"""Section 7: onboarding checklist + documents + cost-per-signed analytics."""
import os
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, UploadFile, File, Request
from fastapi.responses import FileResponse

router = APIRouter()
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
DOCS_DIR = os.path.join(DATA_DIR, "lead_documents")

def now_iso() -> str:
    from app.clock import now_iso as _clock_now_iso
    return _clock_now_iso()

def _conn():
    from app.outreach import connect
    return connect()

def _rows(conn, sql, params=()):
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]

ONBOARD_SQL = "CREATE TABLE IF NOT EXISTS onboarding(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT NOT NULL UNIQUE, agreement_sent INTEGER DEFAULT 0, agreement_signed INTEGER DEFAULT 0, w9_received INTEGER DEFAULT 0, insurance_cert INTEGER DEFAULT 0, authority_verified INTEGER DEFAULT 0, first_load INTEGER DEFAULT 0, signed_date TEXT, revenue REAL DEFAULT 0, updated_at TEXT)"
DOCS_SQL = "CREATE TABLE IF NOT EXISTS lead_documents(id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT NOT NULL, filename TEXT NOT NULL, stored_path TEXT NOT NULL, uploaded_at TEXT, uploaded_by TEXT)"
CHECKLIST = ["agreement_sent", "agreement_signed", "w9_received", "insurance_cert", "authority_verified", "first_load"]

def ensure(conn):
    conn.execute(ONBOARD_SQL)
    conn.execute(DOCS_SQL)
    conn.commit()


def maybe_enroll_onboarding_drip(conn, dot: str, prior_signed: int, now_signed: int) -> None:
    """Onboarding drip enrollment: the moment a carrier's agreement is signed, the funnel
    they came in through is over — but the relationship communication is just starting.
    Enroll into the onboarding drip sequence (setting onboarding_sequence_id) so the
    welcome/first-load/settlement touches flow through the same compliant send machinery
    (suppression, windows, per-mailbox pacing) as everything else. Never raises —
    a drip failure must not break onboarding bookkeeping."""
    try:
        if not now_signed or prior_signed:
            return  # only the 0->1 transition enrolls — re-saves never duplicate
        raw = ""
        try:
            from app.ses import get_setting
            raw = (get_setting(conn, "onboarding_sequence_id") or "").strip()
        except Exception:
            raw = ""
        if not raw.isdigit():
            return  # drip not configured — activation is an operator decision
        seq = conn.execute("SELECT id FROM sequences WHERE id=? AND active=1", (int(raw),)).fetchone()
        if not seq:
            return
        ts = now_iso()
        lead = conn.execute("SELECT dot_number FROM outreach_leads WHERE dot_number=?", (dot,)).fetchone()
        if lead:
            # stop whatever marketing sequence they were in — they converted; drip replaces it
            conn.execute("""UPDATE outreach_leads SET sequence_id=?, current_step=0, status='follow_up',
                            next_follow_up=?, updated_at=? WHERE dot_number=?""",
                         (int(raw), ts[:10], ts, dot))
        else:
            conn.execute("""INSERT INTO outreach_leads(dot_number,status,sequence_id,current_step,next_follow_up,created_at,updated_at)
                            VALUES(?,?,?,?,?,?,?)""",
                         (dot, "follow_up", int(raw), 0, ts[:10], ts, ts))
        conn.execute("""UPDATE send_queue SET status='cancelled', error='converted: onboarding drip replaces marketing funnel', updated_at=?
                        WHERE dot_number=? AND status IN ('pending','processing')""", (ts, dot))
        conn.execute("INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
                     (dot, "onboarding_drip_enrolled", "system", f"agreement signed — enrolled in onboarding sequence {raw}", ts))
    except Exception as exc:
        print(f"ONBOARDING DRIP ENROLL ERROR {dot}: {exc}", flush=True)

@router.get("/api/outreach/leads/{dot}/onboarding")
def get_onboarding(dot: str):
    conn = _conn()
    try:
        ensure(conn)
        r = conn.execute("SELECT * FROM onboarding WHERE dot_number=?", (dot,)).fetchone()
        docs = _rows(conn, "SELECT id,filename,uploaded_at,uploaded_by FROM lead_documents WHERE dot_number=?", (dot,))
        return {"onboarding": dict(r) if r else None, "documents": docs}
    finally:
        conn.close()

@router.post("/api/outreach/leads/{dot}/onboarding")
def save_onboarding(dot: str, payload: dict, request: Request):
    conn = _conn()
    try:
        ensure(conn)
        ts = now_iso()
        vals = {k: int(bool(payload.get(k, 0))) for k in CHECKLIST}
        vals["signed_date"] = payload.get("signed_date") or None
        if vals["signed_date"]:
            try:
                datetime.strptime(vals["signed_date"], "%Y-%m-%d")
            except (ValueError, TypeError):
                raise HTTPException(status_code=400, detail="signed_date must be YYYY-MM-DD")
        try:
            vals["revenue"] = float(payload.get("revenue") or 0)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="revenue must be a number")
        if vals["revenue"] < 0 or vals["revenue"] > 10_000_000:
            raise HTTPException(status_code=400, detail="revenue must be between 0 and 10,000,000")
        if vals["agreement_signed"] and not vals["signed_date"]:
            vals["signed_date"] = ts[:10]
        existing = conn.execute("SELECT id, agreement_signed FROM onboarding WHERE dot_number=?", (dot,)).fetchone()
        prior_signed = int(existing["agreement_signed"] or 0) if existing else 0
        if existing:
            conn.execute("UPDATE onboarding SET agreement_sent=?,agreement_signed=?,w9_received=?,insurance_cert=?,authority_verified=?,first_load=?,signed_date=?,revenue=?,updated_at=? WHERE dot_number=?",
                (vals["agreement_sent"], vals["agreement_signed"], vals["w9_received"], vals["insurance_cert"], vals["authority_verified"], vals["first_load"], vals["signed_date"], vals["revenue"], ts, dot))
        else:
            conn.execute("INSERT INTO onboarding(dot_number,agreement_sent,agreement_signed,w9_received,insurance_cert,authority_verified,first_load,signed_date,revenue,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (dot, vals["agreement_sent"], vals["agreement_signed"], vals["w9_received"], vals["insurance_cert"], vals["authority_verified"], vals["first_load"], vals["signed_date"], vals["revenue"], ts))
        try:
            from app.outreach import _audit
            _audit(request, conn, "onboarding_update", f"dot {dot}: " + str({k: v for k, v in vals.items() if v})[:200])
        except Exception:
            pass
        maybe_enroll_onboarding_drip(conn, dot, prior_signed, vals["agreement_signed"])
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()

ALLOWED_DOC_EXTS = {".pdf", ".jpg", ".jpeg", ".png", ".docx"}
DOC_MAGIC = {
    ".pdf": [b"%PDF"],
    ".jpg": [b"\xff\xd8\xff"],
    ".jpeg": [b"\xff\xd8\xff"],
    ".png": [b"\x89PNG"],
    ".docx": [b"PK\x03\x04"],
}


@router.post("/api/outreach/leads/{dot}/documents")
async def upload_document(dot: str, file: UploadFile = File(...)):
    os.makedirs(DOCS_DIR, exist_ok=True)
    safe = "".join(c for c in (file.filename or "doc") if c.isalnum() or c in "._- ")[:100]
    ext = os.path.splitext(safe)[1].lower()
    if ext not in ALLOWED_DOC_EXTS:
        raise HTTPException(status_code=400, detail=f"File type not allowed — PDF, JPG, PNG or DOCX only (got '{ext or 'no extension'}')")
    safe_dot = "".join(c for c in dot if c.isalnum() or c in "._-")[:60] or "unknown"
    stored = f"{safe_dot}_{int(datetime.now().timestamp())}_{safe}"
    content = await file.read()
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large (25MB max)")
    if len(content) < 8 or not any(content.startswith(m) for m in DOC_MAGIC.get(ext, [])):
        raise HTTPException(status_code=400, detail="File content does not match its extension — upload rejected")
    with open(os.path.join(DOCS_DIR, stored), "wb") as f:
        f.write(content)
    conn = _conn()
    try:
        ensure(conn)
        conn.execute("INSERT INTO lead_documents(dot_number,filename,stored_path,uploaded_at) VALUES(?,?,?,?)", (dot, safe, stored, now_iso()))
        conn.commit()
        return {"ok": True, "filename": safe}
    finally:
        conn.close()

@router.get("/api/outreach/leads/{dot}/documents/{doc_id}")
def download_document(dot: str, doc_id: int):
    conn = _conn()
    try:
        ensure(conn)
        r = conn.execute("SELECT * FROM lead_documents WHERE id=? AND dot_number=?", (doc_id, dot)).fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="Not found")
        path = os.path.realpath(os.path.join(DOCS_DIR, r["stored_path"]))
        if not path.startswith(os.path.realpath(DOCS_DIR) + os.sep):
            raise HTTPException(status_code=400, detail="invalid path")
        if not os.path.exists(path):
            raise HTTPException(status_code=404, detail="File missing")
        return FileResponse(path, filename=r["filename"])
    finally:
        conn.close()

@router.get("/api/analytics/onboarding")
def analytics_onboarding():
    conn = _conn()
    try:
        ensure(conn)
        total = _rows(conn, "SELECT COUNT(*) signed, coalesce(SUM(revenue),0) revenue FROM onboarding WHERE agreement_signed=1")
        by_status = _rows(conn, "SELECT 'all' st, COUNT(DISTINCT dot_number) signed, coalesce(SUM(revenue),0) revenue FROM onboarding WHERE agreement_signed=1")
        try:
            fm = _rows(conn, "SELECT coalesce(l.authority_status,'unknown') st, COUNT(DISTINCT o.dot_number) signed, coalesce(SUM(o.revenue),0) revenue FROM onboarding o LEFT JOIN fmcsa.leads l ON l.dot_number=o.dot_number WHERE o.agreement_signed=1 GROUP BY st")
            if fm:
                by_status = fm
        except Exception:
            pass
        emails_sent = conn.execute("SELECT COUNT(*) FROM sent_messages").fetchone()[0]
        t = total[0] if total else {"signed": 0, "revenue": 0}
        # emails_per_signed is a volume ratio, not a cost. cac_dollars is monetary:
        # SES at $0.10/1000 emails; domain/infra amortized separately — floor estimate.
        t["emails_per_signed"] = round(emails_sent / t["signed"], 1) if t["signed"] else None
        t["cac_dollars"] = round((emails_sent * 0.0001) / t["signed"], 2) if t["signed"] else None
        t["emails_sent"] = emails_sent
        return {"totals": t, "by_status": by_status}
    finally:
        conn.close()
