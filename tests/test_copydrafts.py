"""Versioned copy-revision drafts — kit replacements land as pending-review drafts,
never overwrite live copy, idempotent re-import, program-key enforcement."""
import json
import sqlite3
import pytest


def _conn_with_content(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    import app.cyber2027 as c27
    c27.ensure_cyber2027_schema(conn)
    # seed one live record with operator copy that must survive import
    conn.execute(
        """INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (c27.PROGRAM_KEY, "C1A", "first_touch", "A", 0, json.dumps(["Live operator subject"]),
         "LIVE OPERATOR COPY — must never be overwritten.", "", "x", "2026-01-01T00:00:00"),
    )
    conn.commit()
    return conn, c27


def _draft_file(tmp_path):
    data = {
        "program_key": "freight_cybersecurity_2027_carriers_50_plus",
        "status": "review_only",
        "proposed_replacements": [
            {"id": "C1A", "body": "Proposed replacement body.", "subjects": ["new subject a", "new subject b"]},
            {"id": "NOPE_NO_LIVE_RECORD", "body": "x", "subjects": ["y"]},
            {"id": "BROKEN", "body": "", "subjects": []},
        ],
    }
    p = tmp_path / "draft.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return str(p)


def test_draft_loads_pending_never_touches_live(tmp_path):
    conn, c27 = _conn_with_content(tmp_path)
    from app.cyber2027_copydraft import load_drafts, list_drafts
    result = load_drafts(conn, _draft_file(tmp_path), c27.PROGRAM_KEY)
    assert result["ok"] is True
    assert [r["id"] for r in result["loaded"]] == ["C1A"]
    assert result["conflicts"] and result["conflicts"][0]["id"] == "NOPE_NO_LIVE_RECORD"
    assert result["skipped"] and result["skipped"][0]["id"] == "BROKEN"
    # live copy untouched
    live = conn.execute("SELECT body FROM cyber2027_content WHERE content_id='C1A'").fetchone()
    assert "LIVE OPERATOR COPY" in live["body"]
    # draft is pending with a review diff
    drafts = list_drafts(conn, c27.PROGRAM_KEY)
    assert len(drafts) == 1
    d = drafts[0]
    assert d["status"] == "pending_review"
    assert d["body"] == "Proposed replacement body."
    assert "-LIVE OPERATOR COPY" in d["diff"] and "+Proposed replacement body." in d["diff"]
    assert "Live operator subject" in d["diff"]


def test_draft_reimport_idempotent(tmp_path):
    conn, c27 = _conn_with_content(tmp_path)
    from app.cyber2027_copydraft import load_drafts, list_drafts
    load_drafts(conn, _draft_file(tmp_path), c27.PROGRAM_KEY)
    load_drafts(conn, _draft_file(tmp_path), c27.PROGRAM_KEY)
    assert len(list_drafts(conn, c27.PROGRAM_KEY)) == 1


def test_program_key_mismatch_refused(tmp_path):
    conn, c27 = _conn_with_content(tmp_path)
    from app.cyber2027_copydraft import load_drafts
    result = load_drafts(conn, _draft_file(tmp_path), "wrong_program_key")
    assert result["ok"] is False and "mismatch" in result["error"]
    assert conn.execute("SELECT count(*) c FROM cyber2027_content_draft").fetchone()["c"] == 0


def test_real_kit_draft_covers_expected_ids(tmp_path):
    """The actual kit draft file: all 7 spec-required records load against a seeded
    full manifest and produce review diffs."""
    conn, c27 = _conn_with_content(tmp_path)
    for cid in ("C1B", "C4B", "M03A", "M03B", "C1A_EVERGREEN", "SCORE"):
        conn.execute(
            "INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (c27.PROGRAM_KEY, cid, "monthly", "", 0, '["s"]', "live copy " + cid, "", "x", "2026-01-01T00:00:00"))
    conn.commit()
    from pathlib import Path
    from app.cyber2027_copydraft import load_drafts, list_drafts
    path = Path(__file__).resolve().parents[1] / "docs" / "fleetscore-copy-draft.json"
    result = load_drafts(conn, str(path), c27.PROGRAM_KEY)
    assert result["ok"] is True
    ids = sorted(r["id"] for r in result["loaded"])
    assert ids == ["C1A", "C1A_EVERGREEN", "C1B", "C4B", "M03A", "M03B", "SCORE"], ids
    assert not result["conflicts"]
    drafts = {d["content_id"]: d for d in list_drafts(conn, c27.PROGRAM_KEY)}
    # SCORE draft must not promise a reply-gated internal assessment
    assert "download a PDF without signing up" in drafts["SCORE"]["body"]
