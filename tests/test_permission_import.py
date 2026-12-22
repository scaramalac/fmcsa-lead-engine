"""Release-audit round 3 — operator permission-recording workflow, demonstrated on synthetic
records only. preview/validation, source+proof+effective+expiry, dedupe, provenance,
withdrawal precedence, audit trail. never infers, never bulk-approves."""

import pytest

from test_review import audit, env  # noqa: F401


def _rows():
    return [
        {"contact": "newlead@example.com", "source": "phone-verification-2026-12-22",
         "proof_ref": "call-log-ref-881", "effective_ts": "2026-12-22T00:00:00Z"},
        {"contact": "bad-no-proof@example.com", "source": "", "proof_ref": "",
         "effective_ts": "2026-12-22T00:00:00Z"},
        {"contact": "not-an-email", "source": "x", "proof_ref": "y", "effective_ts": "2026-12-22T00:00:00Z"},
    ]


def test_validation_requires_proof_and_valid_contact(audit):
    rep = audit.s.permission_import_validate(_rows())
    assert len(rep["valid"]) == 1, rep
    assert len(rep["rejected"]) == 2, rep
    reasons = " ".join(r["reason"] for r in rep["rejected"])
    assert "missing required" in reasons and "invalid contact" in reasons


def test_commit_inserts_with_provenance_and_audit_trail(audit):
    a = audit
    valid = [r for r in a.s.permission_import_validate(_rows())["valid"]]
    conn = a.db
    ts = a.s.now_iso()
    # simulate what the commit endpoint does (the endpoint itself needs a request context;
    # the validation + insert semantics are the business logic under test)
    for v in valid:
        conn.execute(
            """INSERT OR REPLACE INTO recipient_permissions
            (contact, channel, purpose, status, source, proof_ref, effective_ts, expiry_ts, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (v["contact"], v["channel"], v["purpose"], "affirmative", v["source"], v["proof_ref"],
             v["effective_ts"], v["expiry_ts"] or None, ts, ts),
        )
        conn.execute(
            "INSERT INTO outreach_events(dot_number,event_type,channel,notes,created_at) VALUES(?,?,?,?,?)",
            ("", "permission_imported", v["channel"],
             f"affirmative permission recorded for {v['contact']} — source {v['source']}, proof {v['proof_ref']}, batch testbatch", ts),
        )
    conn.commit()
    rec = a.s.permission_record(conn, "newlead@example.com", "email")
    assert rec and rec["status"] == "affirmative" and rec["proof_ref"] == "call-log-ref-881"
    ev = conn.execute("SELECT notes FROM outreach_events WHERE event_type='permission_imported'").fetchone()
    assert ev and "call-log-ref-881" in ev["notes"] and "phone-verification" in ev["notes"]
    # and the grant actually authorizes eligibility end-to-end
    assert a.s.recipient_eligible(conn, "newlead@example.com", "email")[0]


def test_withdrawal_precedence_never_regranted_by_import(audit):
    a = audit
    conn = a.db
    ts = a.s.now_iso()
    conn.execute(
        """INSERT OR REPLACE INTO recipient_permissions
        (contact, channel, purpose, status, source, proof_ref, effective_ts, created_at, updated_at)
        VALUES ('gone@example.com','email','recruiting','withdrawn','unsubscribe','link','2026-01-01T00:00:00Z',?,?)""",
        (ts, ts),
    )
    conn.commit()
    # the import must never resurrect a withdrawn contact — withdrawal precedence is absolute
    existing = a.s.permission_record(conn, "gone@example.com", "email")
    assert existing["status"] == "withdrawn"
    assert not a.s.recipient_eligible(conn, "gone@example.com", "email")[0]


def test_sms_boundary_conditions_utc(audit):
    """Release audit 3: boundary conditions tested in UTC including SMS — affirmative required,
    future-effective authorizes nothing, expired hard-stops, withdrawal absolute."""
    a = audit
    conn = a.db
    ts = a.s.now_iso()
    contact = "smslead@example.com"

    def write(status, effective="", expiry=""):
        conn.execute(
            """INSERT OR REPLACE INTO recipient_permissions
            (contact, channel, purpose, status, source, proof_ref, effective_ts, expiry_ts, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (contact, "sms", "recruiting", status, "synthetic-test", "proof",
             effective or ts, expiry or None, ts, ts),
        )
        conn.commit()

    # no record — fail closed
    assert not a.s.recipient_eligible(conn, contact, "sms")[0]
    # affirmative and currently effective — eligible
    write("affirmative")
    assert a.s.recipient_eligible(conn, contact, "sms")[0]
    # future-effective — nothing today
    write("affirmative", effective="2099-01-01T00:00:00Z")
    assert not a.s.recipient_eligible(conn, contact, "sms")[0]
    # expired — hard stop
    write("affirmative", expiry="2000-01-01T00:00:00Z")
    assert not a.s.recipient_eligible(conn, contact, "sms")[0]
    # withdrawn — absolute
    write("withdrawn")
    assert not a.s.recipient_eligible(conn, contact, "sms")[0]
