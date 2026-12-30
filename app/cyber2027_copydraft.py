"""Versioned copy-revision drafts for the cyber program (P0-A spec section D/E).

The kit's copy-draft.json carries seven proposed replacements that remove promises of
an internal assessment, questionnaire or request-by-reply gate. These NEVER touch live
copy on import: they land in a draft table with a review diff, pending operator review.
Live application is a separate, explicit, approved step — not implemented here.

Rules enforced:
- never overwrite operator edits: drafts are inserted alongside live copy, never over it
- one active draft per content id per source revision; re-imports are idempotent
- the diff is computed at import time and stored with the draft for review
"""
from __future__ import annotations

import difflib
import json
import sqlite3
from datetime import datetime, timezone

DRAFT_SOURCE = "fleetscore-kit-v2"


def ensure_draft_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS cyber2027_content_draft(
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             program_key TEXT NOT NULL,
             content_id TEXT NOT NULL,
             source TEXT NOT NULL,
             subjects_json TEXT NOT NULL,
             body TEXT NOT NULL,
             status TEXT NOT NULL DEFAULT 'pending_review',
             diff_text TEXT NOT NULL DEFAULT '',
             created_at TEXT NOT NULL,
             UNIQUE(program_key, content_id, source))"""
    )
    conn.commit()


def _diff(old_subjects: list, old_body: str, new_subjects: list, new_body: str) -> str:
    lines = []
    if old_subjects != new_subjects:
        lines.append("subjects:")
        lines.append("  current: " + json.dumps(old_subjects, ensure_ascii=False))
        lines.append("  proposed: " + json.dumps(new_subjects, ensure_ascii=False))
    body_diff = list(difflib.unified_diff(
        (old_body or "").splitlines(), (new_body or "").splitlines(),
        fromfile="live", tofile="proposed", lineterm="",
    ))
    lines.extend(body_diff if body_diff else ["(body identical)"])
    return "\n".join(lines)


def load_drafts(conn: sqlite3.Connection, draft_path: str, program_key: str) -> dict:
    """Import proposed replacements as pending-review drafts. Idempotent per source.
    Returns per-id disposition for the review report."""
    ensure_draft_schema(conn)
    data = json.loads(open(draft_path, encoding="utf-8").read())
    if data.get("program_key") != program_key:
        return {"ok": False, "error": "program key mismatch — refusing to load"}
    if data.get("status") != "review_only":
        return {"ok": False, "error": "draft file is not marked review_only — refusing"}
    out = {"ok": True, "loaded": [], "skipped": [], "conflicts": []}
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for rec in data.get("proposed_replacements", []):
        cid = rec.get("id", "")
        body = rec.get("body", "")
        subjects = rec.get("subjects", [])
        if not cid or not body or not isinstance(subjects, list) or not subjects:
            out["skipped"].append({"id": cid, "reason": "incomplete record"})
            continue
        live = conn.execute(
            "SELECT subjects_json, body FROM cyber2027_content WHERE program_key=? AND content_id=?",
            (program_key, cid),
        ).fetchone()
        if not live:
            out["conflicts"].append({"id": cid, "reason": "no live record with this id — review required"})
            continue
        try:
            live_subjects = json.loads(live["subjects_json"] if isinstance(live, sqlite3.Row) else live[0])
        except Exception:
            live_subjects = []
        live_body = live["body"] if isinstance(live, sqlite3.Row) else live[1]
        diff = _diff(live_subjects, live_body, subjects, body)
        cur = conn.execute(
            """INSERT INTO cyber2027_content_draft(program_key, content_id, source, subjects_json, body, status, diff_text, created_at)
               VALUES(?,?,?,?,?,'pending_review',?,?)
               ON CONFLICT(program_key, content_id, source) DO UPDATE SET
                 subjects_json=excluded.subjects_json, body=excluded.body, diff_text=excluded.diff_text
               WHERE cyber2027_content_draft.status='pending_review'""",
            (program_key, cid, DRAFT_SOURCE, json.dumps(subjects, ensure_ascii=False), body, diff, ts),
        )
        out["loaded"].append({"id": cid, "subjects": len(subjects), "diff_lines": diff.count("\n") + 1})
    conn.commit()
    return out


def list_drafts(conn: sqlite3.Connection, program_key: str) -> list[dict]:
    ensure_draft_schema(conn)
    rows = conn.execute(
        "SELECT content_id, source, status, subjects_json, body, diff_text, created_at FROM cyber2027_content_draft WHERE program_key=? ORDER BY content_id",
        (program_key,),
    ).fetchall()
    out = []
    for r in rows:
        get = (lambda k: r[k]) if isinstance(r, sqlite3.Row) else None
        out.append({
            "content_id": r["content_id"], "source": r["source"], "status": r["status"],
            "subjects": json.loads(r["subjects_json"]), "body": r["body"],
            "diff": r["diff_text"], "created_at": r["created_at"],
        })
    return out
