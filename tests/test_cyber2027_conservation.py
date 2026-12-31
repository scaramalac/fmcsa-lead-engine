"""OC-16: cyber2027 conservation proofs.

Covers conservation/invariant properties at scale:
- enrollment + reconcile idempotency (no duplicate series/queue rows)
- multi-terminal dedupe collapsing to canonical businesses
- deterministic arm assignment distribution/stability
- pending queue conservation across accelerated reconcile passes
"""
import json
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import cyber2027 as c27


@pytest.fixture(autouse=True)
def _post_warmup_policy_mode(monkeypatch):
    """These modules pin behavior under the standard post-warmup fleet policy
    (15+ band) they were written for. The warmup band itself — 10-14 eligible,
    15+ held-deferred, recheck never size-gated — is pinned explicitly in
    tests/test_cyber2027_warmup_band.py (operator directive Dec 31)."""
    monkeypatch.setattr(c27, "warmup_is_active", lambda conn, on_date=None: False)

UTC = ZoneInfo("UTC")


@pytest.fixture()
def conn():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE send_queue(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dot_number TEXT, template_id INTEGER, sequence_id INTEGER,
        step_order INTEGER, recipient TEXT, subject TEXT, body TEXT, status TEXT, scheduled_at TEXT,
        attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', created_at TEXT, updated_at TEXT, logical_id TEXT,
        sender_account_id INTEGER, campaign_id INTEGER, enrollment_id INTEGER)""")
    db.execute("""CREATE TABLE send_attempts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, queue_id INTEGER NOT NULL, correlation_id TEXT NOT NULL DEFAULT '',
        attempt_n INTEGER NOT NULL DEFAULT 1, recipient TEXT NOT NULL DEFAULT '', started_at TEXT NOT NULL,
        finished_at TEXT, outcome TEXT NOT NULL DEFAULT '', provider_message_id TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '', logical_id TEXT)""")
    db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '', updated_at TEXT)")
    db.execute("INSERT INTO settings(key,value) VALUES('postal_address','123 Test Ave, Dallas TX 75001')")
    db.execute("INSERT INTO settings(key,value) VALUES('public_base_url','https://portal.example.org')")
    db.execute("INSERT INTO settings(key,value) VALUES('cyber2027_content_approvals','{\"c2a_forecast_verified\":true,\"c3_pricing_confirmed\":true,\"c4_targets_confirmed\":true}')")
    c27.ensure_cyber2027_schema(db)
    yield db
    db.close()


def _manifest():
    intros = []
    for step, ids in ((1, ("C1A", "C1B")), (2, ("C2A", "C2B")), (3, ("C3A", "C3B")), (4, ("C4A", "C4B"))):
        for cid in ids:
            intros.append({"id": cid, "subjects": [f"s{i+1} {cid}" for i in range(4)], "body": f"body {cid}",
                           "arm": cid[-1], "step": step})
    news = []
    for i in range(1, 13):
        for arm in ("A", "B"):
            news.append({"id": f"M{i:02d}{arm}", "subjects": [f"subject M{i:02d}{arm}"], "body": f"body M{i:02d}{arm}",
                         "arm": arm, "step": i})
    alts = [
        {"id": "C1A_EVERGREEN", "subjects": ["evergreen subject"], "body": "evergreen body"},
        {"id": "PRICE", "subjects": ["price subject"], "body": "price body"},
        {"id": "SCORE", "subjects": ["score subject"], "body": "score body"},
    ]
    return {
        "program_key": c27.PROGRAM_KEY, "language": "en-US", "intro_days": [0, 5, 12, 21],
        "first_newsletter_days_after_fourth_acceptance": 14, "issue_count": 12,
        "introductions": intros, "newsletters": news, "alternates_and_reply": alts,
    }


def _import(conn):
    m = _manifest()
    return c27.import_manifest(conn, 2, m, json.dumps(m, ensure_ascii=False), "test@example.com", "2026-12-27T00:00:00Z")


def _lead(**kw):
    base = {"dot_number": "1001", "usdot_status": "ACTIVE", "carrier_operation": "property",
            "authority_status": "active", "authority_type": "common property", "power_units": 75,
            "truck_units": 72, "mcs150_date": "2026-06-01", "phy_state": "TX", "phy_country": "US",
            "email_address": "ops@fleet.example.com", "legal_name": "Test Carrier LLC",
            "phy_street": "1 Main St", "phy_city": "Dallas"}
    base.update(kw)
    return base


def _enqueue(conn, row):
    ts = datetime.now(UTC).isoformat()
    conn.execute(
        """INSERT INTO send_queue(dot_number,recipient,subject,body,status,scheduled_at,created_at,updated_at,logical_id,cyber2027_series_id)
           VALUES(?,?,?,?,'pending',?,?,?,?,?)""",
        (row["dot_number"], row["recipient"], row["subject"], row["body"], ts, ts, ts, row["logical_id"], row["series_id"]),
    )
    conn.commit()
    return True


def _lookup_map(leads_by_dot):
    def _lookup(conn, dot):
        return leads_by_dot.get(str(dot))
    return _lookup


def _reconcile_all(conn, when, leads_by_dot):
    return c27.reconcile_all(conn, when, enqueue_fn=_enqueue, eligibility_lookup=_lookup_map(leads_by_dot))


def _lead_for_index(i):
    # distinct canonical businesses: unique legal_name + state combination
    state = ["TX", "CA", "FL", "IL", "GA", "OH", "PA", "NC", "MI", "AZ"][i % 10]
    return _lead(
        dot_number=str(10000 + i),
        legal_name=f"Carrier {i:03d} LLC",
        email_address=f"ops{i:03d}@fleet{i:03d}.example.com",
        phy_street=f"{i} Main St",
        phy_city="Dallas",
        phy_state=state,
    )


def test_enroll_50_idempotent_reconcile_no_duplicates(conn):
    _import(conn)
    leads = {}
    for i in range(50):
        lead = _lead_for_index(i)
        leads[lead["dot_number"]] = lead
        res = c27.enroll_business(conn, 2, lead, "SES explicit request documented", "test",
                                  "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
        assert res["ok"] is True, (i, res)
        assert res["outcome"] == "enrolled"

    assert conn.execute("SELECT count(*) FROM cyber2027_business WHERE status='active'").fetchone()[0] == 50
    assert conn.execute("SELECT count(*) FROM cyber2027_series").fetchone()[0] == 50

    when = datetime(2027, 1, 5, 15, tzinfo=UTC)
    for _ in range(5):
        _reconcile_all(conn, when, leads)

    series_rows = conn.execute("SELECT id, business_id FROM cyber2027_series ORDER BY business_id").fetchall()
    assert len(series_rows) == 50
    assert len({r["business_id"] for r in series_rows}) == 50

    qrows = conn.execute(
        """SELECT s.business_id, q.logical_id, q.status
           FROM send_queue q JOIN cyber2027_series s ON s.id = q.cyber2027_series_id
           ORDER BY s.business_id, q.logical_id"""
    ).fetchall()
    # Each business gets exactly one intro-1 queue row (logical_id pinned) and no others.
    assert len(qrows) == 50
    logical_ids = [r["logical_id"] for r in qrows]
    assert len(logical_ids) == len(set(logical_ids))
    assert len({r["business_id"] for r in qrows}) == 50
    for r in qrows:
        assert r["status"] == "pending"
        assert r["logical_id"].endswith(":i1")

    # Reconcile again after time passes: still no duplicates.
    _reconcile_all(conn, datetime(2027, 1, 6, 15, tzinfo=UTC), leads)
    assert conn.execute("SELECT count(*) FROM send_queue").fetchone()[0] == 50
    assert conn.execute("SELECT count(*) FROM cyber2027_series").fetchone()[0] == 50


def test_multi_terminal_dedupe_collapses_to_canonical_businesses(conn):
    _import(conn)
    # 20 canonical businesses * 3 terminal/DOT variants = 60 leads.
    enrolled = 0
    duplicates = 0
    for i in range(20):
        for variant in range(3):
            dot = str(20000 + i * 3 + variant)
            lead = _lead(
                dot_number=dot,
                legal_name=f"Canonical Carrier {i:02d} Inc",   # same name
                phy_state="TX" if i % 2 == 0 else "CA",          # same state per business
                phy_city=["Dallas", "Austin", "Houston"][variant],   # different terminal city
                phy_street=f"{100 + variant} Terminal Rd",           # different terminal street
                email_address=f"terminal{variant}@carrier{i:02d}.example.com",
            )
            res = c27.enroll_business(conn, 2, lead, "SES explicit request documented", "test",
                                      "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
            if res.get("ok"):
                enrolled += 1
            else:
                assert res["outcome"] == "duplicate", (i, variant, res)
                duplicates += 1

    assert enrolled == 20
    assert duplicates == 40
    assert conn.execute("SELECT count(*) FROM cyber2027_business").fetchone()[0] == 20
    assert conn.execute("SELECT count(*) FROM cyber2027_series").fetchone()[0] == 20

    keys = [r["canonical_key"] for r in conn.execute("SELECT canonical_key FROM cyber2027_business").fetchall()]
    assert len(keys) == len(set(keys)) == 20


def test_arm_distribution_and_stability_across_rerenders(conn):
    _import(conn)
    leads = []
    for i in range(100):
        state = ["TX", "CA", "FL", "IL", "GA", "OH", "PA", "NC", "MI", "AZ", "WA", "OR"][i % 12]
        leads.append(_lead(
            dot_number=str(30000 + i),
            legal_name=f"Arm Test Carrier {i:03d} LLC",
            phy_state=state,
            phy_city="City",
            phy_street=f"{i} Ave",
            email_address=f"arm{i:03d}@example.com",
        ))

    enrolled = []
    for lead in leads:
        res = c27.enroll_business(conn, 2, lead, "SES explicit request documented", "test",
                                  "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
        assert res["ok"] is True, res
        enrolled.append((lead, res["business_id"], res["arm"]))

    arms = [arm for _, _, arm in enrolled]
    a_count = arms.count("A")
    b_count = arms.count("B")
    assert a_count + b_count == 100
    # 30-70 band per arm (deterministic hash should be well within this for 100 samples).
    assert 30 <= a_count <= 70, f"arm A out of band: {a_count}"
    assert 30 <= b_count <= 70, f"arm B out of band: {b_count}"

    # Arm never flips across re-renders / re-computation.
    for lead, business_id, stored_arm in enrolled:
        key = c27.canonical_business_key(lead["legal_name"], lead["phy_street"], lead["phy_city"], lead["phy_state"])
        assert c27.assign_arm(key) == stored_arm
        row = conn.execute("SELECT arm, canonical_key FROM cyber2027_business WHERE id=?", (business_id,)).fetchone()
        assert row["arm"] == stored_arm
        assert row["canonical_key"] == key

    # A second reconcile/render pass does not mutate stored arm.
    leads_by_dot = {l["dot_number"]: l for l in leads}
    _reconcile_all(conn, datetime(2027, 1, 5, 15, tzinfo=UTC), leads_by_dot)
    for _lead_row, business_id, stored_arm in enrolled:
        row = conn.execute("SELECT arm FROM cyber2027_business WHERE id=?", (business_id,)).fetchone()
        assert row["arm"] == stored_arm


def test_pending_queue_never_exceeds_one_per_business_over_60_day_run(conn):
    _import(conn)
    leads = {}
    business_ids = []
    for i in range(10):
        lead = _lead(
            dot_number=str(40000 + i),
            legal_name=f"Conservation Carrier {i:02d} LLC",
            phy_state=["TX", "CA", "FL", "IL", "GA"][i % 5],
            email_address=f"cons{i:02d}@example.com",
        )
        leads[lead["dot_number"]] = lead
        res = c27.enroll_business(conn, 2, lead, "SES explicit request documented", "test",
                                  "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
        assert res["ok"] is True, res
        business_ids.append(res["business_id"])

    start = datetime(2027, 1, 5, 15, tzinfo=UTC)
    for day in range(61):  # 60-day accelerated run (inclusive window)
        when = start + timedelta(days=day)
        _reconcile_all(conn, when, leads)
        # Invariant: never more than 1 pending row per business at any reconcile step.
        rows = conn.execute(
            """
            SELECT b.id as business_id, COUNT(q.id) as pending_count
            FROM cyber2027_business b
            LEFT JOIN send_queue q
              ON q.cyber2027_series_id = (SELECT id FROM cyber2027_series s WHERE s.business_id = b.id)
             AND q.status = 'pending'
            WHERE b.id IN ({})
            GROUP BY b.id
            """.format(",".join("?" for _ in business_ids)),
            business_ids,
        ).fetchall()
        assert len(rows) == 10
        for row in rows:
            assert row["pending_count"] <= 1, (day, row["business_id"], row["pending_count"])

        total_pending = conn.execute("SELECT count(*) FROM send_queue WHERE status='pending'").fetchone()[0]
        assert total_pending <= 10

    # No acceptances were recorded, so only the initial intro-1 should exist per business.
    assert conn.execute("SELECT count(*) FROM send_queue").fetchone()[0] == 10
    assert conn.execute("SELECT count(DISTINCT logical_id) FROM send_queue").fetchone()[0] == 10
    bad = conn.execute(
        """
        SELECT business_id, COUNT(*) c
        FROM (
            SELECT s.business_id as business_id
            FROM send_queue q JOIN cyber2027_series s ON s.id = q.cyber2027_series_id
            WHERE q.status='pending'
        ) GROUP BY business_id HAVING c > 1
        """
    ).fetchall()
    assert bad == []
