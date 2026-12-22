"""Mailbox-verification client: enrollment-time probing via the remote probe daemon.

Why: free pre-filters (syntax/MX/role) can't detect dead mailboxes on live domains —
the dominant remaining bounce source (~5% of fresh first-touches). The daemon performs
SMTP RCPT probing from a separate VPS so this server's IP reputation is never touched.

Semantics:
- results cache in email_verification (valid: 90d, invalid: permanent, catchall/unknown: 7d)
- catchall domains cache in domain_catchall and are ACCEPTED without per-mailbox verdicts
- fail-open: probe service down/slow/misconfigured never blocks enrollment
- invalid results feed the central suppression oracle so send-time never retries them
"""
import json
import sqlite3
import time
import urllib.request
from datetime import datetime, timedelta, timezone


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS email_verification(
        email TEXT PRIMARY KEY, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
        checked_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS domain_catchall(
        domain TEXT PRIMARY KEY, catchall INTEGER NOT NULL DEFAULT 0, checked_at TEXT NOT NULL)""")
    conn.commit()


def probe_enabled(conn) -> bool:
    try:
        from app.ses import get_setting
        return get_setting(conn, "probe_verification_enabled", "0") in ("1", "true", "yes", "on")
    except Exception:
        return False


def _probe_config(conn) -> tuple[str, str]:
    from app.ses import get_setting
    url = (get_setting(conn, "probe_service_url") or "").strip().rstrip("/")
    secret = (get_setting(conn, "probe_service_secret") or "").strip()
    return url, secret


def cached_verdict(conn, email: str) -> str | None:
    """Return cached status if fresh enough, else None."""
    try:
        row = conn.execute("SELECT status, checked_at FROM email_verification WHERE email=?", (email,)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    status, checked_at = row["status"], row["checked_at"]
    try:
        age = _utcnow() - datetime.strptime(checked_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except Exception:
        return None
    if status == "invalid":
        return status  # dead mailboxes almost never resurrect — permanent
    if status == "valid" and age < timedelta(days=90):
        return status
    if status in ("catchall", "unknown") and age < timedelta(days=7):
        return status
    return None


def domain_is_catchall(conn, domain: str) -> bool:
    try:
        row = conn.execute("SELECT catchall, checked_at FROM domain_catchall WHERE domain=?", (domain,)).fetchone()
        if row and row["catchall"]:
            try:
                age = _utcnow() - datetime.strptime(row["checked_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                return age < timedelta(days=30)
            except Exception:
                return True
    except Exception:
        pass
    return False


def call_probe_service(url: str, secret: str, domain: str, email: str, timeout: float = 12.0) -> dict:
    """Raw HTTP call — isolated for test monkeypatching."""
    payload = json.dumps({"secret": secret, "domain": domain, "email": email}).encode()
    req = urllib.request.Request(url + "/probe", data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def verify_email(conn, email: str) -> str:
    """One of valid/invalid/catchall/unknown/skipped. Never raises — fail-open by design."""
    email = (email or "").strip().lower()
    if "@" not in email:
        return "invalid"
    if not probe_enabled(conn):
        return "skipped"
    try:
        ensure_tables(conn)
    except Exception:
        pass
    cached = cached_verdict(conn, email)
    if cached:
        return cached
    domain = email.rsplit("@", 1)[-1]
    if domain_is_catchall(conn, domain):
        return "catchall"
    url, secret = _probe_config(conn)
    if not url or not secret:
        return "skipped"
    result: dict = {}
    try:
        result = call_probe_service(url, secret, domain, email)
        status = result.get("status", "unknown")
        if status not in ("valid", "invalid", "catchall", "unknown"):
            status = "unknown"
    except Exception:
        status = "unknown"
    try:
        now = _iso(_utcnow())
        conn.execute("INSERT OR REPLACE INTO email_verification(email,status,detail,checked_at) VALUES(?,?,?,?)",
                     (email, status, str(result.get("detail", ""))[:200], now))
        if status == "catchall":
            conn.execute("INSERT OR REPLACE INTO domain_catchall(domain,catchall,checked_at) VALUES(?,1,?)", (domain, now))
        conn.commit()
    except Exception:
        pass
    return status


def batch_verify(conn, emails: list[str], max_workers: int = 8) -> dict[str, str]:
    """Concurrent verification for enrollment batches. Cache hits short-circuit; only
    uncached, non-catchall emails hit the network. Fail-open per-email."""
    out: dict[str, str] = {}
    if not probe_enabled(conn):
        return {e: "skipped" for e in emails}
    try:
        ensure_tables(conn)
    except Exception:
        pass
    todo: list[str] = []
    for raw in emails:
        e = (raw or "").strip().lower()
        cached = cached_verdict(conn, e)
        if cached:
            out[e] = cached
        elif domain_is_catchall(conn, e.rsplit("@", 1)[-1] if "@" in e else ""):
            out[e] = "catchall"
        else:
            todo.append(e)
    if todo:
        url, secret = _probe_config(conn)
        if not url or not secret:
            for e in todo:
                out[e] = "skipped"
            return out
        from concurrent.futures import ThreadPoolExecutor

        def one(e: str) -> tuple[str, dict]:
            # network only — sqlite connections are not thread-safe, cache writes
            # happen serially in the main thread below
            try:
                return e, call_probe_service(url, secret, e.rsplit("@", 1)[-1], e)
            except Exception:
                return e, {"status": "unknown", "detail": "probe call failed"}

        results: dict[str, dict] = {}
        try:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                for e, result in pool.map(one, todo):
                    results[e] = result
        except Exception:
            pass
        now = _iso(_utcnow())
        for e in todo:
            result = results.get(e, {"status": "unknown", "detail": "probe call failed"})
            status = result.get("status", "unknown")
            if status not in ("valid", "invalid", "catchall", "unknown"):
                status = "unknown"
            out[e] = status
            try:
                conn.execute("INSERT OR REPLACE INTO email_verification(email,status,detail,checked_at) VALUES(?,?,?,?)",
                             (e, status, str(result.get("detail", ""))[:200], now))
                if status == "catchall":
                    conn.execute("INSERT OR REPLACE INTO domain_catchall(domain,catchall,checked_at) VALUES(?,1,?)",
                                 (e.rsplit("@", 1)[-1], now))
            except Exception:
                pass
        try:
            conn.commit()
        except Exception:
            pass
    return out
