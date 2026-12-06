"""Google Postmaster Tools: one-time OAuth consent (offline refresh token) + daily stats pull."""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

API_BASE = "https://gmailpostmastertools.googleapis.com/v1"
SCOPE = "https://www.googleapis.com/auth/postmaster.readonly"


def configured() -> bool:
    return bool(os.environ.get("GOOGLE_OAUTH_CLIENT_ID") and os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET"))


def consent_url(redirect_uri: str, state: str) -> str:
    params = {
        "client_id": os.environ.get("GOOGLE_OAUTH_CLIENT_ID", ""),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)


def exchange_code(code: str, redirect_uri: str) -> dict:
    data = urllib.parse.urlencode({
        "code": code,
        "client_id": os.environ["GOOGLE_OAUTH_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_OAUTH_CLIENT_SECRET"],
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def _access_token(refresh_token: str) -> str:
    data = urllib.parse.urlencode({
        "refresh_token": refresh_token,
        "client_id": os.environ["GOOGLE_OAUTH_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_OAUTH_CLIENT_SECRET"],
        "grant_type": "refresh_token",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode()).get("access_token") or ""


def _api_get(path: str, token: str) -> dict:
    req = urllib.request.Request(API_BASE + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode())


def ensure_table(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS postmaster_stats(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        domain TEXT NOT NULL, date TEXT NOT NULL,
        spam_rate REAL, reputation TEXT, spf REAL, dkim REAL, dmarc REAL, encryption REAL,
        fetched_at TEXT NOT NULL, UNIQUE(domain, date))""")
    conn.commit()


def store_refresh_token(conn, refresh_token: str) -> None:
    from app.ses import enc_password, now_iso
    conn.execute(
        "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('postmaster_refresh_token',?,?)",
        (enc_password(refresh_token), now_iso()),
    )
    conn.commit()


def get_refresh_token(conn) -> str:
    from app.ses import dec_password
    row = conn.execute("SELECT value FROM settings WHERE key='postmaster_refresh_token'").fetchone()
    if not row:
        return ""
    return dec_password(row["value"] if not hasattr(row["value"], "strip") else row["value"])


def pull_daily(conn, fire_alert=None) -> dict:
    """Pull spam rate + reputation for every verified domain. Returns {'domains': n, 'rows': m} or {'error': ...}."""
    ensure_table(conn)
    token_rt = get_refresh_token(conn)
    if not token_rt:
        return {"skipped": "no postmaster refresh token — consent not completed"}
    try:
        access = _access_token(token_rt)
    except Exception as exc:
        if fire_alert:
            try:
                fire_alert(conn, "postmaster_auth", "postmaster-auth", f"Postmaster token refresh failed: {str(exc)[:150]} — re-consent may be needed")
            except Exception:
                pass
        return {"error": f"token refresh failed: {str(exc)[:150]}"}
    try:
        domains = _api_get("/domains", access).get("domains", [])
    except Exception as exc:
        return {"error": f"domains list failed: {str(exc)[:150]}"}
    from app.clock import now_iso
    rows_written = 0
    for d in domains:
        name = d.get("name", "")
        if not name:
            continue
        domain = name.split("/")[-1]
        try:
            stats = _api_get(f"/{name}/trafficStats", access).get("trafficStats", [])
        except Exception:
            continue
        for s in stats:
            date = s.get("date", "")
            spam = s.get("spamRate")
            rep = s.get("domainReputation", "")
            def ratio(key):
                v = s.get(key)
                return v if isinstance(v, (int, float)) else None
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO postmaster_stats(domain,date,spam_rate,reputation,spf,dkim,dmarc,encryption,fetched_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (domain, date, spam if isinstance(spam, (int, float)) else None, rep,
                     ratio("spfSuccessRatio"), ratio("dkimSuccessRatio"), ratio("dmarcSuccessRatio"), ratio("inboundEncryptionRatio"), now_iso()),
                )
                rows_written += 1
            except Exception:
                pass
    conn.commit()
    if fire_alert:
        try:
            badrep = [r["domain"] for r in conn.execute(
                "SELECT domain, reputation FROM postmaster_stats WHERE reputation IN ('LOW','BAD') AND date >= date('now','-2 days') GROUP BY domain"
            ).fetchall()]
            if badrep:
                fire_alert(conn, "postmaster_reputation", "postmaster-rep", f"Postmaster reputation LOW/BAD: {', '.join(r[0] for r in badrep)}")
        except Exception:
            pass
    return {"domains": len(domains), "rows": rows_written}
