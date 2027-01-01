from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import Request, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.google_auth import auth_configured, router as google_auth_router, valid_google_cookie, current_email
from app.outreach import OUTREACH_DB_PATH, init_outreach_db, router as outreach_router
from app.ses import router as ses_router, start_staggered_sender

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "fmcsa_leads.db"
STATIC = ROOT / "static"

init_outreach_db()
app = FastAPI(title="FMCSA Lead Engine MVP")

@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response
app.mount("/static", StaticFiles(directory=STATIC), name="static")

import time as _time
from collections import defaultdict as _dd

_rate_buckets = _dd(list)
RATE_LIMIT_PER_MIN = 240
RATE_LIMIT_GET_PER_MIN = 600

@app.middleware("http")
async def rate_limit(request, call_next):
    ip = request.client.host if request.client else "unknown"
    now = _time.time()
    key = ip if request.method not in ("GET", "HEAD", "OPTIONS") else ip + ":ro"
    bucket = _rate_buckets[key]
    while bucket and now - bucket[0] > 60:
        bucket.pop(0)
    limit = RATE_LIMIT_GET_PER_MIN if request.method in ("GET", "HEAD", "OPTIONS") else RATE_LIMIT_PER_MIN
    if len(bucket) >= limit:
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "rate limit exceeded"}, status_code=429)
    bucket.append(now)
    return await call_next(request)

@app.middleware("http")
async def no_cache_static(request, call_next):
    response = await call_next(request)
    p = request.url.path
    if p == "/" or p.startswith("/static") or p.endswith(".html"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    if p == "/score" or p.startswith("/score/") or p == "/book" or p.startswith("/book/"):
        # the fleetscore kit routes set their own strict CSP per response — the outer
        # policy must not clobber it
        pass
    else:
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; connect-src 'self'; font-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    return response
app.include_router(outreach_router)
app.include_router(ses_router)
from app.onboarding_api import router as onboarding_router
app.include_router(onboarding_router)
from app.consultations import router as consultations_router
app.include_router(consultations_router)
try:
    from app.fleetscore.routes import router as score_router
    app.include_router(score_router)
    from app.fleetscore.booking import router as book_router
    app.include_router(book_router)
except Exception as _score_exc:
    print("score api load error:", _score_exc, flush=True)

ALLOWED_ORIGIN_SUFFIXES = ("truck-provider.com", "localhost", "127.0.0.1")


@app.middleware("http")
async def csrf_origin_guard(request: Request, call_next):
    """State-changing requests with an Origin header must come from our own sites.
    SameSite=Lax does not protect against sibling subdomains — this does."""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = (request.headers.get("origin") or "").strip()
        if origin:
            try:
                from urllib.parse import urlparse
                host = (urlparse(origin).hostname or "").lower()
            except Exception:
                host = ""
            if not host or not any(host == sfx or host.endswith("." + sfx) for sfx in ALLOWED_ORIGIN_SUFFIXES):
                try:
                    print(f"CSRF ORIGIN REJECTED: {origin} {request.method} {request.url.path}", flush=True)
                except Exception:
                    pass
                from fastapi.responses import JSONResponse
                return JSONResponse({"detail": "cross-origin request rejected"}, status_code=403)
    return await call_next(request)

app.include_router(google_auth_router)
try:
    from app.workspace_api import router as workspace_router
    app.include_router(workspace_router)
except Exception as _ws_exc:
    print("workspace api load error:", _ws_exc, flush=True)
try:
    from app.cyber2027_api import router as cyber2027_router
    app.include_router(cyber2027_router)
except Exception as _c27_exc:
    print("cyber2027 api load error:", _c27_exc, flush=True)


def enforce_secret_policy():
    import os as _os
    if auth_configured() and not (_os.environ.get("GOOGLE_SESSION_SECRET") or ""):
        raise RuntimeError("GOOGLE_SESSION_SECRET is required when Google OAuth is configured; refusing to start")


def run_startup_migrations():
    """Run every idempotent schema migration at boot so no column depends on first enrollment."""
    try:
        from app import outreach as _out
        _out.init_outreach_db()
    except Exception as exc:
        print(f"startup migration error: {exc}", flush=True)
    try:
        from app import outreach as _out
        from app import ses as _ses
        conn = _out.connect()
        try:
            _ses._ensure_schema(conn)
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        print(f"startup migration (ses) error: {exc}", flush=True)


@app.on_event("startup")
async def start_background_workers():
    enforce_secret_policy()
    run_startup_migrations()
    start_staggered_sender(app)


MAX_BODY_BYTES = 1_000_000


@app.middleware("http")
async def body_size_guard(request, call_next):
    cl = request.headers.get("content-length")
    limit = 30 * 1024 * 1024 if "/documents" in request.url.path else MAX_BODY_BYTES
    if cl and cl.isdigit() and int(cl) > limit:
        return PlainTextResponse("Request body too large", status_code=413)
    return await call_next(request)


@app.middleware("http")
async def public_access_guard(request, call_next):
    open_paths = request.url.path == "/health" or request.url.path == "/api/ses/events" or request.url.path == "/score" or request.url.path.startswith("/score/") or request.url.path == "/book" or request.url.path.startswith("/book/") or request.url.path.startswith("/api/track/open/") or request.url.path.startswith("/api/unsub/") or request.url.path.startswith("/api/click/") or request.url.path.startswith("/auth/") or (request.url.path == "/api/inbound-leads" and request.method == "POST") or request.url.path == "/api/lpv"
    if open_paths:
        return await call_next(request)
    if auth_configured():
        if valid_google_cookie(request):
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-cache"
            return response
        if not request.url.path.startswith("/api/"):
            return RedirectResponse("/auth/login", status_code=302)
        return PlainTextResponse("Login required", status_code=401)
    return await call_next(request)


import logging as _logging
import re as _re_log


class _QueryScrubFilter(_logging.Filter):
    """Strip query strings from access-log lines without breaking uvicorn's 5-arg format."""

    def filter(self, record):
        try:
            args = record.args
            if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
                mutable = list(args)
                mutable[2] = args[2].split("?", 1)[0]
                record.args = tuple(mutable)
        except Exception:
            pass
        return True


_logging.basicConfig(level=_logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
_logging.getLogger("uvicorn.access").addFilter(_QueryScrubFilter())

refresh_state: dict[str, Any] = {"running": False, "started_at": None, "finished_at": None, "returncode": None, "log_tail": ""}


def db() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise HTTPException(status_code=503, detail="Database not built yet. Run ingestion first.")
    conn = sqlite3.connect(DB_PATH)
    try:
        from app.clock import register_clock
        register_clock(conn)
    except Exception:
        pass
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=15000")
    except Exception:
        pass
    conn.execute("ATTACH DATABASE ? AS outreachdb", (str(OUTREACH_DB_PATH),))
    return conn


def parse_json_list(value: str | None) -> list[str]:
    try:
        return json.loads(value or "[]")
    except Exception:
        return []


def lead_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for key in ("cargo_types", "freight_tags", "exclusion_tags"):
        d[key] = parse_json_list(d.get(key))
    d.pop("raw_json", None)
    return d


def cutoff_for_months(months: int | None) -> str | None:
    if not months or months <= 0:
        return None
    days = {3: 92, 6: 183, 9: 274}.get(months, round(months * 30.4))
    return (date.today() - timedelta(days=days)).isoformat()


def valid_iso_date(value: str | None, field: str) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{field} must be YYYY-MM-DD")


def fts_query_text(q: str) -> str | None:
    import re as _re
    tokens = _re.findall(r"[A-Za-z0-9]+", q)[:8]
    if not tokens:
        return None
    return " ".join(t + "*" for t in tokens)


def build_filters(
    months: int | None,
    fleet_min: int | None,
    fleet_max: int | None,
    state: str | None,
    fit: str | None,
    contact: str | None,
    authority: str | None,
    freight: str | None,
    q: str | None,
    country: str | None,
    source: str | None,
    pipeline: str | None,
    days: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    usdot_status: str | None = None,
    auth_status: str | None = None,
    status_changed_days: int | None = None,
    use_fts: bool = False,
) -> tuple[list[str], list[Any]]:
    where = ["1=1"]
    params: list[Any] = []
    start_date = valid_iso_date(date_from, "date_from")
    end_date = valid_iso_date(date_to, "date_to")
    if start_date:
        where.append("qualifying_date >= ?")
        params.append(start_date)
    if end_date:
        where.append("qualifying_date <= ?")
        params.append(end_date)
    if not start_date and not end_date:
        cutoff = None
        if days is not None:
            if days > 0:
                cutoff = (date.today() - timedelta(days=min(days, 3650))).isoformat()
        else:
            cutoff = cutoff_for_months(months)
        if cutoff:
            where.append("qualifying_date >= ?")
            params.append(cutoff)
    if fleet_min is not None:
        where.append("power_units >= ?")
        params.append(fleet_min)
    if fleet_max is not None:
        where.append("power_units <= ?")
        params.append(fleet_max)
    if state:
        where.append("phy_state = ?")
        params.append(state.upper())
    if country:
        where.append("phy_country = ?")
        params.append(country.upper())
    if source in {"dot", "authority"}:
        where.append("qualifying_source = ?")
        params.append(source)
    if fit == "target":
        where.append("fit_category IN ('high_confidence','qualified')")
    elif fit and fit != "all":
        where.append("fit_category = ?")
        params.append(fit)
    if authority == "active":
        where.append("authority_status = 'Active'")
    elif authority == "not_active":
        where.append("coalesce(authority_status,'') != 'Active'")
    elif authority == "missing":
        where.append("coalesce(authority_status,'') = ''")
    def _multi(raw):
        vals = [v.strip() for v in (raw or "").split(",") if v.strip()]
        return vals[:12]
    usdot_vals = _multi(usdot_status)
    if usdot_vals:
        where.append("coalesce(usdot_status,'') IN (" + ",".join("?" for _ in usdot_vals) + ")")
        params.extend(usdot_vals)
    auth_vals = _multi(auth_status)
    if auth_vals:
        where.append("coalesce(authority_status,'') IN (" + ",".join("?" for _ in auth_vals) + ")")
        params.extend(auth_vals)
    if status_changed_days and status_changed_days > 0:
        sc_cutoff = (date.today() - timedelta(days=min(status_changed_days, 3650))).isoformat()
        where.append("EXISTS (SELECT 1 FROM status_history sh WHERE sh.dot_number=leads.dot_number AND sh.changed_at >= ?)")
        params.append(sc_cutoff)
    if contact == "email":
        where.append("has_email = 1")
    elif contact == "phone":
        where.append("has_phone = 1")
    elif contact == "cell":
        where.append("has_cell = 1")
    elif contact == "email_phone":
        where.append("has_email = 1 AND has_phone = 1")
    elif contact == "email_cell":
        where.append("has_email = 1 AND has_cell = 1")
    if freight and freight != "all":
        where.append("freight_tags LIKE ?")
        params.append(f"%{freight}%")
    if q:
        fts = fts_query_text(q.strip()) if use_fts else None
        if fts:
            where.append("leads.rowid IN (SELECT rowid FROM leads_fts WHERE leads_fts MATCH ?)")
            params.append(fts)
        else:
            like = f"%{q.strip()}%"
            where.append("(leads.legal_name LIKE ? OR leads.dba_name LIKE ? OR leads.dot_number LIKE ? OR leads.docket_number LIKE ? OR leads.email_address LIKE ? OR leads.phone LIKE ? OR leads.cell_phone LIKE ? OR leads.company_officer LIKE ?)")
            params.extend([like] * 8)
    if pipeline == "in_outreach":
        where.append("EXISTS (SELECT 1 FROM outreachdb.outreach_leads ol WHERE ol.dot_number = leads.dot_number)")
    elif pipeline == "not_in_outreach":
        where.append("NOT EXISTS (SELECT 1 FROM outreachdb.outreach_leads ol WHERE ol.dot_number = leads.dot_number)")
    elif pipeline and pipeline != "all":
        where.append("EXISTS (SELECT 1 FROM outreachdb.outreach_leads ol WHERE ol.dot_number = leads.dot_number AND ol.status = ?)")
        params.append(pipeline)
    return where, params


SORTS = {
    "newest": "qualifying_date DESC, leads.dot_number DESC",
    "oldest": "qualifying_date ASC, leads.dot_number ASC",
    "fleet_asc": "power_units ASC, qualifying_date DESC",
    "fleet_desc": "power_units DESC, qualifying_date DESC",
    "name": "legal_name ASC",
    "state": "phy_state ASC, legal_name ASC",
    "contact": "contact_score DESC, qualifying_date DESC",
}


def query_leads(args: dict[str, Any], paginate: bool = True) -> tuple[list[dict[str, Any]], int]:
    conn = db()
    use_fts = False
    try:
        use_fts = bool(conn.execute("SELECT 1 FROM leads_fts LIMIT 1").fetchone())
    except Exception:
        use_fts = False
    where, params = build_filters(
        args.get("months"), args.get("fleet_min"), args.get("fleet_max"), args.get("state"),
        args.get("fit"), args.get("contact"), args.get("authority"), args.get("freight"), args.get("q"), args.get("country"), args.get("source"), args.get("pipeline"),
        args.get("days"), args.get("date_from"), args.get("date_to"),
        args.get("usdot_status"), args.get("auth_status"), args.get("status_changed_days"),
        use_fts,
    )
    dot_numbers = [str(x) for x in (args.get("dot_numbers") or []) if str(x).strip()][:500]
    if dot_numbers:
        where.append(f"leads.dot_number IN ({','.join('?' for _ in dot_numbers)})")
        params.extend(dot_numbers)
    sql_where = " AND ".join(where)
    try:
        total = conn.execute(f"SELECT count(*) FROM leads WHERE {sql_where}", params).fetchone()[0]
        order = SORTS.get(args.get("sort") or "newest", SORTS["newest"])
        sql = f"""
            SELECT leads.*, ol.status outreach_status, ol.assigned_campaign, ol.next_follow_up, ol.last_contacted_at, ol.notes outreach_notes
            FROM leads LEFT JOIN outreachdb.outreach_leads ol ON ol.dot_number = leads.dot_number
            WHERE {sql_where} ORDER BY {order}
        """
        qparams = list(params)
        if paginate:
            page = max(int(args.get("page") or 1), 1)
            page_size = min(max(int(args.get("page_size") or 50), 10), 200)
            sql += " LIMIT ? OFFSET ?"
            qparams.extend([page_size, (page - 1) * page_size])
        else:
            sql += " LIMIT 50000"
        rows = [lead_dict(r) for r in conn.execute(sql, qparams).fetchall()]
        return rows, total
    finally:
        conn.close()


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/leads")
def api_leads(
    months: int | None = Query(9),
    fleet_min: int | None = Query(1),
    fleet_max: int | None = Query(5),
    state: str | None = None,
    fit: str | None = Query("all"),
    contact: str | None = Query("all"),
    authority: str | None = Query("all"),
    freight: str | None = Query("all"),
    country: str | None = None,
    source: str | None = Query("all"),
    pipeline: str | None = Query("all"),
    q: str | None = None,
    sort: str = Query("newest"),
    days: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    usdot_status: str | None = None,
    auth_status: str | None = None,
    status_changed_days: int | None = None,
    page: int = Query(1),
    page_size: int = Query(50),
):
    args = locals().copy()
    rows, total = query_leads(args, paginate=True)
    return {
        "rows": rows,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max((total + page_size - 1) // page_size, 1),
    }


@app.get("/api/leads/{dot_number}")
def api_lead_detail(dot_number: str):
    conn = db()
    try:
        row = conn.execute(
            """
            SELECT leads.*, ol.status outreach_status, ol.assigned_campaign, ol.next_follow_up, ol.last_contacted_at, ol.notes outreach_notes, ol.sequence_id, ol.current_step, ol.paused_until, ol.duplicate_of
            FROM leads LEFT JOIN outreachdb.outreach_leads ol ON ol.dot_number = leads.dot_number
            WHERE leads.dot_number = ?
            """,
            (dot_number,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Lead not found")
        out = lead_dict(row)
        try:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(status_history)").fetchall()]
            if cols:
                hist = conn.execute("SELECT field, old_value, new_value, changed_at FROM status_history WHERE dot_number=? ORDER BY changed_at DESC LIMIT 50", (dot_number,)).fetchall()
                out["status_history"] = [dict(h) for h in hist]
            else:
                out["status_history"] = []
        except Exception:
            out["status_history"] = []
        return out
    finally:
        conn.close()


_stats_cache: dict = {"ts": 0.0, "data": None}


@app.get("/api/stats")
def api_stats():
    import time as _t
    if _stats_cache["data"] is not None and _t.time() - _stats_cache["ts"] < 300:
        return _stats_cache["data"]
    conn = db()
    try:
        def one(sql, params=()):
            return conn.execute(sql, params).fetchone()[0]
        stats = {
            "total_leads": one("SELECT count(*) FROM leads"),
            "fleet_1_5": one("SELECT count(*) FROM leads WHERE power_units = 1"),
            "fleet_15plus": one("SELECT count(*) FROM leads WHERE power_units >= 15"),
            "fleet_15plus": one("SELECT count(*) FROM leads WHERE power_units >= 15"),
            "fleet_15plus_email": one("SELECT count(*) FROM leads WHERE power_units >= 15 AND has_email=1"),
            "fleet_15plus_email": one("SELECT count(*) FROM leads WHERE power_units >= 15 AND has_email=1"),
            "active_authority": one("SELECT count(*) FROM leads WHERE authority_status='Active'"),
            "email_phone": one("SELECT count(*) FROM leads WHERE has_email=1 AND has_phone=1"),
            "email_cell": one("SELECT count(*) FROM leads WHERE has_email=1 AND has_cell=1"),
            "states": one("SELECT count(DISTINCT phy_state) FROM leads"),
        }
        for months in (3, 6, 9):
            cutoff = cutoff_for_months(months)
            stats[f"new_{months}m"] = one("SELECT count(*) FROM leads WHERE qualifying_date >= ? AND power_units = 1", (cutoff,))
        stats["fit"] = {r["fit_category"] or "unknown": r["n"] for r in conn.execute("SELECT fit_category,count(*) n FROM leads GROUP BY fit_category")}
        stats["top_states"] = [dict(r) for r in conn.execute("SELECT phy_state state,count(*) n FROM leads GROUP BY phy_state ORDER BY n DESC LIMIT 10")]
        run = conn.execute("SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT 1").fetchone()
        stats["last_ingest"] = dict(run) if run else None
        stats["refresh"] = refresh_state
        _stats_cache["ts"] = _t.time()
        _stats_cache["data"] = stats
        return stats
    finally:
        conn.close()


@app.get("/api/filters")
def api_filters():
    conn = db()
    try:
        states = [r[0] for r in conn.execute("SELECT DISTINCT phy_state FROM leads WHERE phy_state != '' ORDER BY phy_state")]
        authority_statuses = [r[0] for r in conn.execute("SELECT DISTINCT authority_status FROM leads WHERE authority_status != '' ORDER BY authority_status")]
        return {"states": states, "authority_statuses": authority_statuses}
    finally:
        conn.close()


@app.get("/api/export.csv")
def export_csv(
    request: Request,
    months: int | None = Query(9),
    fleet_min: int | None = Query(1),
    fleet_max: int | None = Query(5),
    state: str | None = None,
    fit: str | None = Query("all"),
    contact: str | None = Query("all"),
    authority: str | None = Query("all"),
    freight: str | None = Query("all"),
    country: str | None = None,
    source: str | None = Query("all"),
    pipeline: str | None = Query("all"),
    q: str | None = None,
    sort: str = Query("newest"),
    days: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    scope: str = Query("filtered"),
    dots: str | None = None,
    page: int = Query(1),
    page_size: int = Query(50),
):
    args = locals().copy()
    if scope == "selected":
        args["dot_numbers"] = [x.strip() for x in (dots or "").split(",") if x.strip()]
        if not args["dot_numbers"]:
            raise HTTPException(status_code=400, detail="No leads selected for export")
    rows, total = query_leads(args, paginate=(scope == "page"))
    output = io.StringIO()
    fields = [
        "dot_number", "docket_number", "legal_name", "dba_name", "company_officer",
        "email_address", "phone", "cell_phone", "power_units", "total_drivers",
        "phy_city", "phy_state", "phy_zip", "qualifying_date", "qualifying_source",
        "add_date", "authority_grant_date", "authority_status", "authority_type",
        "fit_category", "freight_tags", "exclusion_tags", "cargo_types",
        "outreach_status", "assigned_campaign", "next_follow_up", "last_contacted_at", "outreach_notes",
    ]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        flat = row.copy()
        for key in ("freight_tags", "exclusion_tags", "cargo_types"):
            flat[key] = "; ".join(flat.get(key) or [])
        writer.writerow({k: ("'" + str(flat.get(k, ""))) if str(flat.get(k, ""))[:1] in ("=", "+", "-", "@", "\t", "\r") else flat.get(k, "") for k in fields})
    output.seek(0)
    filename = f"fmcsa-leads-{scope}-{date.today().isoformat()}.csv"
    try:
        from app import authx
        import sqlite3 as _sq
        aconn = _sq.connect(str(OUTREACH_DB_PATH), timeout=15)
        aconn.row_factory = _sq.Row
        try:
            authx.audit(aconn, current_email(request), "export_csv", f"scope {scope}, {len(rows)} rows")
        finally:
            aconn.close()
    except Exception:
        pass
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/health")
def health(request: Request):
    import sqlite3 as _sq
    authed = False
    try:
        authed = valid_google_cookie(request)
    except Exception:
        authed = False
    try:
        conn = _sq.connect(str(OUTREACH_DB_PATH), timeout=10)
        conn.row_factory = _sq.Row
        try:
            from app import alerts as _alerts
            report = _alerts.health_report(conn, str(OUTREACH_DB_PATH))
            if not authed and isinstance(report, dict):
                return {"ok": report.get("ok", False), "ts": report.get("ts")}
            return report
        finally:
            conn.close()
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


@app.get("/api/audit-log")
def audit_log_api(action: str = "", limit: int = 200, offset: int = 0):
    from app import authx
    import sqlite3 as _sq
    conn = _sq.connect(str(OUTREACH_DB_PATH), timeout=15)
    conn.row_factory = _sq.Row
    try:
        authx.ensure_auth_schema(conn)
        off = max(0, int(offset or 0))
        if action:
            rows = conn.execute("SELECT * FROM audit_log WHERE action=? ORDER BY id DESC LIMIT ? OFFSET ?", (action, min(limit, 1000), off)).fetchall()
            total = conn.execute("SELECT count(*) FROM audit_log WHERE action=?", (action,)).fetchone()[0]
        else:
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ? OFFSET ?", (min(limit, 1000), off)).fetchall()
            total = conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
        actions = [r[0] for r in conn.execute("SELECT DISTINCT action FROM audit_log ORDER BY action").fetchall()]
        out_rows = [dict(r) for r in rows]
        return {"rows": out_rows, "total": total, "actions": actions}
    finally:
        conn.close()


def refresh_worker():
    refresh_state.update({"running": True, "started_at": datetime.utcnow().isoformat() + "Z", "finished_at": None, "returncode": None, "log_tail": ""})
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "ingest.py"), "--months", "9", "--refresh"],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    lines = []
    assert proc.stdout is not None
    for line in proc.stdout:
        lines.append(line.rstrip())
        refresh_state["log_tail"] = "\n".join(lines[-20:])
    code = proc.wait()
    refresh_state.update({"running": False, "finished_at": datetime.utcnow().isoformat() + "Z", "returncode": code})
    try:
        import sqlite3 as _sq
        rc_conn = _sq.connect(str(OUTREACH_DB_PATH), timeout=10)
        rc_conn.execute("INSERT INTO settings(key,value,updated_at) VALUES('last_refresh_rc',?,clockts()) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (str(code),))
        rc_conn.commit()
        rc_conn.close()
    except Exception:
        pass
    if code == 0:
        try:
            from app import outreach as _out
            from app import ses as _ses
            conn = _out.connect()
            try:
                n = _ses.rebuild_email_counts(conn)
                print(f"email carrier counts rebuilt after ingest: {n} rows", flush=True)
            finally:
                conn.close()
        except Exception as exc:
            print(f"post-ingest email counts rebuild error: {exc}", flush=True)


@app.post("/api/refresh")
def api_refresh():
    if refresh_state.get("running"):
        return {"ok": False, "message": "Refresh already running", "refresh": refresh_state}
    thread = threading.Thread(target=refresh_worker, daemon=True)
    thread.start()
    return {"ok": True, "message": "Refresh started", "refresh": refresh_state}


@app.get("/api/refresh")
def api_refresh_status():
    return refresh_state


# ── ARTEX/agentic-attack shield (IC3 PSA I-120526) ──
# Behavioral countermeasures: scanner-UA blocking, recon-path strikes, temp IP bans.
import re as _sh_re

_SH_HOSTILE_UA = _sh_re.compile(
    r"artex|auth-pentest|sqlmap|nuclei|nikto|acunetix|masscan|zgrab|hydra|metasploit|"
    r"nessus|openvas|wpscan|dirbuster|gobuster|feroxbuster|burp|zaproxy|security-scan|"
    r"authorized-scan|vulnerability|exploit", _sh_re.I)

_SH_RECON_PATH = _sh_re.compile(
    r"^/(\.env|\.git|\.svn|\.aws|\.ssh|wp-login|wp-admin|wp-content|xmlrpc\.php|"
    r"phpmyadmin|pma|vendor/|server-status|boaform|cgi-bin|HNAP1|vendor/|\.well-known/(?!openid|webfinger)|"
    r"actuator|jolokia|solr|struts|thinkphp|laravel|adminer|magento|typo3|drupal|joomla)(/|$|\.|\?)", _sh_re.I)

_sh_strikes: dict[str, list[float]] = _dd(list)
_sh_bans: dict[str, float] = {}
SH_BAN_SECONDS = 3600
SH_STRIKE_WINDOW = 300
SH_STRIKE_LIMIT = 3


def _sh_log(kind: str, ip: str, detail: str) -> None:
    print(f"SECURITY SHIELD {kind} ip={ip} {detail}", flush=True)
    try:
        from app.outreach import connect as _conn_fn, now_iso as _niso
        c = _conn_fn()
        try:
            c.execute(
                "CREATE TABLE IF NOT EXISTS security_events(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, ip TEXT, detail TEXT, created_at TEXT)"
            )
            c.execute(
                "INSERT INTO security_events(kind,ip,detail,created_at) VALUES(?,?,?,?)",
                (kind, ip, detail[:300], _niso()),
            )
            c.commit()
        finally:
            c.close()
    except Exception:
        pass


@app.middleware("http")
async def artex_shield(request: Request, call_next):
    from fastapi.responses import JSONResponse
    ip = request.client.host if request.client else "unknown"
    now = _time.time()
    ban_until = _sh_bans.get(ip, 0)
    if ban_until > now:
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    if ban_until and ban_until <= now:
        _sh_bans.pop(ip, None)
    ua = (request.headers.get("user-agent") or "").strip()
    path = request.url.path
    hostile = False
    why = ""
    if ua and _SH_HOSTILE_UA.search(ua):
        hostile = True
        why = f"hostile user-agent: {ua[:80]}"
    elif _SH_RECON_PATH.match(path):
        hostile = True
        why = f"recon path: {path[:80]}"
    if hostile and ip in ("127.0.0.1", "::1", "localhost"):
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    if hostile:
        strikes = _sh_strikes[ip]
        while strikes and now - strikes[0] > SH_STRIKE_WINDOW:
            strikes.pop(0)
        strikes.append(now)
        _sh_log("strike", ip, f"{why} (strike {len(strikes)}/{SH_STRIKE_LIMIT})")
        if len(strikes) >= SH_STRIKE_LIMIT and ip not in ("127.0.0.1", "::1", "localhost"):
            _sh_bans[ip] = now + SH_BAN_SECONDS
            _sh_strikes.pop(ip, None)
            _sh_log("ban", ip, f"banned {SH_BAN_SECONDS}s after repeated hostile probes")
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    return await call_next(request)
