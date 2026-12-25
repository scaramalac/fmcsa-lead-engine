"""P15: append-only audit log — who changed what, when, in which workspace.

Additive and failure-safe: logging must never break the action it records.
"""
import json
import sqlite3
from datetime import datetime, timezone

_SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace_audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  actor_email TEXT NOT NULL DEFAULT '',
  workspace_id INTEGER,
  action TEXT NOT NULL,
  entity TEXT NOT NULL DEFAULT '',
  entity_id TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT ''
)
"""


def ensure_audit_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_ws_ts ON workspace_audit_log(workspace_id, ts)")
    conn.commit()


def log_audit(conn, actor_email: str, action: str, entity: str = "", entity_id="", workspace_id=None, detail=None) -> None:
    """Best-effort insert; never raises into the caller's business logic."""
    try:
        ensure_audit_schema(conn)
        conn.execute(
            "INSERT INTO workspace_audit_log(ts, actor_email, workspace_id, action, entity, entity_id, detail) VALUES(?,?,?,?,?,?,?)",
            (
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                (actor_email or "").lower(),
                workspace_id,
                action,
                entity,
                str(entity_id or ""),
                json.dumps(detail or {})[:2000],
            ),
        )
        conn.commit()
    except Exception:
        pass


def read_audit(conn, workspace_id=None, limit: int = 200) -> list[dict]:
    ensure_audit_schema(conn)
    conn.row_factory = sqlite3.Row
    if workspace_id:
        rows = conn.execute(
            "SELECT * FROM workspace_audit_log WHERE workspace_id=? ORDER BY id DESC LIMIT ?", (workspace_id, limit)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM workspace_audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
