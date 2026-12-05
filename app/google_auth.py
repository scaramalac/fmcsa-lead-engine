from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.parse
import urllib.request
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

router = APIRouter()

ALLOWED_DOMAIN = "truckprovider.com"
AUTH_BASE = "https://portal.truck-provider.com"


def auth_configured() -> bool:
    return bool(os.environ.get("GOOGLE_OAUTH_CLIENT_ID") and os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET"))


def _session_secret() -> bytes:
    return (os.environ.get("GOOGLE_SESSION_SECRET") or "insecure-dev-secret").encode()


def sign_session(email: str, expiry: int) -> str:
    payload = base64.urlsafe_b64encode(email.lower().encode()).decode().rstrip("=")
    body = f"{payload}|{expiry}"
    sig = hmac.new(_session_secret(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}|{sig}"


def valid_google_cookie(request: Request) -> bool:
    raw = request.cookies.get("fmcsa_google") or ""
    parts = raw.split("|")
    if len(parts) != 3:
        return False
    payload, expiry_s, sig = parts
    body = f"{payload}|{expiry_s}"
    expected = hmac.new(_session_secret(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return False
    try:
        if int(expiry_s) < int(time.time()):
            return False
        email = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode()
    except Exception:
        return False
    return email.lower().endswith("@" + ALLOWED_DOMAIN)


@router.get("/auth/login")
def auth_login():
    if not auth_configured():
        return HTMLResponse("Google sign-in is not configured on this server.", status_code=500)
    import secrets as _secrets
    state = _secrets.token_urlsafe(24)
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
    if hd != ALLOWED_DOMAIN or not email.endswith("@" + ALLOWED_DOMAIN) or claims.get("email_verified") is not True:
        return HTMLResponse(f"Access denied: {email or 'unknown'} is not a verified @{ALLOWED_DOMAIN} workspace account.", status_code=403)
    expiry = int(time.time()) + 30 * 24 * 3600
    response = RedirectResponse("/", status_code=302)
    response.set_cookie("fmcsa_google", sign_session(email, expiry), max_age=30 * 24 * 3600, httponly=True, samesite="lax", secure=True)
    return response


@router.get("/auth/logout")
def auth_logout():
    response = RedirectResponse("/auth/login", status_code=302)
    response.delete_cookie("fmcsa_google")
    response.delete_cookie("fmcsa_access")
    return response
