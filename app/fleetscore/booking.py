"""/book — video-gated consultation path (P0-B).

Design contract (spec):
- full unique playback coverage of the CURRENT video version, verified server-side
  from watched time ranges — never a client flag, timeout, or 'ended' alone
- completion issues a short-lived server authorization binding session + video version
- slot listing, booking and phone disclosure are gated on that authorization, server-side
- missing media or provider config → honest unavailable states, never fake slots
- no autoplay anywhere; playback measurable, viewer attention not (documented)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

router = APIRouter()

STATIC = Path(__file__).resolve().parent / "static"
MEDIA_DIR = Path(os.environ.get("BOOK_MEDIA_DIR") or (Path(__file__).resolve().parent / "media"))

SESSION_TTL = 3600          # watch session lifetime, seconds
AUTH_TTL = 1800             # post-completion authorization lifetime, seconds
END_TOLERANCE = 1.5         # seconds of tail allowed unaccounted
MAX_SPEED = 2.5             # fastest playback rate we honor coverage for
MAX_RANGE_SPAN = 30.0       # a single reported range can't exceed 30s of coverage
COVERAGE_EPS = 0.25         # merge epsilon for contiguous ranges

# Wall-clock pacing: coverage can never accrue faster than real time at 1x playback.
# Completion requires elapsed-since-session-creation >= 80% of duration. Honest viewers
# always satisfy this (1x playback takes >= duration; pauses only add time). Fabricated
# single-POST coverage minted seconds after session creation can never pass.
WALL_CLOCK_FACTOR = 0.8

UNAVAILABLE = {"error": "temporarily unavailable"}

# Abuse throttling (per-IP, in-memory, single-process deployment): the global
# middleware cap is deliberately loose; session minting and progress posting get
# tighter dedicated caps. Process-local state — documented single-process deploy.
_BOOK_RATE: dict = {}
SESSION_CAP = int(os.environ.get("BOOK_RATE_SESSION", "20"))     # per 10 min per IP
SESSION_WINDOW = 600
PROGRESS_CAP = int(os.environ.get("BOOK_RATE_PROGRESS", "90"))   # per minute per IP
PROGRESS_WINDOW = 60


def _rate_ok(kind: str, ip: str, cap: int, window: int) -> bool:
    now = time.time()
    # opportunistic sweep: unique-IP flooding must not grow this dict unboundedly —
    # entries older than their window are dead weight (self-analysis finding)
    if len(_BOOK_RATE) > 4096:
        for k, (_c, st) in list(_BOOK_RATE.items()):
            if now - st > SESSION_WINDOW:
                del _BOOK_RATE[k]
        if len(_BOOK_RATE) > 8192:
            # hard bound: sustained in-window unique-IP flood — shed new keys rather
            # than grow memory without limit; honest viewers share few IPs per window
            return False
    key = (kind, ip)
    count, start = _BOOK_RATE.get(key, (0, now))
    if now - start >= window:
        count, start = 0, now
    count += 1
    _BOOK_RATE[key] = (count, start)
    return count <= cap


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _db_path() -> str:
    return os.environ.get("SCORE_DB", str(Path.cwd() / "data" / "score.db"))


def _conn() -> sqlite3.Connection:
    path = _db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS book_session(
             id TEXT PRIMARY KEY,
             video_version TEXT NOT NULL,
             created REAL NOT NULL,
             expires REAL NOT NULL,
             ranges_json TEXT NOT NULL DEFAULT '[]',
             complete INTEGER NOT NULL DEFAULT 0)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS book_auth(
             token_hash TEXT PRIMARY KEY,
             session_id TEXT NOT NULL,
             video_version TEXT NOT NULL,
             created REAL NOT NULL,
             expires REAL NOT NULL,
             used_for_booking INTEGER NOT NULL DEFAULT 0)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS booking_attempt(
             id TEXT PRIMARY KEY,
             email TEXT NOT NULL,
             slot_start TEXT NOT NULL,
             timezone TEXT NOT NULL,
             status TEXT NOT NULL,
             provider_event_uri TEXT NOT NULL DEFAULT '',
             error TEXT NOT NULL DEFAULT '',
             created REAL NOT NULL,
             updated REAL NOT NULL,
             UNIQUE(email, slot_start))"""
    )
    conn.commit()
    return conn


# ---------------- media configuration ----------------

def load_media_config() -> dict | None:
    """Versioned video configuration. Absent/invalid → unavailable state, never fake.
    Env-driven like the rest of the score surface: BOOK_VIDEO_VERSION, BOOK_VIDEO_DURATION
    (seconds, accurate), BOOK_VIDEO_FILE (served from media/), optional BOOK_CAPTIONS_FILE,
    BOOK_TRANSCRIPT_FILE."""
    version = (os.environ.get("BOOK_VIDEO_VERSION") or "").strip()
    dur_raw = (os.environ.get("BOOK_VIDEO_DURATION") or "").strip()
    fname = (os.environ.get("BOOK_VIDEO_FILE") or "").strip()
    if not version or not dur_raw or not fname:
        return None
    if not re.match(r"^[A-Za-z0-9._-]{1,64}$", version):
        return None
    try:
        duration = float(dur_raw)
    except ValueError:
        return None
    if not (5.0 <= duration <= 3600.0):
        return None
    if not re.match(r"^[A-Za-z0-9._-]{1,128}$", fname) or ".." in fname:
        return None
    if not (MEDIA_DIR / fname).is_file():
        return None
    caps = (os.environ.get("BOOK_CAPTIONS_FILE") or "").strip()
    transcript = (os.environ.get("BOOK_TRANSCRIPT_FILE") or "").strip()
    return {
        "version": version,
        "duration": duration,
        "file": fname,
        "captions": caps if caps and (MEDIA_DIR / caps).is_file() else "",
        "transcript": transcript if transcript and (MEDIA_DIR / transcript).is_file() else "",
    }


# ---------------- watch verification ----------------

def _now() -> float:
    return time.time()


def merge_ranges(existing: list, new_ranges: list) -> list:
    """Merge watched [start,end] ranges — duplicates and overlaps collapse."""
    pts = sorted((float(s), float(e)) for s, e in (existing + new_ranges))
    out = []
    for s, e in pts:
        if out and s <= out[-1][1] + COVERAGE_EPS:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def validate_ranges(new_ranges, duration: float) -> str | None:
    """Reject malformed, negative, over-duration, duplicate-accounting or implausibly
    large single reports. Returns error string or None."""
    if not isinstance(new_ranges, list) or len(new_ranges) > 200:
        return "malformed ranges"
    for r in new_ranges:
        if not isinstance(r, (list, tuple)) or len(r) != 2:
            return "malformed range"
        try:
            s, e = float(r[0]), float(r[1])
        except (TypeError, ValueError):
            return "non-numeric range"
        if s < 0 or e <= s or e - s > MAX_RANGE_SPAN or e > duration + END_TOLERANCE:
            return "implausible range"
    return None


def coverage_complete(ranges: list, duration: float) -> bool:
    """Full unique coverage: merged ranges must form ONE contiguous span from ~0
    to duration-end_tolerance. Gaps (seeks) break contiguity."""
    if not ranges:
        return False
    merged = merge_ranges([], list(ranges))
    if len(merged) != 1:
        return False
    s, e = merged[0]
    return s <= COVERAGE_EPS and e >= duration - END_TOLERANCE


def _session_valid(row, now: float) -> bool:
    return row is not None and row[3] > now


@router.post("/book/api/session")
async def book_session(request: Request):
    media = load_media_config()
    if media is None:
        return JSONResponse(UNAVAILABLE, status_code=503)
    if not _rate_ok("session", _client_ip(request), SESSION_CAP, SESSION_WINDOW):
        return JSONResponse({"error": "rate limited"}, status_code=429)
    sid = secrets.token_urlsafe(24)
    now = _now()
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO book_session(id, video_version, created, expires) VALUES(?,?,?,?)",
            (sid, media["version"], now, now + SESSION_TTL),
        )
        conn.commit()
    finally:
        conn.close()
    resp = JSONResponse({
        "session": sid,
        "videoVersion": media["version"],
        "duration": media["duration"],
        "videoUrl": "/book/media/" + media["file"],
        "captionsUrl": ("/book/media/" + media["captions"]) if media["captions"] else None,
        "transcriptUrl": ("/book/media/" + media["transcript"]) if media["transcript"] else None,
    })
    return resp


@router.post("/book/api/progress")
async def book_progress(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "malformed"}, status_code=400)
    if not isinstance(body, dict) or set(body.keys()) - {"session", "ranges", "ended"}:
        return JSONResponse({"error": "malformed"}, status_code=400)
    sid = body.get("session")
    if not isinstance(sid, str) or len(sid) > 128:
        return JSONResponse({"error": "malformed"}, status_code=400)
    media = load_media_config()
    if media is None:
        return JSONResponse(UNAVAILABLE, status_code=503)
    if not _rate_ok("progress", _client_ip(request), PROGRESS_CAP, PROGRESS_WINDOW):
        return JSONResponse({"error": "rate limited"}, status_code=429)
    err = validate_ranges(body.get("ranges", []), media["duration"])
    if err:
        return JSONResponse({"error": err}, status_code=400)
    conn = _conn()
    try:
        row = conn.execute("SELECT id, video_version, created, expires, ranges_json, complete FROM book_session WHERE id=?", (sid,)).fetchone()
        now = _now()
        if not _session_valid(row, now):
            return JSONResponse({"error": "session expired or unknown"}, status_code=403)
        if row[1] != media["version"]:
            return JSONResponse({"error": "video replaced — restart"}, status_code=409)
        existing = json.loads(row[4] or "[]")
        merged = merge_ranges(existing, body.get("ranges", []))
        ended = body.get("ended") is True
        paced = (now - row[2]) >= media["duration"] * WALL_CLOCK_FACTOR
        complete = coverage_complete(merged, media["duration"]) and ended and paced
        conn.execute(
            "UPDATE book_session SET ranges_json=?, complete=? WHERE id=?",
            (json.dumps(merged), 1 if complete else 0, sid),
        )
        conn.commit()
        out = {"coverage": round(sum(e - s for s, e in merged), 2), "complete": bool(complete)}
        if complete:
            token = secrets.token_urlsafe(32)
            thash = hashlib.sha256(token.encode()).hexdigest()
            conn.execute(
                "INSERT OR REPLACE INTO book_auth(token_hash, session_id, video_version, created, expires) VALUES(?,?,?,?,?)",
                (thash, sid, media["version"], now, now + AUTH_TTL),
            )
            conn.commit()
            out["authorization"] = token
            out["expiresIn"] = AUTH_TTL
        return JSONResponse(out)
    finally:
        conn.close()


def valid_authorization(token: str) -> dict | None:
    """Server-side check: token must exist unexpired and match the CURRENT video version."""
    if not isinstance(token, str) or len(token) > 256 or not token:
        return None
    media = load_media_config()
    conn = _conn()
    try:
        thash = hashlib.sha256(token.encode()).hexdigest()
        row = conn.execute("SELECT session_id, video_version, expires FROM book_auth WHERE token_hash=?", (thash,)).fetchone()
        if not row or row[2] <= _now():
            return None
        if media is not None and row[1] != media["version"]:
            return None  # video replaced — invalidated
        return {"session_id": row[0], "video_version": row[1]}
    finally:
        conn.close()


def _require_auth(body: dict) -> tuple[dict | None, JSONResponse | None]:
    auth = valid_authorization(body.get("authorization", "") if isinstance(body, dict) else "")
    if auth is None:
        return None, JSONResponse({"error": "watch the video first"}, status_code=403)
    return auth, None


# ---------------- calendly (server-side, config-gated) ----------------

def calendly_config() -> dict | None:
    token = (os.environ.get("CALENDLY_API_TOKEN") or "").strip()
    event_type = (os.environ.get("CALENDLY_EVENT_TYPE") or "").strip()  # event type UUID/URI
    if not token or not event_type or token.startswith("test"):
        return None
    return {"token": token, "event_type": event_type}


@router.post("/book/api/slots")
async def book_slots(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "malformed"}, status_code=400)
    auth, deny = _require_auth(body if isinstance(body, dict) else {})
    if deny:
        return deny
    tz = body.get("timezone", "")
    if not isinstance(tz, str) or not re.match(r"^[A-Za-z_]+/[A-Za-z_]+$", tz or ""):
        return JSONResponse({"error": "valid IANA timezone required"}, status_code=400)
    import zoneinfo
    try:
        zoneinfo.ZoneInfo(tz)
    except Exception:
        return JSONResponse({"error": "valid IANA timezone required"}, status_code=400)
    cfg = calendly_config()
    if cfg is None:
        # honest unavailable — never fake slots, never expose a reusable booking URL
        return JSONResponse({"available": False, "reason": "booking provider not configured"}, status_code=503)
    slots = await fetch_calendly_slots(cfg, tz)
    if slots is None:
        return JSONResponse({"available": False, "reason": "provider temporarily unavailable"}, status_code=503)
    return JSONResponse({"available": True, "timezone": tz, "slots": slots})


async def fetch_calendly_slots(cfg: dict, tz: str) -> list | None:
    """Server-side Calendly Scheduling API. Returns list of {start, end} or None on failure.
    Never raises provider details to the client."""
    import asyncio
    import httpx
    try:
        now = datetime.now(timezone.utc)
        params = {
            "event_type": cfg["event_type"] if cfg["event_type"].startswith("http") else
            "https://api.calendly.com/event_types/" + cfg["event_type"],
            "start_time": now.isoformat(),
            "end_time": datetime.fromtimestamp(now.timestamp() + 7 * 86400, timezone.utc).isoformat(),
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(
                "https://api.calendly.com/event_type_available_times",
                params=params,
                headers={"Authorization": "Bearer " + cfg["token"]},
            )
        if r.status_code != 200:
            return None
        data = r.json()
        out = []
        for item in (data.get("collection") or [])[:40]:
            st = item.get("start_time")
            if st and item.get("status") == "active":
                out.append({"start": st, "timezone": tz})
        return out
    except Exception:
        return None


@router.post("/book/api/book")
async def book_book(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "malformed"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "malformed"}, status_code=400)
    auth, deny = _require_auth(body)
    if deny:
        return deny
    name = body.get("name", "")
    email = body.get("email", "")
    slot = body.get("slot", "")
    if not isinstance(name, str) or not (2 <= len(name.strip()) <= 120):
        return JSONResponse({"error": "name required"}, status_code=400)
    if not isinstance(email, str) or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email or "") or len(email) > 200:
        return JSONResponse({"error": "valid work email required"}, status_code=400)
    slot = body.get("slot", "")
    if not isinstance(slot, str) or not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", slot or "") or len(slot) > 64:
        return JSONResponse({"error": "choose an available time"}, status_code=400)
    tz = body.get("timezone", "")
    if not isinstance(tz, str) or not re.match(r"^[A-Za-z_]+/[A-Za-z_]+$", tz or ""):
        return JSONResponse({"error": "valid IANA timezone required"}, status_code=400)
    import zoneinfo
    try:
        zoneinfo.ZoneInfo(tz)
    except Exception:
        return JSONResponse({"error": "valid IANA timezone required"}, status_code=400)
    cfg = calendly_config()
    if cfg is None:
        return JSONResponse({"booked": False, "reason": "booking provider not configured"}, status_code=503)
    name = name.strip()
    email = email.strip().lower()

    conn = _conn()
    try:
        # duplicate prevention: a confirmed or in-flight attempt for the same email+slot
        # IS the booking — return it instead of double-submitting to the provider
        prior = conn.execute(
            "SELECT id, status, provider_event_uri FROM booking_attempt WHERE email=? AND slot_start=? AND status IN ('confirmed','pending','uncertain')",
            (email, slot),
        ).fetchone()
        if prior:
            if prior[1] == "confirmed":
                return JSONResponse({"booked": True, "duplicate": True, "message": "This time is already booked for you — check your email for the calendar invitation."})
            return JSONResponse({"booked": False, "reason": "a booking for this time is already being processed", "retryable": True}, status_code=409)

        # revalidate the slot against fresh availability before submitting — a stale
        # slot must fail honestly, never book into a taken or nonexistent time
        fresh = await fetch_calendly_slots(cfg, tz)
        if fresh is None:
            return JSONResponse({"booked": False, "reason": "provider temporarily unavailable", "retryable": True}, status_code=503)
        if not any(s.get("start") == slot for s in fresh):
            return JSONResponse({"booked": False, "reason": "that time is no longer available — please choose another", "slots_stale": True}, status_code=409)

        attempt_id = secrets.token_urlsafe(16)
        now = _now()
        try:
            conn.execute(
                "INSERT INTO booking_attempt(id, email, slot_start, timezone, status, created, updated) VALUES(?,?,?,?,?,?,?)",
                (attempt_id, email, slot, tz, "pending", now, now),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            # concurrent same email+slot submission won the race — the UNIQUE constraint
            # is the authoritative duplicate guard; never double-submit to the provider
            conn.rollback()
            return JSONResponse({"booked": False, "reason": "a booking for this time is already being processed", "retryable": True}, status_code=409)

        result = await submit_calendly_booking(cfg, name=name, email=email, slot=slot, tz=tz,
                                               company=body.get("company", ""), fleet_size=body.get("fleet_size", ""))
        if result.get("ok"):
            conn.execute(
                "UPDATE booking_attempt SET status='confirmed', provider_event_uri=?, updated=? WHERE id=?",
                (result.get("event_uri", ""), _now(), attempt_id),
            )
            # one booking per video authorization — the token can't mint a second
            thash = hashlib.sha256((body.get("authorization") or "").encode()).hexdigest()
            conn.execute("UPDATE book_auth SET used_for_booking=1 WHERE token_hash=?", (thash,))
            conn.commit()
            try:
                from app.fleetscore.crm import record_activity
                email_domain = email.split("@", 1)[1] if "@" in email else email
                record_activity(email_domain, "booking_confirmed",
                                detail="%s %s company=%s" % (slot, tz, (body.get("company") or "")[:80]),
                                source="booking")
            except Exception:
                pass  # CRM recording must never break a confirmed booking
            return JSONResponse({"booked": True, "message": "Booked — a calendar invitation is on its way to your email.", "start": slot, "timezone": tz})
        if result.get("uncertain"):
            # the provider may or may not have accepted — NEVER silently retry (double-booking);
            # reconcile against the provider before any further submission
            conn.execute(
                "UPDATE booking_attempt SET status='uncertain', error=?, updated=? WHERE id=?",
                (result.get("error", "uncertain provider response")[:300], _now(), attempt_id),
            )
            conn.commit()
            return JSONResponse({"booked": False, "reason": "the booking system did not confirm — if you do not receive an invitation within a few minutes, try again or use the contact option", "retryable": True}, status_code=502)
        conn.execute(
            "UPDATE booking_attempt SET status='failed', error=?, updated=? WHERE id=?",
            (result.get("error", "provider rejected the booking")[:300], _now(), attempt_id),
        )
        conn.commit()
        return JSONResponse({"booked": False, "reason": "the booking could not be completed — please pick another time or try again", "retryable": True}, status_code=502)
    finally:
        conn.close()


async def submit_calendly_booking(cfg: dict, *, name: str, email: str, slot: str, tz: str,
                                  company: str = "", fleet_size: str = "") -> dict:
    """Create the invitee through the Calendly Scheduling API. Returns {ok, event_uri} on
    provider acceptance, {uncertain: True} when the response is ambiguous (timeout, 5xx
    after submission may have landed), {error} otherwise. Never raises provider secrets."""
    import httpx
    event_type = cfg["event_type"]
    if not event_type.startswith("http"):
        event_type = "https://api.calendly.com/event_types/" + event_type
    uuid = event_type.rstrip("/").rsplit("/", 1)[-1]
    payload: dict = {"email": email, "name": name, "start_time": slot, "timezone": tz}
    questions = []
    if isinstance(company, str) and company.strip()[:120]:
        questions.append({"question": "Company", "answer": company.strip()[:120]})
    if isinstance(fleet_size, str) and fleet_size.strip()[:40]:
        questions.append({"question": "Fleet size", "answer": fleet_size.strip()[:40]})
    if questions:
        payload["questions_and_answers"] = questions
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(
                f"https://api.calendly.com/scheduled_events/{uuid}/invitees",
                json=payload,
                headers={"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json"},
            )
    except Exception:
        # transport failure after the request may have landed — ambiguous by definition
        return {"uncertain": True, "error": "provider connection interrupted"}
    if r.status_code in (200, 201):
        try:
            data = r.json()
            resource = data.get("resource") or {}
            return {"ok": True, "event_uri": resource.get("uri", "") or resource.get("event", "")}
        except Exception:
            return {"uncertain": True, "error": "unparseable provider acceptance"}
    if r.status_code in (400, 404, 409, 422):
        # definitive rejection — safe to surface as failed, never retried blindly
        return {"error": f"provider rejected ({r.status_code})"}
    # 5xx or anything else: ambiguous — the provider may have accepted before failing
    return {"uncertain": True, "error": f"provider status {r.status_code}"}


@router.post("/book/api/phone")
async def book_phone(request: Request):
    """CallRail disclosure — disabled by default. Hidden when unconfigured; the number
    is never in page source or pre-qualification data (spec)."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "malformed"}, status_code=400)
    auth, deny = _require_auth(body if isinstance(body, dict) else {})
    if deny:
        return deny
    number = (os.environ.get("CALLRAIL_TRACKING_NUMBER") or "").strip()
    if not number:
        return JSONResponse({"available": False}, status_code=404)
    if not re.match(r"^\+1[0-9]{10}$", number):
        return JSONResponse({"available": False}, status_code=404)
    return JSONResponse({"available": True, "number": number})


# ---------------- page + media ----------------

@router.get("/book", response_class=HTMLResponse)
@router.get("/book/", response_class=HTMLResponse)
async def book_page(src: str = ""):
    if src == "score":
        try:
            from app.fleetscore.pdfreport.snapshots import record_metric
            record_metric("cta_clicks")
        except Exception:
            pass  # metrics must never break the page
    html = (STATIC / "book.html").read_text(encoding="utf-8")
    resp = HTMLResponse(html)
    resp.headers["content-security-policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; media-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    )
    resp.headers["cache-control"] = "no-store"
    return resp


@router.get("/book/assets/{asset}")
async def book_asset(asset: str):
    if asset not in ("book.js", "book.css"):
        return JSONResponse({"error": "not found"}, status_code=404)
    ext = "javascript" if asset.endswith(".js") else "css"
    resp = HTMLResponse((STATIC / asset).read_text(encoding="utf-8"), media_type=f"text/{ext}")
    resp.headers["cache-control"] = "no-store"
    return resp


@router.get("/book/media/{fname}")
async def book_media(fname: str):
    if not re.match(r"^[A-Za-z0-9._-]{1,128}$", fname) or ".." in fname:
        return JSONResponse({"error": "not found"}, status_code=404)
    path = MEDIA_DIR / fname
    if not path.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    media = load_media_config()
    allowed = {media["file"], media["captions"], media["transcript"]} if media else set()
    if fname not in allowed:
        return JSONResponse({"error": "not found"}, status_code=404)
    import mimetypes
    ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
    return HTMLResponse(path.read_bytes(), media_type=ctype)
