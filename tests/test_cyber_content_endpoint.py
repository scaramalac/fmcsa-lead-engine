"""OC-7 round 23: cyber2027 content endpoint + copy viewer data path proofs.

Pins ordering determinism, malformed-subjects failure mode (honest), empty/null
field round-trip, and auth/workspace denial. Synthetic only; no network.
"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import cyber2027 as c27


@pytest.fixture()
def env(tmp_path, monkeypatch):
    out = tmp_path / "outreach.db"
    monkeypatch.setenv("OUTREACH_DB_PATH", str(out))
    import app.google_auth as ga

    monkeypatch.setattr(ga, "current_email", lambda req: "stan@truckprovider.com")
    from app.main import app

    with TestClient(app):
        pass
    import app.workspaces as ws

    seed = sqlite3.connect(str(out))
    seed.row_factory = sqlite3.Row
    ws.ensure_workspace_schema(seed)
    ws.bootstrap_base_workspaces(seed, operator_email="stan@truckprovider.com")
    seed.execute(
        "INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(2, 'Cybersecurity', 'cybersecurity', '2026-12-27T00:00:00')"
    )
    seed.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(2, 'stan@truckprovider.com', 'owner', '2026-12-27T00:00:00')"
    )
    seed.execute(
        "INSERT OR IGNORE INTO workspaces(id, name, slug, created_at) VALUES(3, 'Other Workspace', 'other', '2026-12-27T00:00:00')"
    )
    seed.commit()
    seed.close()
    return TestClient(app), str(out)


def _seed_content(db_path, rows):
    """Insert raw content rows. Each row is a dict with content_id/kind/arm/step/subjects_json/body/internal_note."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    c27.ensure_cyber2027_schema(conn)
    for r in rows:
        conn.execute(
            """INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                c27.PROGRAM_KEY,
                r["content_id"],
                r["kind"],
                r.get("arm", "A"),
                r["step"],
                r["subjects_json"],
                r.get("body", "body"),
                "" if r.get("internal_note") is None else r.get("internal_note"),
                r.get("sha256", "sha"),
                r.get("created_at", "2026-12-28T00:00:00Z"),
            ),
        )
    conn.commit()
    conn.close()


def test_content_ordering_deterministic_by_kind_step_content_id_regardless_of_insertion_order(env):
    client, db = env
    # Insert deliberately out of order (by kind, then step, then content_id).
    # Expected sort: kind asc, step asc, content_id asc.
    _seed_content(
        db,
        [
            {"content_id": "N2A", "kind": "newsletter", "arm": "A", "step": 2, "subjects_json": '["n2"]'},
            {"content_id": "I1B", "kind": "intro", "arm": "B", "step": 1, "subjects_json": '["i1b"]'},
            {"content_id": "N1B", "kind": "newsletter", "arm": "B", "step": 1, "subjects_json": '["n1b"]'},
            {"content_id": "I2A", "kind": "intro", "arm": "A", "step": 2, "subjects_json": '["i2a"]'},
            {"content_id": "I1A", "kind": "intro", "arm": "A", "step": 1, "subjects_json": '["i1a"]'},
            {"content_id": "N1A", "kind": "newsletter", "arm": "A", "step": 1, "subjects_json": '["n1a"]'},
        ],
    )

    r1 = client.get("/api/cyber2027/content")
    assert r1.status_code == 200, r1.text[:300]
    recs1 = r1.json()["records"]
    got1 = [(x["kind"], x["step"], x["content_id"]) for x in recs1]
    assert got1 == [
        ("intro", 1, "I1A"),
        ("intro", 1, "I1B"),
        ("intro", 2, "I2A"),
        ("newsletter", 1, "N1A"),
        ("newsletter", 1, "N1B"),
        ("newsletter", 2, "N2A"),
    ]

    # Re-read to prove stability (no dependence on accidental dict/order state).
    r2 = client.get("/api/cyber2027/content")
    assert r2.status_code == 200
    got2 = [(x["kind"], x["step"], x["content_id"]) for x in r2.json()["records"]]
    assert got2 == got1


@pytest.mark.xfail(
    strict=True,
    reason="proven defect: content_endpoint does json.loads(subjects_json) with no guard; malformed JSON in one row raises and crashes the whole endpoint (500) instead of skipping/degrading that row",
)
def test_malformed_subjects_json_does_not_crash_endpoint_for_other_rows(env):
    client, db = env
    _seed_content(
        db,
        [
            {"content_id": "I1A", "kind": "intro", "arm": "A", "step": 1, "subjects_json": '["ok"]', "body": "good"},
            {"content_id": "I2A", "kind": "intro", "arm": "A", "step": 2, "subjects_json": "{NOT JSON", "body": "bad-subjects"},
            {"content_id": "N1A", "kind": "newsletter", "arm": "A", "step": 1, "subjects_json": '["also-ok"]', "body": "also-good"},
        ],
    )

    r = client.get("/api/cyber2027/content")
    # Desired contract: endpoint still returns 200 and the well-formed rows are present.
    assert r.status_code == 200, r.text[:300]
    recs = r.json()["records"]
    ids = [x["content_id"] for x in recs]
    assert "I1A" in ids
    assert "N1A" in ids


def test_empty_internal_note_and_empty_subjects_round_trip(env):
    """Schema enforces NOT NULL on internal_note/subjects_json (defaults ''/'[]'),
    so NULL storage is impossible; pin the actual round-trip contract for empty values
    and the endpoint's defensive fallback (subjects_json or "[]", internal_note or "")."""
    client, db = env
    _seed_content(
        db,
        [
            # empty subjects array (valid JSON) + empty-string internal_note
            {"content_id": "I1A", "kind": "intro", "arm": "A", "step": 1, "subjects_json": "[]", "internal_note": "", "body": "b1"},
            # empty-string subjects_json -> endpoint falls back to [] via or "[]"; empty-string internal_note -> ""
            {"content_id": "I2A", "kind": "intro", "arm": "A", "step": 2, "subjects_json": "", "internal_note": "", "body": "b2"},
            # non-empty note preserved; valid single-subject array
            {"content_id": "N1A", "kind": "newsletter", "arm": "A", "step": 1, "subjects_json": '["s"]', "internal_note": "keep me", "body": "b3"},
        ],
    )

    # Also prove schema-level NOT NULL is the real constraint (NULL not storable).
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            """INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (c27.PROGRAM_KEY, "NULLNOTE", "intro", "A", 9, "[]", "b", None, "sha", "2026-12-28T00:00:00Z"),
        )
        conn.commit()
        null_note_storable = True
    except Exception:
        null_note_storable = False
    try:
        conn.execute(
            """INSERT INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (c27.PROGRAM_KEY, "NULLSUBJ", "intro", "A", 9, None, "b", "", "sha", "2026-12-28T00:00:00Z"),
        )
        conn.commit()
        null_subjects_storable = True
    except Exception:
        null_subjects_storable = False
    conn.close()
    assert null_note_storable is False
    assert null_subjects_storable is False

    r = client.get("/api/cyber2027/content")
    assert r.status_code == 200, r.text[:300]
    by_id = {x["content_id"]: x for x in r.json()["records"]}

    assert by_id["I1A"]["subjects"] == []
    assert by_id["I1A"]["internal_note"] == ""

    assert by_id["I2A"]["subjects"] == []
    assert by_id["I2A"]["internal_note"] == ""

    assert by_id["N1A"]["subjects"] == ["s"]
    assert by_id["N1A"]["internal_note"] == "keep me"


def test_unauthenticated_access_denied(env, monkeypatch):
    client, _db = env
    import app.google_auth as ga

    monkeypatch.setattr(ga, "current_email", lambda req: None)
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 401
    assert "authentication required" in r.text.lower()


def test_wrong_workspace_membership_denied(env, monkeypatch):
    client, db = env
    import app.google_auth as ga

    # Authenticated user who is NOT a member of the cybersecurity workspace (ws 2).
    # Give them membership only in the other workspace.
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT OR REPLACE INTO workspace_memberships(workspace_id, user_email, role, created_at) VALUES(3, 'outsider@example.com', 'owner', '2026-12-27T00:00:00')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(ga, "current_email", lambda req: "outsider@example.com")
    r = client.get("/api/cyber2027/content")
    assert r.status_code == 403
    assert "required" in r.text.lower() or "forbidden" in r.text.lower()
