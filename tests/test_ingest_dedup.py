"""QWEN-070: lead ingestion dedup correctness proofs (synthetic, no network).

Pins ACTUAL ingest.py behavior:
- same dot_number re-ingested never duplicates the lead row (within-run seen-set + DB PK upsert)
- re-ingest UPDATES mutable fields per actual rules (INSERT OR REPLACE = full-row replace; new values win)
- dedup is atomic under concurrent ingestion (no unique-constraint crash paths)
- ingestion never resurrects suppressed/unsubscribed contacts into active sending
- malformed rows: missing dot rejected by ingest loop guard (no partial write);
  bad-email FORMAT is not validated by ingest (stored lowercased/stripped as-is) - pinned honestly
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import date

import ingest


def _row(dot="12345", email="owner@example.test", name="Acme", power_units="3", add_date="20260101", **extra):
    r = {
        "dot_number": dot,
        "email_address": email,
        "legal_name": name,
        "power_units": power_units,
        "add_date": add_date,
        "phone": "5551234567",
        "cell_phone": "",
        "company_officer_1": "Pat Owner",
        "phy_city": "Austin",
        "phy_state": "TX",
        "phy_zip": "78701",
        "phy_country": "US",
        "carrier_operation": "A",
        "classdef": "AUTHORIZED FOR HIRE",
        "truck_units": "2",
        "total_drivers": "2",
        "mcs150_date": "20260115",
        "dba_name": "",
        "phy_street": "1 Main",
        "docket1prefix": "MC",
        "docket1": "999999",
        "status_code": "A",
        "docket1_status_code": "A",
    }
    for k in ingest.CARGO_FIELDS:
        r.setdefault(k, "")
    r["crgo_genfreight"] = "X"
    r["crgo_cargoothr_desc"] = ""
    r.update(extra)
    return r


def _ingest_rows_like_run(rows, conn, today=None):
    """Mirror run_ingest's actual filter/write loop (no network/download)."""
    today = today or date(2026, 6, 1)
    seen: set[str] = set()
    batch: list[dict] = []
    rejected_missing_dot = 0
    for row in rows:
        dot = ingest.normalize_dot(row.get("dot_number"))
        if not dot or dot in seen:
            if not dot:
                rejected_missing_dot += 1
            continue
        power_units = ingest.int_or_none(row.get("power_units"))
        if power_units is None or power_units > 10:
            continue
        seen.add(dot)
        batch.append(ingest.prepare_lead(row, None, today))
    written = ingest.write_leads(conn, batch)
    return {"written": written, "batch": len(batch), "rejected_missing_dot": rejected_missing_dot}


def _mk_db(tmp_path, name="fmcsa.db"):
    db = tmp_path / name
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    ingest.create_schema(conn, reset=True)
    return db, conn


def test_same_dot_reingested_never_duplicates_row(tmp_path):
    db, conn = _mk_db(tmp_path)
    row_v1 = _row(dot="0012345", email="first@example.test", name="First Name")
    row_v2 = _row(dot="USDOT 12345", email="second@example.test", name="Second Name")  # same normalized dot

    # within-run: seen-set means first wins, no duplicate row
    res = _ingest_rows_like_run([row_v1, row_v2], conn)
    assert res["written"] == 1
    assert res["batch"] == 1
    rows = conn.execute("SELECT dot_number, legal_name, email_address FROM leads").fetchall()
    assert len(rows) == 1
    assert rows[0]["dot_number"] == "12345"
    assert rows[0]["legal_name"] == "First Name"
    assert rows[0]["email_address"] == "first@example.test"

    # across-run (re-ingest): INSERT OR REPLACE keeps one row, never duplicates
    res2 = _ingest_rows_like_run([row_v2], conn)
    assert res2["written"] == 1
    rows2 = conn.execute("SELECT dot_number FROM leads").fetchall()
    assert [r["dot_number"] for r in rows2] == ["12345"]
    conn.close()


def test_reingest_updates_mutable_fields_full_row_replace(tmp_path):
    """Actual rule: write_leads uses INSERT OR REPLACE over ALL columns => new values win."""
    db, conn = _mk_db(tmp_path)
    v1 = _row(
        dot="777",
        email="old@example.test",
        name="Old Legal",
        phone="1111111111",
        cell_phone="",
        company_officer_1="Old Officer",
        phy_city="Dallas",
        phy_state="TX",
        phy_zip="75001",
        carrier_operation="A",
        status_code="A",
        docket1_status_code="A",
        power_units="2",
        truck_units="1",
        total_drivers="1",
        mcs150_date="20250101",
        add_date="20250101",
    )
    _ingest_rows_like_run([v1], conn, today=date(2026, 6, 1))
    before = conn.execute("SELECT * FROM leads WHERE dot_number='777'").fetchone()
    assert before["legal_name"] == "Old Legal"
    assert before["email_address"] == "old@example.test"
    assert before["phone"] == "1111111111"
    assert before["phy_city"] == "Dallas"
    assert before["usdot_status"] == "Active"
    assert before["contact_score"] == 3  # email(2) + phone(1) + no cell(0)

    v2 = _row(
        dot="777",
        email="NEW@EXAMPLE.TEST",
        name="New Legal",
        phone="2222222222",
        cell_phone="3333333333",
        company_officer_1="New Officer",
        phy_city="Houston",
        phy_state="TX",
        phy_zip="77001",
        carrier_operation="C",
        status_code="I",
        docket1_status_code="I",
        power_units="5",
        truck_units="4",
        total_drivers="6",
        mcs150_date="20260501",
        add_date="20250101",
    )
    _ingest_rows_like_run([v2], conn, today=date(2026, 6, 2))
    after = conn.execute("SELECT * FROM leads WHERE dot_number='777'").fetchone()

    # mutable fields updated to new ingest values (full-row replace)
    assert after["legal_name"] == "New Legal"
    assert after["email_address"] == "new@example.test"  # lowercased
    assert after["phone"] == "2222222222"
    assert after["cell_phone"] == "3333333333"
    assert after["company_officer"] == "New Officer"
    assert after["phy_city"] == "Houston"
    assert after["phy_zip"] == "77001"
    assert after["carrier_operation"] == "C"
    assert after["usdot_status"] == "Inactive"
    assert after["power_units"] == 5
    assert after["truck_units"] == 4
    assert after["total_drivers"] == 6
    assert after["mcs150_date"] == "2026-05-01"
    assert after["contact_score"] == 5  # email(2) + phone(1) + cell(2)
    # key identity preserved as normalized dot
    assert after["dot_number"] == "777"
    # still exactly one row
    assert conn.execute("SELECT count(*) FROM leads").fetchone()[0] == 1
    conn.close()


def test_dedup_atomic_under_concurrent_ingestion_no_unique_crash(tmp_path):
    """INSERT OR REPLACE on dot_number PK must not raise unique-constraint errors under concurrency."""
    db, _ = _mk_db(tmp_path)
    errors: list[Exception] = []
    barrier = threading.Barrier(6)

    def worker(i: int):
        conn = sqlite3.connect(str(db), timeout=10)
        conn.row_factory = sqlite3.Row
        ingest.create_schema(conn)
        try:
            barrier.wait(timeout=5)
            for j in range(20):
                # mix of identical and different mutable fields for same dot + some other dots
                row = ingest.prepare_lead(_row(dot="9001", email=f"w{i}-{j}@example.test", name=f"Worker{i}-{j}", phone=str(1000000000 + i * 100 + j)), None, date(2026, 6, 1))
                ingest.write_leads(conn, [row])
                other = ingest.prepare_lead(_row(dot=str(9100 + i), email=f"other{i}@example.test", name=f"Other{i}"), None, date(2026, 6, 1))
                ingest.write_leads(conn, [other])
        except Exception as e:
            errors.append(e)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"concurrent ingestion raised: {errors!r}"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    # no duplicate for the contended dot
    rows = conn.execute("SELECT dot_number FROM leads WHERE dot_number='9001'").fetchall()
    assert len(rows) == 1
    # other dots present (one per worker) and unique
    total = conn.execute("SELECT count(*) c, count(DISTINCT dot_number) d FROM leads").fetchone()
    assert total["c"] == total["d"]
    assert total["c"] == 1 + 6  # contended dot + 6 worker-specific dots
    conn.close()


def test_ingestion_never_resurrects_suppressed_unsubscribed_into_active_sending(tmp_path):
    """Ingest rebuilds FMCSA leads (separate DB) only; it does not touch outreach suppression/send state.

    Pinned actual behavior: re-ingesting a lead whose email is suppressed/unsubscribed in outreach
    updates the FMCSA lead row but recipient_is_suppressed still blocks sending.
    """
    # build outreach env
    import app.outreach as outreach
    import app.ses as ses

    odb = tmp_path / "outreach.db"
    fdb = tmp_path / "fmcsa.db"
    outreach.OUTREACH_DB_PATH = odb
    ses.OUTREACH_DB_PATH = odb
    outreach.FMCSA_DB_PATH = fdb
    ses.FMCSA_DB_PATH = fdb
    outreach.init_outreach_db()
    # pre-create fmcsa schema so outreach-side lookups (suppress_email/recipient_is_suppressed) work
    fconn = sqlite3.connect(str(fdb))
    fconn.row_factory = sqlite3.Row
    ingest.create_schema(fconn, reset=True)
    fconn.commit()
    oconn = ses.connect()
    ses._ensure_schema(oconn)
    ses.ensure_fmcsa_attached(oconn)  # suppress_email looks up dot by email in fmcsa.leads

    suppressed_email = "unsub@example.test"
    # mark suppressed/unsubscribed in outreach (blocklist + permission)
    ses.suppress_email(oconn, suppressed_email, "unsubscribed")
    oconn.execute(
        "INSERT INTO outreach_leads(dot_number,status,created_at,updated_at) VALUES('555','unsubscribed','2026-01-01','2026-01-01')"
    )
    oconn.commit()
    assert ses.recipient_is_suppressed(oconn, suppressed_email)

    # run ingest-side rebuild of FMCSA leads containing the same contact (re-ingest / replace)
    _ingest_rows_like_run([_row(dot="555", email=suppressed_email, name="Reingested Co")], fconn)
    fconn.commit()
    lead = fconn.execute("SELECT dot_number,email_address,legal_name FROM leads WHERE dot_number='555'").fetchone()
    assert lead["email_address"] == suppressed_email
    assert lead["legal_name"] == "Reingested Co"

    # critical invariant: ingest did not resurrect active sending / remove suppression
    reason = ses.recipient_is_suppressed(oconn, suppressed_email)
    assert reason, "suppressed contact became unsuppressed after ingest rebuild"
    # outreach lead status was not flipped back to an active/sendable state by ingest
    ol = oconn.execute("SELECT status FROM outreach_leads WHERE dot_number='555'").fetchone()
    assert ol["status"] == "unsubscribed"
    # and blocklist row still present
    bl = oconn.execute("SELECT value,reason FROM blocklist WHERE lower(value)=lower(?)", (suppressed_email,)).fetchone()
    assert bl is not None
    fconn.close()
    oconn.close()


def test_malformed_rows_missing_dot_rejected_bad_email_format_pinned(tmp_path):
    """Malformed handling (actual behavior).

    - missing/empty dot: normalize_dot -> '' so ingest loop `continue`s it; no row, no partial write.
    - bad email FORMAT: ingest does NOT validate format; it lowercases/strips and stores as-is
      (has_email becomes 1 because non-empty). This pins the real contract honestly.
    """
    db, conn = _mk_db(tmp_path)

    # malformed: missing dot / non-normalizable dot
    bad_rows = [
        _row(dot="", email="nodot@example.test", name="No Dot"),
        _row(dot="ABC", email="lettersdot@example.test", name="Letters Dot"),  # normalize_dot strips to ''
        _row(dot="   ", email="spacedot@example.test", name="Space Dot"),
        _row(dot=None, email="nonedot@example.test", name="None Dot"),
        # valid row to prove no partial-write corruption around rejects
        _row(dot="42", email="good@example.test", name="Good Co"),
    ]
    res = _ingest_rows_like_run(bad_rows, conn)
    assert res["rejected_missing_dot"] == 4
    assert res["batch"] == 1
    rows = conn.execute("SELECT dot_number, email_address FROM leads ORDER BY dot_number").fetchall()
    assert [(r["dot_number"], r["email_address"]) for r in rows] == [("42", "good@example.test")]

    # malformed: bad email format - actual behavior is to store as-is (lowercased/stripped), not reject
    conn2 = sqlite3.connect(str(tmp_path / "fmcsa2.db"))
    conn2.row_factory = sqlite3.Row
    ingest.create_schema(conn2, reset=True)
    bad_email_rows = [
        _row(dot="100", email="NOT-AN-EMAIL", name="BadFmt"),
        _row(dot="101", email="missing-at-sign", name="BadFmt2"),
        _row(dot="102", email="   spaced@EXAMPLE.test  ", name="Spaced"),
    ]
    res2 = _ingest_rows_like_run(bad_email_rows, conn2)
    assert res2["written"] == 3  # not rejected by ingest
    got = {r["dot_number"]: (r["email_address"], r["has_email"]) for r in conn2.execute("SELECT dot_number,email_address,has_email FROM leads").fetchall()}
    # pinned actual (non-validating) behavior:
    assert got["100"] == ("not-an-email", 1)
    assert got["101"] == ("missing-at-sign", 1)
    assert got["102"] == ("spaced@example.test", 1)  # stripped+lowercased, still stored
    # no empty-dot / partial garbage row
    assert conn2.execute("SELECT count(*) FROM leads WHERE dot_number IS NULL OR dot_number='' ").fetchone()[0] == 0
    conn2.close()
    conn.close()
