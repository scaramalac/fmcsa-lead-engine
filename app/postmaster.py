"""Google Postmaster Tools: one-time OAuth consent (offline refresh token) + daily stats pull."""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

# host-only base: every call path below carries its own /v2 prefix. the old "/v1" suffix
# produced /v1/v2/domains — every postmaster call 404'd since the v2 migration.
API_BASE = "https://gmailpostmastertools.googleapis.com"
SCOPE = "https://www.googleapis.com/auth/postmaster.traffic.readonly https://www.googleapis.com/auth/postmaster.domain"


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
    # a fresh consent invalidates any cached dead-token probe verdict — otherwise the
    # panel keeps offering re-link for up to 6h after a successful re-consent
    # (production jan 2: stan re-consented, stale verdict kept the button showing).
    conn.execute("DELETE FROM settings WHERE key='postmaster_probe'")
    conn.commit()


def get_refresh_token(conn) -> str:
    from app.ses import dec_password
    row = conn.execute("SELECT value FROM settings WHERE key='postmaster_refresh_token'").fetchone()
    if not row:
        return ""
    return dec_password(row["value"] if not hasattr(row["value"], "strip") else row["value"])


def pull_daily(conn, fire_alert=None) -> dict:
    """Pull spam/auth/tls stats for every verified domain via postmaster api v2.
    Returns {'domains': n, 'rows': m} or {'error': ...}."""
    ensure_table(conn)
    token_rt = get_refresh_token(conn)
    if not token_rt:
        return {"skipped": "no postmaster refresh token — consent not completed"}
    try:
        access = _access_token(token_rt)
    except Exception as exc:
        if fire_alert:
            try:
                from app.ses import ses_settings
                fire_alert(conn, ses_settings(conn), "postmaster_auth", "postmaster-auth", f"Postmaster token refresh failed: {str(exc)[:150]} — re-consent may be needed")
            except Exception:
                pass
        return {"error": f"token refresh failed: {str(exc)[:150]}"}
    try:
        domains = _api_get("/v2/domains", access).get("domains", [])
    except Exception as exc:
        return {"error": f"domains list failed: {str(exc)[:150]}"}
    from app.clock import now_iso
    from datetime import date as _date, timedelta as _td

    def _post(path: str, payload: dict) -> dict:
        data = json.dumps(payload).encode()
        req = urllib.request.Request(API_BASE + path, data=data, headers={"Authorization": "Bearer " + access, "Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode() or "{}")

    end_d = _date.today() - _td(days=1)  # postmaster data lags ~24-48h; yesterday is latest possible
    start_d = end_d - _td(days=6)
    def _ymd(d):
        return {"year": d.year, "month": d.month, "day": d.day}
    metric_defs = [
        {"name": "spam_rate", "baseMetric": {"standardMetric": "SPAM_RATE"}},
        {"name": "spf", "baseMetric": {"standardMetric": "AUTH_SUCCESS_RATE"}, "filter": 'auth_type="spf"'},
        {"name": "dkim", "baseMetric": {"standardMetric": "AUTH_SUCCESS_RATE"}, "filter": 'auth_type="dkim"'},
        {"name": "dmarc", "baseMetric": {"standardMetric": "AUTH_SUCCESS_RATE"}, "filter": 'auth_type="dmarc"'},
        {"name": "tls", "baseMetric": {"standardMetric": "TLS_ENCRYPTION_RATE"}, "filter": 'traffic_direction="outbound"'},
    ]
    rows_written = 0
    errors = []
    for d in domains:
        name = d.get("name", "")
        if not name:
            continue
        domain = name.split("/")[-1]
        per_date: dict[str, dict] = {}
        try:
            # v2 TimeQuery is a union type: dateRanges is an OBJECT wrapping a nested
            # dateRanges list (not a bare list) — the bare list 400s with
            # "Proto field is not repeating" (production-verified jan 2).
            result = _post(f"/v2/{name}/domainStats:query", {
                "metricDefinitions": metric_defs,
                "timeQuery": {"dateRanges": {"dateRanges": [{"start": _ymd(start_d), "end": _ymd(end_d)}]}},
                "aggregationGranularity": "DAILY",
                "pageSize": 200,
            })
        except Exception as exc:
            errors.append(f"{domain}: {str(exc)[:80]}")
            continue
        for stat in result.get("domainStats", []):
            dt = stat.get("date") or {}
            if isinstance(dt, dict):
                dstr = f"{dt.get('year'):04d}-{dt.get('month'):02d}-{dt.get('day'):02d}"
            else:
                dstr = str(dt)[:10]
            if len(dstr) < 10:
                continue
            rec = per_date.setdefault(dstr, {})
            metric = stat.get("metric", "")
            val = stat.get("value") or {}
            num = val.get("doubleValue", val.get("floatValue"))
            if metric == "spam_rate":
                rec["spam_rate"] = num
            elif metric in ("spf", "dkim", "dmarc"):
                rec[metric] = num
            elif metric == "tls":
                rec["encryption"] = num
        # deliverability verdict as reputation proxy (v2 has no reputation metric)
        verdict = ""
        try:
            comp = _api_get(f"/v2/{name}/getComplianceStatus", access)
            data = (comp.get("complianceData") or {})
            verdict = ((data.get("deliverabilityStatusVerdict") or {}).get("state") or "")
        except Exception:
            pass
        for dstr, rec in per_date.items():
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO postmaster_stats(domain,date,spam_rate,reputation,spf,dkim,dmarc,encryption,fetched_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (domain, dstr, rec.get("spam_rate"), verdict, rec.get("spf"), rec.get("dkim"), rec.get("dmarc"), rec.get("encryption"), now_iso()),
                )
                rows_written += 1
            except Exception:
                pass
    conn.commit()
    if fire_alert:
        try:
            from app.ses import ses_settings as _ses_settings
            # row access by index: this connection has no row_factory guarantee — the old
            # r["domain"] raised "tuple indices must be integers", silently killing every
            # daily pull at the final step (after the rows were already written).
            badrep = [r[0] for r in conn.execute(
                "SELECT domain, reputation FROM postmaster_stats WHERE reputation IN ('LOW','BAD','FAIL','FAILING') AND date >= date('now','-2 days') GROUP BY domain"
            ).fetchall()]
            if badrep:
                fire_alert(conn, _ses_settings(conn), "postmaster_reputation", "postmaster-rep", f"Postmaster reputation LOW/BAD: {', '.join(badrep)}")
        except Exception:
            pass
    out = {"domains": len(domains), "rows": rows_written}
    if errors:
        out["errors"] = errors[:4]
    return out


