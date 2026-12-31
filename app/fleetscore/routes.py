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
             "img-src 'self' data:; media-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")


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
    if asset not in ("score.js", "score.css", "landing.js"):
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
    try:
        from app.fleetscore.crm import record_activity
        record_activity(domain, "assessment_completed",
                        detail="score %s" % report.get("score", "?"), source="landing")
    except Exception:
        pass  # CRM recording must never break scoring
    response = JSONResponse({**report, "receipt": receipt, **extra})
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return _strict(response)


# ---------------- funnel analytics (P0 section 7) ----------------
# privacy boundaries by design: pseudonymous visitor ids only, allowlisted event names,
# campaign labels only in src — never domains, emails, report tokens or findings.

FUNNEL_EVENTS = frozenset({
    "page_view", "hero_cta_click", "sample_report_click", "calculator_interaction",
    "calculator_cta_click", "assessment_started", "assessment_completed",
    "pdf_downloaded", "pro_report_downloaded", "video_slot_click", "booking_cta_click",
    "threat_scenario_opened", "faq_opened",
})
_EVENT_RATE: dict = {}
EVENT_CAP = 120   # per minute per IP — generous for honest browsing, stops floods


def _funnel_db() -> sqlite3.Connection:
    path = os.environ.get("SCORE_DB", str(Path.cwd() / "data" / "score.db"))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS funnel_event(
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             ts REAL NOT NULL,
             event TEXT NOT NULL,
             visitor TEXT NOT NULL DEFAULT '',
             variant TEXT NOT NULL DEFAULT '',
             src TEXT NOT NULL DEFAULT '',
             meta TEXT NOT NULL DEFAULT '')"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS funnel_event_ts ON funnel_event(ts)")
    conn.execute("CREATE INDEX IF NOT EXISTS funnel_event_ev ON funnel_event(event, ts)")
    conn.commit()
    return conn


def record_funnel_event(event: str, visitor: str = "", variant: str = "", src: str = "", meta: str = "") -> None:
    try:
        conn = _funnel_db()
        conn.execute(
            "INSERT INTO funnel_event(ts, event, visitor, variant, src, meta) VALUES(?,?,?,?,?,?)",
            (time.time(), event, visitor[:64], variant[:32], src[:64], meta[:400]),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass  # analytics must never break the customer journey


@router.post("/score/api/event")
async def funnel_event_endpoint(request: Request):
    """Allowlisted funnel events. Strict shape validation — anything beyond the five
    declared keys is rejected outright, so client bugs or probes can never smuggle
    domains, emails or report content into analytics storage."""
    cfg = _cfg_or_none()
    if cfg is not None and not _host_ok(request, cfg):
        return JSONResponse({"detail": "Wrong host."}, status_code=400)
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    count, start = _EVENT_RATE.get(ip, (0, now))
    if now - start >= 60:
        count, start = 0, now
    count += 1
    if len(_EVENT_RATE) > 4096:
        for k, (_c, st) in list(_EVENT_RATE.items()):
            if now - st > 120:
                del _EVENT_RATE[k]
    _EVENT_RATE[ip] = (count, start)
    if count > EVENT_CAP:
        raise HTTPException(429, "slow down")
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "malformed")
    if not isinstance(body, dict) or set(body) - {"event", "visitor", "variant", "src", "meta"} or "event" not in body:
        raise HTTPException(400, "malformed")
    event = body["event"]
    if event not in FUNNEL_EVENTS:
        raise HTTPException(400, "unknown event")
    visitor = body.get("visitor", "")
    variant = body.get("variant", "")
    srcv = body.get("src", "")
    meta = body.get("meta", "")
    if not isinstance(visitor, str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,64}", visitor or ""):
        raise HTTPException(400, "malformed")
    if not isinstance(variant, str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,32}", variant or ""):
        raise HTTPException(400, "malformed")
    if not isinstance(srcv, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{0,64}", srcv or ""):
        raise HTTPException(400, "malformed")
    if not isinstance(meta, str) or len(meta) > 400 or any(ord(c) < 32 for c in meta if c not in "\t"):
        raise HTTPException(400, "malformed")
    # defense in depth: reject meta payloads carrying anything shaped like an email or domain
    if re.search(r"@|\b[a-z0-9-]+\.(com|net|org|io|us)\b", meta, re.I):
        raise HTTPException(400, "malformed")
    record_funnel_event(event, visitor, variant, srcv, meta)
    return _strict(JSONResponse({"ok": True}))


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
async def report_pdf(token: str = "", template: str = ""):
    """Server-authorized professional PDF — generated in memory from the stored
    assessment snapshot only. Feature-flagged (PDF_ENGINE=reportlab); 404 when off
    so the browser fallback is the only path. Generation runs in a worker thread."""
    from app.fleetscore.pdfreport.snapshots import engine_enabled, load_snapshot, load_branding, record_metric
    from app.fleetscore.pdfreport.engine import build_report, normalize_template
    if not engine_enabled():
        return JSONResponse({"error": "not found"}, status_code=404)
    # precedence: explicit visitor choice > operator-saved setting > standard default
    if not template:
        template = (load_branding().get("template") or "standard")
    try:
        template = normalize_template(template)
    except ValueError:
        return JSONResponse({"error": "template must be one of: standard, compact"}, status_code=422)
    record_metric("report_requests")
    if not _report_rate_ok():
        return JSONResponse({"error": "too many report requests — please retry in a few minutes"}, status_code=429)
    if not _token_rate_ok(token):
        return JSONResponse({"error": "too many report requests — please retry in a few minutes"}, status_code=429)
    snap = load_snapshot(token)
    if snap is None:
        return JSONResponse({"error": "report access expired or unknown — run the check again"}, status_code=403)
    import asyncio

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
    fname = "Cybersecurity_Assessment_%s_%s.pdf" % (safe, time.strftime("%Y-%m-%d", time.gmtime()))
    record_metric("report_downloads")
    try:
        from app.fleetscore.crm import record_activity
        record_activity(snap["domain"], "pro_report_downloaded", source="report")
    except Exception:
        pass  # CRM recording must never break report delivery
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
async def sample_report(request: Request, template: str = "standard"):
    """Public sample: fixed synthetic snapshot for a fictional company. Watermarked
    SAMPLE in metadata; the same engine renders it, so it's a truthful preview."""
    from app.fleetscore.pdfreport.snapshots import engine_enabled, load_branding, record_metric
    from app.fleetscore.pdfreport.engine import build_report, normalize_template
    if not engine_enabled():
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        template = normalize_template(template)
    except ValueError:
        return JSONResponse({"error": "template must be one of: standard, compact"}, status_code=422)
    if request.method == "HEAD":
        return Response(status_code=200, headers={"Cache-Control": "no-store"})
    import asyncio

    global _SAMPLE_CACHE
    if not hasattr(sample_report, "_cache"):
        sample_report._cache = {}
    cached = sample_report._cache.get(template)
    if cached is not None:
        return _strict(Response(content=cached, media_type="application/pdf",
                                headers={"Content-Disposition": 'inline; filename="Sample_Cybersecurity_Assessment.pdf"',
                                         "Cache-Control": "no-store", "X-Robots-Tag": "noindex"}))


    snap = {
        "domain": "sample-greatlakes-hauling.example.com",
        "rows": SAMPLE_ROWS,
        "score": sum(r["value"] for r in SAMPLE_ROWS),
        "receipt": "SAMPLE",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
    }

    def _generate():
        branding = load_branding()
        branding["report_title"] = "SAMPLE - Cybersecurity Assessment Report"
        return build_report(snap, branding, template=template)


    try:
        pdf = await asyncio.get_event_loop().run_in_executor(None, _generate)
        sample_report._cache[template] = pdf
        _SAMPLE_CACHE = pdf
    except Exception:
        return JSONResponse({"error": "sample generation failed"}, status_code=500)
    resp = Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'inline; filename="SAMPLE_Cybersecurity_Assessment.pdf"',
            "Cache-Control": "no-store",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )
    return _strict(resp)


# ---------------- landing video slots (P0 section 5C/5I) ----------------
# operator-configured via env, mirroring the booking media pattern:
# SCORE_VIDEO_SLOTS — json object, e.g. {"fraud-awareness": {...}, "service-explainer": {...}}
# each: {"file": "x.mp4", "poster": "x.jpg", "captions": "x.vtt", "transcript": "x.txt", "duration": 45}
# absent/invalid config → slots stay honest empty-states; never fake playback.

def _video_slots_config() -> dict:
    raw = os.environ.get("SCORE_VIDEO_SLOTS", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {}
        out = {}
        for key, cfgv in data.items():
            if not isinstance(cfgv, dict) or not isinstance(cfgv.get("file"), str):
                continue
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", cfgv["file"]):
                continue  # path traversal impossible by construction
            entry = {"file": cfgv["file"]}
            for opt in ("poster", "captions", "transcript"):
                if isinstance(cfgv.get(opt), str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", cfgv[opt]):
                    entry[opt] = cfgv[opt]
            if isinstance(cfgv.get("duration"), (int, float)) and 0 < cfgv["duration"] < 3600:
                entry["duration"] = cfgv["duration"]
            out[re.sub(r"[^a-z0-9-]", "", key)[:40] or "slot"] = entry
        return out
    except Exception:
        return {}


_MEDIA_DIR = Path(os.environ.get("SCORE_MEDIA_DIR") or (Path(__file__).resolve().parent / "media"))


@router.get("/score/api/video-config")
async def video_config(request: Request):
    """Which slots have real media — the client upgrades only those slots to players."""
    cfg = _cfg_or_none()
    if cfg is not None and not _host_ok(request, cfg):
        return JSONResponse({"detail": "Wrong host."}, status_code=400)
    slots = {}
    for key, entry in _video_slots_config().items():
        if not (_MEDIA_DIR / entry["file"]).is_file():
            continue  # config pointing at missing media degrades to empty-state, honestly
        slots[key] = {k: v for k, v in entry.items() if k != "file"}
        slots[key]["url"] = "/score/api/media/" + entry["file"]
        if entry.get("captions"):
            slots[key]["captionsUrl"] = "/score/api/media/" + entry["captions"]
        if entry.get("transcript"):
            slots[key]["transcriptUrl"] = "/score/api/media/" + entry["transcript"]
        if entry.get("poster"):
            slots[key]["posterUrl"] = "/score/api/media/" + entry["poster"]
    return _strict(JSONResponse({"slots": slots}))


@router.get("/score/api/media/{name}")
async def video_media(request: Request, name: str):
    """Serve configured media only — the allowlist is the operator config itself,
    so this endpoint can never be coerced into serving arbitrary files."""
    cfg = _cfg_or_none()
    if cfg is not None and not _host_ok(request, cfg):
        return JSONResponse({"detail": "Wrong host."}, status_code=400)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", name or ""):
        raise HTTPException(404)
    allowed = set()
    for entry in _video_slots_config().values():
        allowed.add(entry["file"])
        for opt in ("poster", "captions", "transcript"):
            if entry.get(opt):
                allowed.add(entry[opt])
    if name not in allowed:
        raise HTTPException(404)
    path = _MEDIA_DIR / name
    if not path.is_file():
        raise HTTPException(404)
    suffix = path.suffix.lower()
    types = {".mp4": "video/mp4", ".webm": "video/webm", ".vtt": "text/vtt",
             ".txt": "text/plain; charset=utf-8", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".png": "image/png", ".webp": "image/webp"}
    if suffix not in types:
        raise HTTPException(404)
    resp = FileResponse(path, media_type=types[suffix])
    resp.headers.update({
        "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
        "Content-Security-Policy": SCORE_CSP,
    })
    return resp


# ---------------- testimonials (P0 5H) — approved-only public endpoint ----------------
# Spec: testimonials are NEVER manufactured. Records are operator-created drafts that
# only become publicly visible through an explicit approval action in the workspace.
# The public endpoint returns approved records only — nothing else can leak.

def _testimonial_table(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS testimonial(
             id TEXT PRIMARY KEY,
             quote TEXT NOT NULL,
             author TEXT NOT NULL,
             role TEXT NOT NULL DEFAULT '',
             company TEXT NOT NULL,
             status TEXT NOT NULL DEFAULT 'draft',   -- draft | approved | rejected
             created REAL NOT NULL,
             reviewed REAL,
             reviewed_by TEXT NOT NULL DEFAULT '')""")
    conn.commit()


@router.get("/score/api/testimonials")
async def public_testimonials(request: Request):
    cfg = _cfg_or_none()
    if cfg is not None and not _host_ok(request, cfg):
        return JSONResponse({"detail": "Wrong host."}, status_code=400)
    conn = sqlite3.connect(os.environ.get("SCORE_DB", str(Path.cwd() / "data" / "score.db")))
    conn.row_factory = sqlite3.Row
    try:
        _testimonial_table(conn)
        rows = conn.execute(
            "SELECT quote, author, role, company FROM testimonial WHERE status='approved' ORDER BY reviewed DESC LIMIT 12"
        ).fetchall()
        return _strict(JSONResponse({"testimonials": [dict(r) for r in rows]}))
    finally:
        conn.close()


# ---------------- content management (P0 section 12) — published-only public endpoint ----------------
# Content records carry editable copy. The public endpoint serves ONLY published
# content; absent keys fall back to the HTML/JS embedded defaults, so the page can
# never render blank or half-edited. Drafts are workspace-internal until published.

def _content_table(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS content_record(
             key TEXT PRIMARY KEY,
             draft TEXT NOT NULL DEFAULT '',
             published TEXT NOT NULL DEFAULT '',
             version INTEGER NOT NULL DEFAULT 0,          -- increments per publish
             updated_by TEXT NOT NULL DEFAULT '',
             updated REAL NOT NULL DEFAULT 0,
             published_at REAL NOT NULL DEFAULT 0)""")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS content_version(
             key TEXT NOT NULL,
             version INTEGER NOT NULL,
             text TEXT NOT NULL,
             published_by TEXT NOT NULL DEFAULT '',
             published_at REAL NOT NULL,
             PRIMARY KEY(key, version))""")
    conn.commit()


# keys the public surface is allowed to expose — the allowlist is the contract,
# so operator mistakes can never leak internal records onto the public page
PUBLIC_CONTENT_KEYS = frozenset({
    "hero.A.headline", "hero.A.sub", "hero.B.headline", "hero.B.sub",
    "hero.C.headline", "hero.C.sub",
    "calc.headline", "threats.headline", "score.headline",
    "proof.headline", "services.headline", "faq.headline",
})


@router.get("/score/api/content")
async def public_content(request: Request):
    cfg = _cfg_or_none()
    if cfg is not None and not _host_ok(request, cfg):
        return JSONResponse({"detail": "Wrong host."}, status_code=400)
    conn = sqlite3.connect(os.environ.get("SCORE_DB", str(Path.cwd() / "data" / "score.db")))
    conn.row_factory = sqlite3.Row
    try:
        _content_table(conn)
        rows = conn.execute(
            "SELECT key, published FROM content_record WHERE published != ''").fetchall()
        out = {r["key"]: r["published"] for r in rows if r["key"] in PUBLIC_CONTENT_KEYS}
        resp = JSONResponse({"content": out})
        resp.headers["Cache-Control"] = "public, max-age=60"
        return _strict(resp)
    finally:
        conn.close()
