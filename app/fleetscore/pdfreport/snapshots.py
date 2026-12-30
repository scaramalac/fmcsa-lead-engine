"""Server-authorized assessment snapshots — the only legitimate input to report
generation. Never trust client-supplied scores or findings.

Lifecycle: a successful /score/api/check stores the measured result server-side and
returns a single-use-optional report token. The report endpoint renders ONLY from
that stored snapshot. Tokens are short-lived (30 min), random, and never logged.
Generation happens in memory in a worker thread — never blocking the event loop,
never writing customer reports to disk.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path

SNAPSHOT_TTL = 1800  # 30 minutes — short-lived report access per spec


def _db_path() -> str:
    return os.environ.get("SCORE_DB", str(Path.cwd() / "data" / "score.db"))


def _conn() -> sqlite3.Connection:
    path = _db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS report_snapshot(
             token_hash TEXT PRIMARY KEY,
             domain TEXT NOT NULL,
             rows_json TEXT NOT NULL,
             score REAL NOT NULL,
             receipt TEXT NOT NULL,
             created REAL NOT NULL,
             expires REAL NOT NULL)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS report_metrics(
             day TEXT NOT NULL,
             metric TEXT NOT NULL,
             count INTEGER NOT NULL DEFAULT 0,
             PRIMARY KEY(day, metric))"""
    )
    conn.commit()
    return conn


def store_snapshot(domain: str, rows: list, score: float, receipt: str) -> str:
    """Persist the measured result; returns the report token (secret, URL-safe).
    Rows are validated and the score is recomputed authoritatively — a caller
    cannot store an inconsistent or inflated snapshot."""
    from app.fleetscore.pdfreport.models import validate_rows, score_from_rows
    rows = validate_rows(rows)
    score = score_from_rows(rows)
    token = secrets.token_urlsafe(32)
    now = time.time()
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO report_snapshot(token_hash, domain, rows_json, score, receipt, created, expires) VALUES(?,?,?,?,?,?,?)",
            (hashlib.sha256(token.encode()).hexdigest(), domain, json.dumps(rows), score, receipt, now, now + SNAPSHOT_TTL),
        )
        # opportunistic cleanup of expired snapshots — no permanent storage by default
        conn.execute("DELETE FROM report_snapshot WHERE expires < ?", (now,))
        conn.commit()
    finally:
        conn.close()
    return token


def load_snapshot(token: str) -> dict | None:
    """Resolve a report token to its stored snapshot. Expired/unknown → None.
    This is the entire authorization model: possession of the unguessable token,
    within TTL, bound to exactly one assessment."""
    if not isinstance(token, str) or not (20 <= len(token) <= 200):
        return None
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT domain, rows_json, score, receipt, created, expires FROM report_snapshot WHERE token_hash=?",
            (hashlib.sha256(token.encode()).hexdigest(),),
        ).fetchone()
        if not row or row[5] < time.time():
            return None
        return {
            "domain": row[0],
            "rows": json.loads(row[1]),
            "score": row[2],
            "receipt": row[3],
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(row[4])),
        }
    finally:
        conn.close()


def record_metric(metric: str, amount: int = 1) -> None:
    """Privacy-conscious aggregate counters — day bucket + metric name only.
    No domains, tokens, recipients or findings content."""
    day = time.strftime("%Y-%m-%d", time.gmtime())
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO report_metrics(day, metric, count) VALUES(?,?,?) "
            "ON CONFLICT(day, metric) DO UPDATE SET count = count + ?",
            (day, metric, int(amount), int(amount)),
        )
        conn.commit()
    except Exception:
        pass  # metrics must never break the report path
    finally:
        conn.close()


def engine_enabled() -> bool:
    """Feature flag: server-side ReportLab engine on/off. Browser PDF is the fallback."""
    return (os.environ.get("PDF_ENGINE") or "").strip().lower() == "reportlab"


def load_branding() -> dict:
    """Configurable neutral branding from environment settings — never hardcoded
    placeholder contacts. Anything unset is simply omitted from the report."""
    keys = {
        "PDF_BRAND_LINE": "brand_line",
        "PDF_REPORT_TITLE": "report_title",
        "PDF_ADVISOR_NAME": "advisor_name",
        "PDF_ADVISOR_TITLE": "advisor_title",
        "PDF_BOOKING_URL": "booking_url",
        "PDF_SCORE_URL": "score_url",
        "PDF_PHONE": "phone",
        "PDF_EMAIL": "email",
        "PDF_WEBSITE": "website",
        "PDF_DISCLAIMER": "disclaimer",
    }
    out = {}
    for env_key, brand_key in keys.items():
        val = (os.environ.get(env_key) or "").strip()
        if val:
            # validate URLs strictly — same rules as the CTA origin
            if brand_key.endswith("url") or brand_key in ("booking_url", "score_url", "website"):
                if not val.startswith("https://") or len(val) > 300 or "@" in val:
                    continue
            if len(val) > 500:
                continue
            out[brand_key] = val
    # operator-configured workspace settings take precedence over environment
    out.update(load_operator_settings())
    return out


def load_operator_settings() -> dict:
    """PDF Report Settings configured in the Cybersecurity workspace admin panel.
    Best-effort: any failure (missing DB, schema, permissions) yields no settings,
    never breaks report generation. Values were already validated at save time."""
    try:
        import json as _json
        import sqlite3 as _sql
        db = os.environ.get("APP_DB") or os.environ.get("OUTREACH_DB") or ""
        if not db or not os.path.exists(db):
            # conventional default alongside SCORE_DB deployment
            for cand in ("/home/ubuntu/fmcsa-lead-engine/outreach.db", "outreach.db",
                         os.path.join(os.path.dirname(os.environ.get("SCORE_DB", "")), "outreach.db")):
                if cand and os.path.exists(cand):
                    db = cand
                    break
        if not db or not os.path.exists(db):
            return {}
        conn = _sql.connect(db)
        try:
            # isolation fix: the report surface must use ONLY the cybersecurity workspace's
            # settings — merging every w% row bled other workspaces' branding in undefined
            # order (cross-tenant leak class). Resolve the workspace id by slug deterministically.
            wsid_row = conn.execute("SELECT id FROM workspaces WHERE slug='cybersecurity'").fetchone()
            if wsid_row is None:
                return {}
            rows = conn.execute("SELECT key, value FROM settings WHERE key=?",
                                ("pdf_report_settings_w%d" % wsid_row[0],)).fetchall()
        finally:
            conn.close()
        merged: dict = {}
        for _key, val in rows:
            try:
                merged.update(_json.loads(val))
            except Exception:
                continue
        allowed = {"brand_line", "report_title", "advisor_name", "advisor_title",
                   "booking_url", "score_url", "phone", "email", "website", "disclaimer",
                   "qr_enabled", "template"}
        out: dict = {}
        for k, v in merged.items():
            if k == "qr_enabled":
                if isinstance(v, bool):
                    out[k] = v  # strict: non-bool dropped, never passed through as string
            elif k == "template" and isinstance(v, str) and v.strip().lower() in ("standard", "compact"):
                out[k] = v.strip().lower()
            elif k in allowed and isinstance(v, str) and v.strip():
                out[k] = v
        return out
    except Exception:
        return {}
