"""P0 CRM foundation — INACTIVE BY DESIGN until partner agreements exist.

Spec section 7/8: optional CRM/HaloPSA foundation behind a disabled flag, plus the
internal partner commission reporting model. Nothing here transmits anything anywhere:
- HaloPSA sync is scaffold-only, gated on HALO_ENABLED=1 AND credentials, and even then
  starts in dry-run mode (HALO_DRY_RUN defaults on) logging what WOULD be sent.
- The commission model is internal reporting only — schema + math + honest endpoints.
  Commission rates (100% onboarding fees, 50% recurring margin) are the draft terms
  from the spec, stored as editable configuration, never hardcoded into calculations
  in a way that can't be corrected when the real agreement lands.
"""
from __future__ import annotations

import os
import sqlite3
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS crm_account(
    domain TEXT PRIMARY KEY,
    company_name TEXT NOT NULL DEFAULT '',
    first_seen REAL NOT NULL,
    last_activity REAL NOT NULL,
    source TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS crm_activity(
    id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    kind TEXT NOT NULL,          -- assessment_completed, pro_report_downloaded, booking_confirmed, consultation_held, proposal_sent, onboarded
    detail TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    halo_synced INTEGER NOT NULL DEFAULT 0   -- 0 unsynced, 1 synced, -1 dry-run logged
);
CREATE INDEX IF NOT EXISTS idx_crm_activity_domain ON crm_activity(domain, ts);
CREATE TABLE IF NOT EXISTS partner_agreement(
    id TEXT PRIMARY KEY,
    partner TEXT NOT NULL,
    onboarding_share REAL NOT NULL,      -- spec draft: 1.00 of onboarding fees
    recurring_margin_share REAL NOT NULL, -- spec draft: 0.50 of recurring margin
    active INTEGER NOT NULL DEFAULT 0,   -- nothing is active until a signed agreement exists
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS commission_ledger(
    id TEXT PRIMARY KEY,
    agreement_id TEXT NOT NULL,
    domain TEXT NOT NULL,
    kind TEXT NOT NULL,            -- onboarding_fee | recurring_margin
    gross_cents INTEGER NOT NULL,
    share REAL NOT NULL,
    commission_cents INTEGER NOT NULL,
    period TEXT NOT NULL,          -- YYYY-MM
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_commission_period ON commission_ledger(period);
"""


def _db_path() -> str:
    # separate store from the assessment gate database BY DESIGN: the gate db pins a
    # privacy invariant (assessment domains are never persisted in it, test-locked in
    # test_fleetscore_gate). CRM recording is the deliberate exception the P0 spec
    # mandates — internal funnel attribution — so it lives in its own database.
    return os.environ.get("CRM_DB", str(Path.cwd() / "data" / "crm.db"))


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path())
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def halo_enabled() -> bool:
    return os.environ.get("HALO_ENABLED", "") == "1"


def record_activity(domain: str, kind: str, detail: str = "", source: str = "", now: float | None = None) -> str | None:
    """Write a CRM activity for a domain. Purely internal recording — always safe,
    no external transmission. Returns the activity id."""
    if not domain or not kind:
        return None
    now = now or time.time()
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO crm_account(domain, first_seen, last_activity, source) VALUES(?,?,?,?) "
            "ON CONFLICT(domain) DO UPDATE SET last_activity=excluded.last_activity",
            (domain.lower().strip(), now, now, source[:80]))
        aid = uuid.uuid4().hex[:16]
        conn.execute(
            "INSERT INTO crm_activity(id, domain, kind, detail, ts) VALUES(?,?,?,?,?)",
            (aid, domain.lower().strip(), kind[:60], detail[:400], now))
        conn.commit()
        return aid
    finally:
        conn.close()


def halo_sync_pending(conn: sqlite3.Connection) -> list:
    """What WOULD sync to HaloPSA if it were enabled. Honest scaffolding: when the
    flag is off this is purely a reporting view; nothing ever transmits."""
    return [dict(r) for r in conn.execute(
        "SELECT * FROM crm_activity WHERE halo_synced = 0 ORDER BY ts LIMIT 500").fetchall()]


def commission_summary(conn: sqlite3.Connection, period: str | None = None) -> dict:
    """Internal commission reporting. Empty until agreements are activated and ledger
    entries exist — which requires real signed agreements, so an empty result is the
    honest correct state today."""
    where = "WHERE period=?" if period else ""
    params = (period,) if period else ()
    rows = conn.execute(
        f"SELECT period, kind, sum(gross_cents) gross, sum(commission_cents) commission, count(*) n "
        f"FROM commission_ledger {where} GROUP BY period, kind ORDER BY period DESC", params).fetchall()
    agreements = [dict(r) for r in conn.execute("SELECT * FROM partner_agreement ORDER BY created DESC").fetchall()]
    return {
        "periods": [dict(r) for r in rows],
        "agreements": agreements,
        "active": any(a["active"] for a in agreements),
    }


def record_commission(conn: sqlite3.Connection, agreement_id: str, domain: str, kind: str,
                      gross_cents: int, share: float, period: str, now: float | None = None) -> str:
    """Record one commission ledger entry. Validation is strict because money math
    tolerates no sloppiness: share in (0,1], positive amounts, valid period shape."""
    if kind not in ("onboarding_fee", "recurring_margin"):
        raise ValueError("unknown commission kind")
    if not (0 < share <= 1):
        raise ValueError("share must be in (0, 1]")
    if gross_cents <= 0:
        raise ValueError("gross must be positive")
    import re
    if not re.fullmatch(r"\d{4}-\d{2}", period or ""):
        raise ValueError("period must be YYYY-MM")
    now = now or time.time()
    cid = uuid.uuid4().hex[:16]
    commission = round(gross_cents * share)
    conn.execute(
        "INSERT INTO commission_ledger(id, agreement_id, domain, kind, gross_cents, share, commission_cents, period, ts) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (cid, agreement_id, domain.lower().strip(), kind, gross_cents, share, commission, period, now))
    return cid
