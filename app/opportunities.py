from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

# Opportunity pipeline — commercial deal stages (Option B, Stan-approved 2026-12-27).
# Deals are created ONLY by explicit human conversion (never auto-created from
# scanners, replies, or enrollment state). Distinct from lead operational status.

STAGES = [
    "open",
    "qualified",
    "proposal",
    "won",
    "lost",
]

_ORDER = ["open", "qualified", "proposal", "won"]
_ORDER_INDEX = {stage: i for i, stage in enumerate(_ORDER)}
_TERMINAL = {"won", "lost"}
_OPEN_STATES = {"open", "qualified", "proposal"}


def _parse_ts(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
    else:
        raise TypeError(f"unsupported timestamp type: {type(value)!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def valid_transition(from_stage: str, to_stage: str) -> bool:
    """Forward-only along open..won; any non-terminal may go to lost;
    terminal stages have no exits; same-stage is not a transition."""
    if from_stage == to_stage:
        return False
    if from_stage in _TERMINAL:
        return False
    if from_stage not in _ORDER_INDEX:
        return False
    if to_stage == "lost":
        return True
    if to_stage not in _ORDER_INDEX:
        return False
    return _ORDER_INDEX[to_stage] > _ORDER_INDEX[from_stage]


def ensure_opportunities_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS opportunities(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_id INTEGER NOT NULL,
            dot_number TEXT NOT NULL,
            reply_id INTEGER,
            stage TEXT NOT NULL DEFAULT 'open',
            value_cents INTEGER,
            owner_email TEXT,
            close_reason TEXT,
            notes TEXT,
            opened_at TEXT NOT NULL,
            closed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_opportunities_ws_stage ON opportunities(workspace_id, stage)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_opportunities_dot ON opportunities(dot_number)"
    )
    # hard guard against the TOCTOU race: at most one non-terminal deal per
    # carrier per workspace, enforced by the database itself
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_opportunities_one_open ON opportunities(workspace_id, dot_number) WHERE stage IN ('open','qualified','proposal')"
    )
    conn.commit()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_opportunity(
    conn: sqlite3.Connection,
    workspace_id: int,
    dot_number: str,
    owner_email: str,
    reply_id: int | None = None,
    value_cents: int | None = None,
    notes: str | None = None,
) -> int:
    """Create a deal. Raises ValueError if an open deal already exists for this
    dot_number in this workspace — one active deal per carrier per tenant."""
    ensure_opportunities_schema(conn)
    existing = conn.execute(
        "SELECT id FROM opportunities WHERE workspace_id=? AND dot_number=? AND stage IN ('open','qualified','proposal')",
        (workspace_id, dot_number),
    ).fetchone()
    if existing:
        raise ValueError(f"open opportunity already exists for {dot_number} (id {existing[0]})")
    ts = _now_iso()
    try:
        cur = conn.execute(
            """INSERT INTO opportunities(workspace_id, dot_number, reply_id, stage, value_cents,
               owner_email, notes, opened_at, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (workspace_id, dot_number, reply_id, "open", value_cents, owner_email, notes, ts, ts, ts),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        raise ValueError(f"open opportunity already exists for {dot_number}")
    return int(cur.lastrowid)


def transition_opportunity_db(
    conn: sqlite3.Connection,
    opportunity_id: int,
    to_stage: str,
    close_reason: str | None = None,
) -> dict[str, Any]:
    """Validated stage transition. Raises ValueError on invalid transition."""
    row = conn.execute("SELECT * FROM opportunities WHERE id=?", (opportunity_id,)).fetchone()
    if not row:
        raise ValueError(f"opportunity {opportunity_id} not found")
    row = dict(row)
    if not valid_transition(row["stage"], to_stage):
        raise ValueError(f"invalid transition {row['stage']} -> {to_stage}")
    ts = _now_iso()
    closed = to_stage in _TERMINAL
    conn.execute(
        """UPDATE opportunities SET stage=?, closed_at=?, close_reason=?, updated_at=? WHERE id=?""",
        (to_stage, ts if closed else None, close_reason if closed else None, ts, opportunity_id),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM opportunities WHERE id=?", (opportunity_id,)).fetchone())


def update_opportunity_fields(
    conn: sqlite3.Connection,
    opportunity_id: int,
    value_cents: int | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    conn.execute(
        "UPDATE opportunities SET value_cents=COALESCE(?, value_cents), notes=COALESCE(?, notes), updated_at=? WHERE id=?",
        (value_cents, notes, _now_iso(), opportunity_id),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM opportunities WHERE id=?", (opportunity_id,)).fetchone())


def list_opportunities(
    conn: sqlite3.Connection,
    workspace_id: int,
    stage: str | None = None,
) -> list[dict[str, Any]]:
    ensure_opportunities_schema(conn)
    if stage:
        rows = conn.execute(
            "SELECT * FROM opportunities WHERE workspace_id=? AND stage=? ORDER BY updated_at DESC",
            (workspace_id, stage),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM opportunities WHERE workspace_id=? ORDER BY updated_at DESC",
            (workspace_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def pipeline_summary(
    opps: list[dict[str, Any]] | None,
    now: datetime | str,
    stale_days: int = 14,
) -> dict[str, Any]:
    """Per-stage count/value totals plus stale count. Never uses wall clock."""
    now_dt = _parse_ts(now)
    if now_dt is None:
        raise ValueError("now is required")

    stages: dict[str, dict[str, Any]] = {
        stage: {"count": 0, "value_cents": 0} for stage in STAGES
    }
    stale_count = 0
    total_count = 0
    total_value = 0

    for opp in opps or []:
        stage = opp.get("stage", "open")
        if stage not in stages:
            stages[stage] = {"count": 0, "value_cents": 0}
        raw_value = opp.get("value_cents", 0)
        try:
            value = int(raw_value) if raw_value is not None else 0
        except (TypeError, ValueError):
            value = 0
        stages[stage]["count"] += 1
        stages[stage]["value_cents"] += value
        total_count += 1
        total_value += value

        updated_at = _parse_ts(opp.get("updated_at"))
        if updated_at is not None and now_dt - updated_at > timedelta(days=stale_days):
            stale_count += 1

    return {
        "stages": stages,
        "stale_count": stale_count,
        "total_count": total_count,
        "total_value_cents": total_value,
    }
