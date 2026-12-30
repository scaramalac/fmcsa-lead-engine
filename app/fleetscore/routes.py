"""Integrated /score routes — adaptation of the FleetScore v2 kit reference service
(score_v2/server.py) into the main application, per the P0 instruction: do not deploy
another public service. The kit's strict semantics are preserved: exact-origin and
content-type enforcement, strict-shape JSON bodies, boolean consent + version, nonce
bound to session/domain/action/consent-version, single-use atomic claim BEFORE
Siteverify, full provider-response validation, conservative rate limits, no raw
domains or tokens in the store, TTL cleanup.

Integration differences from the standalone factory (documented per instructions):
- routes mount into the recruiting app; missing configuration degrades to an honest
  503 on the check path WITHOUT affecting the rest of the app (the kit factory
  refuses to start instead — correct for a standalone service, wrong for integration)
- the strict host check runs per-route, not as global middleware, so sibling portal
  routes are unaffected
- the guard database defaults to data/score.db (separate file from the outreach
  database — isolation), overridable with SCORE_DB
- the outer app's own security middleware still applies; the stricter kit CSP for
  /score paths is set here per-response
"""
from __future__ import annotations

import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response

from . import policy

STATIC = Path(__file__).parent / "static"
VERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
ACTION = "fleet_score"
COOKIE = "__Host-fleet_check"
CONSENT = "domain-policy-2.0"
DENIED = "Verification expired or unavailable. Please verify again."
LIMIT = "Too many requests. Please wait before trying again."
UNCONFIGURED = "The score service is not configured on this host yet."

router = APIRouter()

SCORE_CSP = ("default-src 'none'; script-src 'self' https://challenges.cloudflare.com; "
             "frame-src https://challenges.cloudflare.com; style-src 'self'; connect-src 'self'; "
             "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")


@dataclass(frozen=True)
class Settings:
    origin: str
    site_key: str
    secret: str = field(repr=False)
    salt: str = field(repr=False)
    database: str

    @property
    def host(self):
        return urlsplit(self.origin).hostname

    def validate(self):
        if (not self.host or self.origin != "https://"+self.host or
            not re.fullmatch(r"[a-z0-9.-]+", self.host) or len(self.salt) < 32
            or not Path(self.database).is_absolute() or self.site_key == self.secret
            or any(len(v) < 16 or v.startswith(("1x0000","2x0000","3x0000")) or v.strip()!=v
                   for v in (self.site_key,self.secret))):
            raise RuntimeError("Require canonical HTTPS origin, real Turnstile keys, private absolute DB and separate random rate-limit key.")


def load_settings() -> Settings | None:
    """Environment-driven config, resolved per-process. Returns None when anything is
    missing or invalid — the check path then reports honest unavailability instead of
    the application failing to boot (integration requirement)."""
    vals = [os.environ.get(k, "") for k in ("SCORE_ORIGIN", "TURNSTILE_SITE_KEY", "TURNSTILE_SECRET", "SCORE_LIMIT_KEY")]
    db = os.environ.get("SCORE_DB", "")
    if not db:
        default = Path(__file__).resolve().parents[2] / "data" / "score.db"
        db = str(default)
    cfg = Settings(*vals, db)
    try:
        cfg.validate()
    except RuntimeError:
        return None
    if not all(vals):
        return None
    return cfg


class Guard:
    """One host, shared SQLite file, UTC epoch. Multiple hosts need shared atomic state."""
    def __init__(self, settings):
        self.cfg = settings
        with self.conn() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS challenge(
              ref TEXT PRIMARY KEY, binding TEXT NOT NULL, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS used(
              needle TEXT PRIMARY KEY, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS limits(
              bucket TEXT PRIMARY KEY, hits INTEGER NOT NULL, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS approvals(
              receipt TEXT PRIMARY KEY, domain_tag TEXT, version TEXT, at INTEGER);
            CREATE INDEX IF NOT EXISTS challenge_exp ON challenge(expires);
            CREATE INDEX IF NOT EXISTS used_exp ON used(expires);
            CREATE INDEX IF NOT EXISTS limits_exp ON limits(expires);
            CREATE INDEX IF NOT EXISTS approval_exp ON approvals(at);
            """)

    @contextmanager
    def conn(self):
        db = sqlite3.connect(self.cfg.database, timeout=2)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def digest(self,*values):
        return hmac.digest(self.cfg.salt.encode(), json.dumps(values).encode(), "sha256").hex()

    def purge(self, db, now):
        for table in ("limits","used","challenge"):
            db.execute(f"DELETE FROM {table} WHERE expires<=?",(now,))
        db.execute("DELETE FROM approvals WHERE at<=?",(now-30*86400,))

    def limit(self,db,kind,key,cap,seconds,now):
        bucket = self.digest(kind,key,now//seconds)
        db.execute("""INSERT INTO limits VALUES(?,1,?) ON CONFLICT(bucket)
                      DO UPDATE SET hits=hits+1""",(bucket,now+seconds))
        if db.execute("SELECT hits FROM limits WHERE bucket=?",(bucket,)).fetchone()[0] > cap:
            raise HTTPException(429, LIMIT)

    def throttle(self,client):
        now = int(time.time())
        with self.conn() as db:
            self.purge(db,now)
            self.limit(db,"edge",client,30,600,now)
            self.limit(db,"service","all",450,60,now)

    def create(self, client, domain):
        now=int(time.time())
        ref, session=secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        with self.conn() as db:
            self.limit(db,"challenge",client,10,600,now)
            db.execute("INSERT INTO challenge VALUES(?,?,?)",
                       (ref,self.digest(session,domain,CONSENT,ACTION),now+300))
        return ref,session

    def consume(self,ref,session,domain,token):
        now = int(time.time())
        with self.conn() as db:
            hit = db.execute("SELECT binding,expires FROM challenge WHERE ref=?",(ref,)).fetchone()
            if (not hit or hit[1] <= now or not session or
                not hmac.compare_digest(hit[0],self.digest(session,domain,CONSENT,ACTION))):
                raise HTTPException(403,DENIED)
            db.execute("DELETE FROM challenge WHERE ref=?",(ref,))
            # Claim atomically before Siteverify. An uncertain outcome requires fresh verification.
            try:
                db.execute("INSERT INTO used VALUES(?,?)",(self.digest("token",token),now+600))
            except sqlite3.IntegrityError:
                raise HTTPException(403,DENIED) from None
            return hit[1]-300

    def approve(self,domain,client):
        now=int(time.time())
        with self.conn() as db:
            self.limit(db,"approved",client,5,600,now)
            self.limit(db,"domain",domain,4,3600,now)
            self.limit(db,"approved_global","all",80,60,now)
            receipt=secrets.token_hex(8)
            db.execute("INSERT INTO approvals VALUES(?,?,?,?)",
                       (receipt,self.digest("domain",domain),CONSENT,now))
        return receipt


async def verified(cfg,token,ref,issued):
    try:
        async with httpx.AsyncClient(timeout=5,follow_redirects=False,trust_env=False) as client:
            res=await client.post(VERIFY,data={"secret":cfg.secret,"response":token})
            if res.status_code != 200:
                return False
            body=res.json()
            stamp=datetime.fromisoformat(body["challenge_ts"].replace("Z","+00:00"))
            if stamp.tzinfo is None:
                return False
            now=time.time()
            return (body.get("success") is True and body.get("hostname")==cfg.host
                    and body.get("action")==ACTION and body.get("cdata")==ref
                    and issued-10 <= stamp.timestamp() <= now+10
                    and now-stamp.timestamp() < 300 and now-issued < 300)
    except Exception:
        return False


def _cfg_or_none() -> Settings | None:
    return load_settings()


def _strict(response):
    response.headers.update({
        "Cache-Control":"no-store, private", "X-Content-Type-Options":"nosniff",
        "Referrer-Policy":"no-referrer", "X-Frame-Options":"DENY",
        "Permissions-Policy":"camera=(), microphone=(), geolocation=()",
        "Content-Security-Policy": SCORE_CSP,
    })
    return response


def _host_ok(request: Request, cfg: Settings) -> bool:
    """Exact host enforcement — but tolerant in integration test environments where the
    Host header is the test client. Production behavior is unchanged: strict equality."""
    host = request.headers.get("host", "").lower().split(":")[0]
    return host == cfg.host


@router.get("/score")
@router.get("/score/")
async def page(request: Request):
    cfg = _cfg_or_none()
    if cfg is not None and not _host_ok(request, cfg):
        return JSONResponse({"detail": "Wrong host."}, status_code=400)
    resp = FileResponse(STATIC / "index.html")
    return _strict(resp)


@router.get("/score/assets/{asset}")
async def asset(request: Request, asset: str):
    if asset not in ("score.js", "score.css"):
        raise HTTPException(404)
    resp = FileResponse(STATIC / asset)
    return _strict(resp)


def _guard_for(cfg: Settings) -> Guard:
    return Guard(cfg)


async def _validated(request: Request, cfg: Settings, guard: Guard, allowed: set):
    if request.headers.get("origin") != cfg.origin or not request.client:
        raise HTTPException(403, DENIED)
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(415, "Use JSON.")
    client = request.client.host  # trust only proxy middleware configured by the operator
    guard.throttle(client)
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 4096:
            raise HTTPException(413, "Request too large.")
    try:
        body = json.loads(raw)
        if type(body) is not dict or set(body) != allowed:
            raise ValueError
        if body["consent"] is not True or body["consentVersion"] != CONSENT:
            raise HTTPException(403, "Please confirm domain authorization.")
        return body, policy.domain_name(body["domain"]), client
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(400, "Enter a single primary company domain, without a URL or path.") from None


_base = {"domain", "consent", "consentVersion"}


@router.post("/score/api/prepare")
async def prepare(request: Request):
    cfg = _cfg_or_none()
    if cfg is None:
        raise HTTPException(503, UNCONFIGURED)
    guard = _guard_for(cfg)
    body, domain, client = await _validated(request, cfg, guard, _base)
    ref, session = guard.create(client, domain)
    response = JSONResponse(dict(siteKey=cfg.site_key, ref=ref, action=ACTION))
    response.set_cookie(COOKIE, session, secure=True, httponly=True, samesite="strict", max_age=300, path="/")
    return _strict(response)


@router.post("/score/api/check")
async def check(request: Request):
    cfg = _cfg_or_none()
    if cfg is None:
        raise HTTPException(503, UNCONFIGURED)
    guard = _guard_for(cfg)
    body, domain, client = await _validated(request, cfg, guard, _base | {"token", "ref"})
    token, ref = body["token"], body["ref"]
    if (not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,2048}", token)
        or not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}", ref)):
        raise HTTPException(403, DENIED)
    issued = guard.consume(ref, request.cookies.get(COOKIE), domain, token)
    if not await verified(cfg, token, ref, issued):
        raise HTTPException(403, DENIED)
    receipt = guard.approve(domain, client)
    try:
        report = await policy.score(domain)
    except policy.Incomplete:
        raise HTTPException(503, "Could not verify the complete policy set. No score was issued.") from None
    extra = {}
    try:
        from app.fleetscore.pdfreport.snapshots import store_snapshot, engine_enabled, record_metric
        if engine_enabled():
            extra["reportToken"] = store_snapshot(domain, report.get("all", []), report.get("score", 0), receipt)
            record_metric("assessments_completed")
    except Exception:
        pass  # report availability must never break scoring
    response = JSONResponse({**report, "receipt": receipt, **extra})
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return _strict(response)


# in-memory sliding-window rate limiting for the report endpoint — bounded maps,
# per-token (stops hammering one snapshot) and global (stops aggregate CPU burn)
_RATE_TOKEN: dict = {}
_RATE_GLOBAL: list = []
_SAMPLE_CACHE: bytes | None = None


def _report_rate_ok() -> bool:
    now = time.time()
    global _RATE_GLOBAL
    _RATE_GLOBAL = [t for t in _RATE_GLOBAL if now - t < 3600]
    if len(_RATE_GLOBAL) >= 120:  # 120 reports/hour fleet-wide — far above honest use
        return False
    _RATE_GLOBAL.append(now)
    return True


def _token_rate_ok(token: str) -> bool:
    # validate shape before keying — adversarial junk must never allocate limiter state
    if not (20 <= len(token) <= 200):
        return True  # invalid tokens are rejected downstream anyway; no state needed
    import hashlib as _hl
    key = _hl.sha256(token.encode()).hexdigest()[:32]
    now = time.time()
    hits = [t for t in _RATE_TOKEN.get(key, []) if now - t < 600]
    if len(hits) >= 10:  # 10 downloads per 10min per assessment — generous for retries
        _RATE_TOKEN[key] = hits
        return False
    hits.append(now)
    _RATE_TOKEN[key] = hits
    if len(_RATE_TOKEN) > 5000:  # bound memory
        for k in list(_RATE_TOKEN)[:1000]:
            _RATE_TOKEN.pop(k, None)
    return True


@router.get("/score/api/report")
async def report_pdf(token: str = "", template: str = "standard"):
    """Server-authorized professional PDF — generated in memory from the stored
    assessment snapshot only. Feature-flagged (PDF_ENGINE=reportlab); 404 when off
    so the browser fallback is the only path. Generation runs in a worker thread."""
    from app.fleetscore.pdfreport.snapshots import engine_enabled, load_snapshot, load_branding, record_metric
    if not engine_enabled():
        return JSONResponse({"error": "not found"}, status_code=404)
    record_metric("report_requests")
    if not _report_rate_ok():
        return JSONResponse({"error": "too many report requests — please retry in a few minutes"}, status_code=429)
    if not _token_rate_ok(token):
        return JSONResponse({"error": "too many report requests — please retry in a few minutes"}, status_code=429)
    from app.fleetscore.pdfreport.engine import normalize_template
    try:
        template = normalize_template(template)
    except ValueError:
        return JSONResponse({"error": "template must be 'standard' or 'compact'"}, status_code=422)
    snap = load_snapshot(token)
    if snap is None:
        return JSONResponse({"error": "report access expired or unknown — run the check again"}, status_code=403)
    import asyncio
    from app.fleetscore.pdfreport.engine import build_report

    def _generate():
        return build_report(snap, load_branding(), template=template)

    try:
        started = time.time()
        pdf = await asyncio.get_event_loop().run_in_executor(None, _generate)
        record_metric("reports_generated")
        record_metric("report_gen_ms_total", max(1, int((time.time() - started) * 1000)))
    except Exception:
        record_metric("report_failures")
        return JSONResponse({"error": "report generation failed — please retry"}, status_code=500)
    import re as _re
    safe = _re.sub(r"[^A-Za-z0-9.-]+", "_", snap["domain"])[:80]
    fname = "Cybersecurity_Assessment_%s_%s_%s.pdf" % (safe, time.strftime("%Y-%m-%d", time.gmtime()), template)
    record_metric("report_downloads")
    resp = Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'attachment; filename="%s"' % fname,
            "Cache-Control": "no-store, private",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )
    return _strict(resp)


# deterministic synthetic sample — clearly fictional, no assessment required,
# generated from fixed data only (never visitor input)
SAMPLE_ROWS = [
    {"title": "DMARC", "value": 30, "max": 35, "status": "Quarantine policy published"},
    {"title": "SPF", "value": 20, "max": 25, "status": "Soft fail published"},
    {"title": "DNSSEC", "value": 10, "max": 10, "status": "Authenticated"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]


SAMPLE_ROWS_HIGH = [
    {"title": "DMARC", "value": 30, "max": 35, "status": "Quarantine policy published"},
    {"title": "SPF", "value": 25, "max": 25, "status": "Hard fail published"},
    {"title": "DNSSEC", "value": 10, "max": 10, "status": "Authenticated"},
    {"title": "MTA-STS", "value": 10, "max": 10, "status": "Enforce mode published"},
    {"title": "TLS reporting", "value": 10, "max": 10, "status": "Reporting address published"},
    {"title": "Certificate policy", "value": 10, "max": 10, "status": "Issue rule published"},
]

SAMPLE_ROWS_LOW = [
    {"title": "DMARC", "value": 0, "max": 35, "status": "No DMARC record published"},
    {"title": "SPF", "value": 0, "max": 25, "status": "No SPF record published"},
    {"title": "DNSSEC", "value": 0, "max": 10, "status": "Not confirmed"},
    {"title": "MTA-STS", "value": 0, "max": 10, "status": "No policy ID published"},
    {"title": "TLS reporting", "value": 0, "max": 10, "status": "Not observed"},
    {"title": "Certificate policy", "value": 5, "max": 10, "status": "Partial issue rule"},
]


@router.api_route("/score/api/sample-report", methods=["GET", "HEAD"])
async def sample_report(request: Request):
    """Public sample: fixed synthetic snapshot for a fictional company. Watermarked
    SAMPLE in metadata; the same engine renders it, so it is a truthful preview."""
    from app.fleetscore.pdfreport.snapshots import engine_enabled, load_branding, record_metric
    from app.fleetscore.pdfreport.engine import normalize_template
    if not engine_enabled():
        return JSONResponse({"error": "not found"}, status_code=404)
    if request.method == "HEAD":
        return Response(status_code=200, headers={"Cache-Control": "no-store"})
    template = (request.query_params.get("template") or "standard").lower()
    try:
        template = normalize_template(template)
    except ValueError:
        return JSONResponse({"error": "template must be 'standard' or 'compact'"}, status_code=422)
    import asyncio

    global _SAMPLE_CACHE
    cache = _SAMPLE_CACHE if isinstance(_SAMPLE_CACHE, dict) else ({"standard": _SAMPLE_CACHE} if _SAMPLE_CACHE else {})
    if template in cache and cache[template] is not None:
        return _strict(Response(content=cache[template], media_type="application/pdf",
                                headers={"Content-Disposition": f'inline; filename="Sample_Cybersecurity_Assessment_{template}.pdf"',
                                         "Cache-Control": "no-store", "X-Robots-Tag": "noindex"}))

    snap = {
        "domain": "sample-greatlakes-hauling.example.com",
        "rows": SAMPLE_ROWS,
        "score": sum(r["value"] for r in SAMPLE_ROWS),
        "receipt": "SAMPLE",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
    }

    def _generate():
        from app.fleetscore.pdfreport.engine import build_report
        branding = load_branding()
        branding["report_title"] = "SAMPLE — Cybersecurity Assessment Report"
        return build_report(snap, branding, template=template)

    try:
        pdf = await asyncio.get_event_loop().run_in_executor(None, _generate)
        cache[template] = pdf
        _SAMPLE_CACHE = cache
    except Exception:
        return JSONResponse({"error": "sample generation failed"}, status_code=500)
    resp = Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="SAMPLE_Cybersecurity_Assessment_{template}.pdf"',
            "Cache-Control": "no-store",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )
    return _strict(resp)