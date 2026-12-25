"""P17 foundation: workspace-scoped contact tags — segmentation primitive.

Tags attach to email addresses within a workspace. Additive and failure-safe;
nothing in the sending path depends on tags yet, so this can land independently.
"""
import sqlite3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS contact_tags(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workspace_id INTEGER NOT NULL,
  email TEXT NOT NULL,
  tag TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(workspace_id, email, tag)
)
"""


def ensure_tags_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tags_ws_email ON contact_tags(workspace_id, email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tags_ws_tag ON contact_tags(workspace_id, tag)")
    conn.commit()


def _norm_tag(tag: str) -> str:
    import re
    t = (tag or "").strip().lower().replace(" ", "-")
    t = "".join(ch for ch in t if ch.isalnum() or ch in "-_")
    return re.sub(r"-+", "-", t).strip("-")[:60]


def add_tag(conn, workspace_id: int, email: str, tag: str) -> str:
    t = _norm_tag(tag)
    e = (email or "").strip().lower()
    if not t or not e or "@" not in e:
        raise ValueError("invalid tag or email")
    ensure_tags_schema(conn)
    conn.execute(
        "INSERT OR IGNORE INTO contact_tags(workspace_id, email, tag) VALUES(?,?,?)",
        (workspace_id, e, t),
    )
    conn.commit()
    return t


def remove_tag(conn, workspace_id: int, email: str, tag: str) -> None:
    ensure_tags_schema(conn)
    conn.execute(
        "DELETE FROM contact_tags WHERE workspace_id=? AND email=? AND tag=?",
        (workspace_id, (email or "").strip().lower(), _norm_tag(tag)),
    )
    conn.commit()


def tags_for_email(conn, workspace_id: int, email: str) -> list[str]:
    ensure_tags_schema(conn)
    rows = conn.execute(
        "SELECT tag FROM contact_tags WHERE workspace_id=? AND email=? ORDER BY tag",
        (workspace_id, (email or "").strip().lower()),
    ).fetchall()
    return [r[0] for r in rows]


def emails_with_tag(conn, workspace_id: int, tag: str, limit: int = 10000) -> list[str]:
    ensure_tags_schema(conn)
    rows = conn.execute(
        "SELECT email FROM contact_tags WHERE workspace_id=? AND tag=? ORDER BY email LIMIT ?",
        (workspace_id, _norm_tag(tag), limit),
    ).fetchall()
    return [r[0] for r in rows]


def tag_counts(conn, workspace_id: int) -> list[dict]:
    ensure_tags_schema(conn)
    rows = conn.execute(
        "SELECT tag, count(*) c, count(DISTINCT email) contacts FROM contact_tags WHERE workspace_id=? GROUP BY tag ORDER BY c DESC",
        (workspace_id,),
    ).fetchall()
    return [{"tag": r[0], "uses": r[1], "contacts": r[2]} for r in rows]
