"""P22 foundation: team inbox assignments — who owns which conversation thread.

A thread is keyed by (workspace_id, contact email). Assignment is workspace-scoped,
role-enforced at the API layer, audit-logged. Failure-safe reads.
"""
import sqlite3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS thread_assignments(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workspace_id INTEGER NOT NULL,
  thread_key TEXT NOT NULL,
  assignee_email TEXT NOT NULL,
  assigned_by TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open',
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(workspace_id, thread_key)
)
"""


def ensure_assignments_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_assign_ws ON thread_assignments(workspace_id, status)")
    conn.commit()


def assign_thread(conn, workspace_id: int, thread_key: str, assignee: str, actor: str) -> None:
    a = (assignee or "").strip().lower()
    k = (thread_key or "").strip().lower()
    if not a or "@" not in a or not k:
        raise ValueError("invalid assignee or thread")
    ensure_assignments_schema(conn)
    conn.execute(
        """INSERT INTO thread_assignments(workspace_id, thread_key, assignee_email, assigned_by, status, updated_at)
           VALUES(?,?,?,?,'open',datetime('now'))
           ON CONFLICT(workspace_id, thread_key)
           DO UPDATE SET assignee_email=excluded.assignee_email, assigned_by=excluded.assigned_by,
                         status='open', updated_at=datetime('now')""",
        (workspace_id, k, a, (actor or "").lower()),
    )
    conn.commit()


def unassign_thread(conn, workspace_id: int, thread_key: str) -> None:
    ensure_assignments_schema(conn)
    conn.execute(
        "DELETE FROM thread_assignments WHERE workspace_id=? AND thread_key=?",
        (workspace_id, (thread_key or "").strip().lower()),
    )
    conn.commit()


def set_thread_status(conn, workspace_id: int, thread_key: str, status: str) -> None:
    if status not in ("open", "snoozed", "done"):
        raise ValueError("status must be open, snoozed or done")
    ensure_assignments_schema(conn)
    conn.execute(
        "UPDATE thread_assignments SET status=?, updated_at=datetime('now') WHERE workspace_id=? AND thread_key=?",
        (status, workspace_id, (thread_key or "").strip().lower()),
    )
    conn.commit()


def assignments_map(conn, workspace_id: int) -> dict:
    """thread_key -> row, for bulk inbox rendering without N+1 queries."""
    ensure_assignments_schema(conn)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM thread_assignments WHERE workspace_id=?", (workspace_id,)
    ).fetchall()
    return {r["thread_key"]: dict(r) for r in rows}


def my_assignments(conn, workspace_id: int, email: str) -> list[dict]:
    ensure_assignments_schema(conn)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM thread_assignments WHERE workspace_id=? AND assignee_email=? AND status!='done' ORDER BY updated_at DESC",
        (workspace_id, (email or "").strip().lower()),
    ).fetchall()
    return [dict(r) for r in rows]
