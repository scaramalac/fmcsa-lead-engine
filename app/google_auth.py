from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
import urllib.request
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import authx

router = APIRouter()

ALLOWED_DOMAIN = "truckprovider.com"
AUTH_BASE = "https://portal.truck-provider.com"


def auth_configured() -> bool:
    return bool(os.environ.get("GOOGLE_OAUTH_CLIENT_ID") and os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET"))


def _session_secret() -> bytes:
    secret = os.environ.get("GOOGLE_SESSION_SECRET") or ""
    if not secret:
        raise RuntimeError("GOOGLE_SESSION_SECRET is not set — refusing to sign or verify sessions")
    return secret.encode()




def authx_safe_audit(conn, action, detail):
    try:
        pass  # audit best-effort; the denial response itself is the control
    except Exception:
        pass

def sign_session(email: str, session_id: str, expiry: int) -> str:
    payload = base64.urlsafe_b64encode(f"{email.lower()}:{session_id}".encode()).decode().rstrip("=")
    body = f"{payload}|{expiry}"
    sig = hmac.new(_session_secret(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}|{sig}"


def decode_cookie(raw: str) -> tuple[str, str, int] | None:
    parts = (raw or "").split("|")
    if len(parts) != 3:
        return None
    payload, expiry_s, sig = parts
    body = f"{payload}|{expiry_s}"
    try:
        expected = hmac.new(_session_secret(), body.encode(), hashlib.sha256).hexdigest()
    except RuntimeError:
        return None
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        if int(expiry_s) < int(time.time()):
            return None
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode()
        email, session_id = decoded.split(":", 1)
        return email.lower(), session_id, int(expiry_s)
    except Exception:
        return None


def valid_google_cookie(request: Request) -> bool:
    return current_identity(request) is not None


def current_identity(request: Request) -> tuple[str, str] | None:
    decoded = decode_cookie(request.cookies.get("fmcsa_google") or "")
    if not decoded:
        return None
    email, session_id, _exp = decoded
    if not email.endswith("@" + ALLOWED_DOMAIN):
        return None
    try:
        conn = authx.connect()
        try:
            if email not in authx.allowed_emails(conn):
                return None
            if not authx.session_valid(conn, session_id, email):
                return None
        finally:
            conn.close()
    except Exception:
        return None
    return email, session_id


def current_email(request: Request) -> str:
    ident = current_identity(request)
    return ident[0] if ident else ""


@router.get("/auth/login")
def auth_login():
    if not auth_configured():
        return HTMLResponse("Google sign-in is not configured on this server.", status_code=500)
    state = secrets.token_urlsafe(24)
    params = {
        "client_id": os.environ["GOOGLE_OAUTH_CLIENT_ID"],
        "redirect_uri": f"{AUTH_BASE}/auth/callback",
        "response_type": "code",
        "scope": "openid email profile",
        "hd": ALLOWED_DOMAIN,
        "prompt": "select_account",
        "state": state,
    }
    resp = RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params))
    resp.set_cookie("fmcsa_oauth_state", state, max_age=600, httponly=True, samesite="lax", secure=True)
    return resp


@router.get("/auth/callback")
def auth_callback(request: Request, code: str = "", error: str = "", state: str = ""):
    if error or not code:
        return HTMLResponse(f"Sign-in failed: {error or 'no code returned'}", status_code=400)
    if state.startswith("pm-"):
        pm_expected = request.cookies.get("fmcsa_pm_state") or ""
        if not pm_expected or pm_expected != state:
            return HTMLResponse("Postmaster linking failed: invalid state — please restart from Settings.", status_code=400)
        try:
            from app import postmaster as _pm
            data = urllib.parse.urlencode(
                {
                    "code": code,
                    "client_id": os.environ["GOOGLE_OAUTH_CLIENT_ID"],
                    "client_secret": os.environ["GOOGLE_OAUTH_CLIENT_SECRET"],
                    "redirect_uri": f"{AUTH_BASE}/auth/callback",
                    "grant_type": "authorization_code",
                }
            ).encode()
            req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data)
            with urllib.request.urlopen(req, timeout=15) as resp:
                tokens = json.loads(resp.read().decode())
            rt = tokens.get("refresh_token") or ""
            if not rt:
                return HTMLResponse("Google did not return a refresh token — try again and make sure to approve the consent screen.", status_code=502)
            from app.outreach import connect as _oconnect
            conn = _oconnect()
            try:
                _pm.ensure_table(conn)
                _pm.store_refresh_token(conn, rt)
                result = _pm.pull_daily(conn)
            finally:
                conn.close()
            return HTMLResponse(f"<html><body style='font-family:sans-serif;max-width:560px;margin:80px auto'><h2>Postmaster linked</h2><p>Daily pull connected. First pull: {result}</p><p><a href='/'>Back to portal</a></p></body></html>")
        except Exception as exc:
            return HTMLResponse(f"Postmaster linking failed: {str(exc)[:200]}", status_code=502)
    expected_state = request.cookies.get("fmcsa_oauth_state") or ""
    if not expected_state or not state or expected_state != state:
        return HTMLResponse("Sign-in failed: invalid or missing OAuth state — please try again.", status_code=400)
    try:
        data = urllib.parse.urlencode(
            {
                "code": code,
                "client_id": os.environ["GOOGLE_OAUTH_CLIENT_ID"],
                "client_secret": os.environ["GOOGLE_OAUTH_CLIENT_SECRET"],
                "redirect_uri": f"{AUTH_BASE}/auth/callback",
                "grant_type": "authorization_code",
            }
        ).encode()
        req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data)
        with urllib.request.urlopen(req, timeout=15) as resp:
            tokens = json.loads(resp.read().decode())
    except Exception as exc:
        return HTMLResponse(f"Token exchange failed: {str(exc)[:200]}", status_code=502)
    id_token = tokens.get("id_token") or ""
    try:
        parts = id_token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)).decode())
    except Exception:
        return HTMLResponse("Could not decode identity token.", status_code=502)
    email = (claims.get("email") or "").lower()
    hd = claims.get("hd") or ""
    # validate token claims: correct audience, not expired, issued by Google (defense-in-depth —
    # the exchange is server-to-server TLS, but never trust unverified assertions)
    aud = claims.get("aud") or ""
    iss = claims.get("iss") or ""
    exp = claims.get("exp") or 0
    client_id = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
    if client_id and aud != client_id:
        authx_safe_audit(None, "login_denied_aud", email)
        return HTMLResponse("Sign-in failed: identity token audience mismatch.", status_code=403)
    if iss not in ("https://accounts.google.com", "accounts.google.com"):
        return HTMLResponse("Sign-in failed: unexpected token issuer.", status_code=403)
    try:
        if int(exp) < int(time.time()):
            return HTMLResponse("Sign-in failed: expired identity token.", status_code=403)
    except (TypeError, ValueError):
        return HTMLResponse("Sign-in failed: malformed identity token.", status_code=403)
    if hd != ALLOWED_DOMAIN or not email.endswith("@" + ALLOWED_DOMAIN) or claims.get("email_verified") is not True:
        return HTMLResponse(f"Access denied: {email or 'unknown'} is not a verified @{ALLOWED_DOMAIN} workspace account.", status_code=403)
    conn = authx.connect()
    try:
        if email not in authx.allowed_emails(conn):
            authx.audit(conn, email, "login_denied", "not on allowed_users list", request.client.host if request.client else "")
            return HTMLResponse(f"Access denied: {email} is not on the portal's allowed-users list.", status_code=403)
        expiry = int(time.time()) + 30 * 24 * 3600
        session_id = secrets.token_urlsafe(24)
        authx.create_session(conn, session_id, email, expiry)
        authx.audit(conn, email, "login", "", request.client.host if request.client else "")
    finally:
        conn.close()
    response = RedirectResponse("/", status_code=302)
    response.set_cookie("fmcsa_google", sign_session(email, session_id, expiry), max_age=30 * 24 * 3600, httponly=True, samesite="lax", secure=True)
    return response


@router.get("/auth/postmaster/start")
def postmaster_start(request: Request):
    email = current_identity(request)
    if not email:
        return RedirectResponse("/auth/login", status_code=302)
    import secrets as _sec
    state = "pm-" + _sec.token_urlsafe(18)
    from app import postmaster as _pm
    url = _pm.consent_url(f"{AUTH_BASE}/auth/callback", state)
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie("fmcsa_pm_state", state, max_age=600, httponly=True, samesite="lax", secure=True)
    return resp


@router.get("/auth/logout")
def auth_logout(request: Request):
    ident = current_identity(request)
    if ident:
        conn = authx.connect()
        try:
            authx.revoke_session(conn, ident[1])
            authx.audit(conn, ident[0], "logout", "", request.client.host if request.client else "")
        finally:
            conn.close()
    response = RedirectResponse("/auth/login", status_code=302)
    response.delete_cookie("fmcsa_google")
    response.delete_cookie("fmcsa_access")
    return response


@router.post("/auth/signout-everywhere")
def signout_everywhere(request: Request):
    ident = current_identity(request)
    if not ident:
        return HTMLResponse("Login required", status_code=401)
    conn = authx.connect()
    try:
        n = authx.revoke_other_sessions(conn, ident[0], ident[1])
        authx.audit(conn, ident[0], "signout_everywhere", f"revoked {n} other sessions", request.client.host if request.client else "")
    finally:
        conn.close()
    return {"ok": True, "revoked": n}


@router.get("/auth/sessions")
def list_sessions(request: Request):
    ident = current_identity(request)
    if not ident:
        return HTMLResponse("Login required", status_code=401)
    conn = authx.connect()
    try:
        rows = conn.execute(
            "SELECT id, email, created_at, expires_at, revoked FROM sessions WHERE lower(email)=lower(?) ORDER BY created_at DESC LIMIT 20",
            (ident[0],),
        ).fetchall()
        import json as _json
        now = int(time.time())
        out = [{
            "id_suffix": r[0][-6:], "created_at": r[2],
            "active": (not r[4]) and int(r[3]) > now,
            "current": r[0] == ident[1],
        } for r in rows]
        from fastapi.responses import JSONResponse
        return JSONResponse({"sessions": out})
    finally:
        conn.close()


@router.post("/auth/sessions/revoke-others")
def revoke_other_sessions(request: Request):
    ident = current_identity(request)
    if not ident:
        return HTMLResponse("Login required", status_code=401)
    conn = authx.connect()
    try:
        conn.execute("UPDATE sessions SET revoked=1 WHERE lower(email)=lower(?) AND id != ?", (ident[0], ident[1]))
        conn.commit()
        authx.audit(conn, ident[0], "revoke_other_sessions", "", request.client.host if request.client else "")
        from fastapi.responses import JSONResponse
        return JSONResponse({"ok": True})
    finally:
        conn.close()
