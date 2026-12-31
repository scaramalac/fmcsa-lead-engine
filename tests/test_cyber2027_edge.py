"""Cyber 2027 adversarial edge-case proofs (test-only).

Pins additional edge behavior of app/cyber2027.py:
- negative/string-typed fleet counts in evaluate_eligibility
- timezone boundary: due 'today' in Chicago when it's already tomorrow in UTC
- arm assignment distribution (deterministic 50/50 band over 1000 keys)
- whitespace-only permission evidence refused by enroll_business
- corrupted acceptances_json shapes must not crash reconcile path
- intro_content_id for C1A on expiry date vs one day after
"""
import json
import sqlite3
from datetime import date, datetime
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


# (1) negative or string-typed fleet counts

def test_negative_fleet_counts_excluded_not_eligible():
    d = c27.evaluate_eligibility(_lead(truck_units=-1, power_units=-5), date(2026, 12, 27))
    assert d["verdict"] == "excluded"
    assert any("below 15" in r for r in d["reasons"])
    assert d["fleet"] == -1  # truck_units takes precedence


def test_string_numeric_fleet_counts_are_coerced():
    eligible = c27.evaluate_eligibility(_lead(truck_units="75", power_units="75"), date(2026, 12, 27))
    assert eligible["verdict"] == "eligible"
    assert eligible["fleet"] == 75

    excluded = c27.evaluate_eligibility(_lead(truck_units="14", power_units="14"), date(2026, 12, 27))
    assert excluded["verdict"] == "excluded"
    assert excluded["fleet"] == 14


def test_non_numeric_string_fleet_counts_hold_as_missing():
    d = c27.evaluate_eligibility(_lead(truck_units="many", power_units="abc"), date(2026, 12, 27))
    assert d["verdict"] == "held"
    assert any("no fleet count evidence" in r for r in d["reasons"])
    assert d["fleet"] is None
# (2) timezone boundary: due 'today' in Chicago when it's already tomorrow in UTC

def test_due_today_chicago_when_utc_already_tomorrow(conn):
    _import(conn)
    # required for render_message (mandatory commercial elements)
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('postal_address','123 Test St, Dallas TX 75001','2027-01-01T00:00:00Z')")
    conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('public_base_url','https://portal.example.org','2027-01-01T00:00:00Z')")
    conn.commit()
    # 2027-01-06 02:00:00Z is 2027-01-05 20:00:00 in America/Chicago (CST, UTC-6)
    now_utc = datetime(2027, 1, 6, 2, 0, 0, tzinfo=UTC)
    assert now_utc.astimezone(c27.BUSINESS_TZ).date() == date(2027, 1, 5)

    res = c27.enroll_business(conn, 2, _lead(dot_number="5001", legal_name="TZ Co", phy_street="5 Main"),
                              "SES explicit request covering series, documented", "test",
                              "2027-01-05T10:00:00Z", on_date=date(2027, 1, 5))
    assert res["ok"]
    biz = conn.execute("SELECT * FROM cyber2027_business WHERE id=?", (res["business_id"],)).fetchone()
    series = conn.execute("SELECT * FROM cyber2027_series WHERE business_id=?", (res["business_id"],)).fetchone()

    enqueued = []
    def fake_enqueue(_conn, row):
        enqueued.append(row)
        return True

    trace = c27.reconcile_series(conn, series, biz, now_utc, enqueue_fn=fake_enqueue,
                                 eligibility_lookup=lambda _c, dot: _lead(dot_number=dot, legal_name="TZ Co", phy_street="5 Main"))
    # Due date is 2027-01-05 (Chicago today) so it must enqueue, not defer to "tomorrow".
    assert any("enqueued intro 1" in a for a in trace["actions"])
    assert len(enqueued) == 1
    assert enqueued[0]["logical_id"] == c27.logical_id_for(res["business_id"], "i", 1)


# (3) arm assignment distribution: 1000 deterministic canonical keys, 40-60% band

def test_arm_assignment_distribution_balanced_and_deterministic():
    counts = {"A": 0, "B": 0}
    for i in range(1000):
        key = f"biz-{i:04d}-canonical-key"
        arm = c27.assign_arm(key)
        assert arm in ("A", "B")
        # deterministic
        assert c27.assign_arm(key) == arm
        counts[arm] += 1
    # roughly 50/50, assert 40-60% band
    assert 400 <= counts["A"] <= 600
    assert 400 <= counts["B"] <= 600
    assert counts["A"] + counts["B"] == 1000


# (4) enroll_business with whitespace-only permission evidence must refuse

def test_enroll_refuses_whitespace_only_permission_evidence(conn):
    res = c27.enroll_business(conn, 2, _lead(dot_number="6001", legal_name="NoPerm Co", phy_street="6 Main"),
                              "   \t\n  ", "test", "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
    assert res["ok"] is False
    assert res["outcome"] == "held"
    assert any("permission" in r.lower() for r in res["reasons"])
    # no active series/business enrollment created
    n = conn.execute("SELECT count(*) FROM cyber2027_series").fetchone()[0]
    assert n == 0
    row = conn.execute("SELECT status FROM cyber2027_business WHERE dot_number='6001'").fetchone()
    # no business row should be created for permission-missing eligible lead (held before insert in code path)
    assert row is None


# (5) corrupted acceptances_json shapes must not crash reconcile path

@pytest.mark.parametrize("bad_json", [
    '[]',                                                            # empty
    '[{"kind": "bogus", "n": 0, "accepted_at": "2027-01-05"}]',     # unknown kind (wrong value)
    '[{"kind": "intro", "n": 99, "accepted_at": "2027-01-05"}]',    # out-of-range step (wrong value)
    '[{"kind": "newsletter", "n": -1, "accepted_at": "2027-01-05"}]', # negative issue
    '[{"kind": 1, "n": 2, "accepted_at": "2027-01-05"}]',            # wrong type for kind (int)
    '[{"kind": "intro", "n": 1, "accepted_at": "2027-01-05", "extra": true}]', # extra key
    '[{"kind": "intro", "n": 2, "accepted_at": "2027-01-05"}, {"kind": "intro", "n": 2, "accepted_at": "2027-01-06"}]', # duplicate
])
def test_reconcile_tolerates_corrupted_acceptance_shapes(conn, bad_json):
    _import(conn)
    res = c27.enroll_business(conn, 2, _lead(dot_number="7001", legal_name="BadJson Co", phy_street="7 Main"),
                              "SES explicit request covering series, documented", "test",
                              "2027-01-05T10:00:00Z", on_date=date(2027, 1, 5))
    assert res["ok"]
    # corrupt the stored acceptances_json directly
    conn.execute("UPDATE cyber2027_series SET acceptances_json=? WHERE business_id=?", (bad_json, res["business_id"]))
    conn.commit()
    biz = conn.execute("SELECT * FROM cyber2027_business WHERE id=?", (res["business_id"],)).fetchone()
    series = conn.execute("SELECT * FROM cyber2027_series WHERE business_id=?", (res["business_id"],)).fetchone()

    enqueued = []
    def fake_enqueue(_conn, row):
        enqueued.append(row)
        return True

    now_utc = datetime(2027, 1, 10, 18, 0, 0, tzinfo=UTC)  # 2027-01-10 in Chicago
    # Must not raise; may hold/defer/enqueue depending on shape, but no crash.
    trace = c27.reconcile_series(conn, series, biz, now_utc, enqueue_fn=fake_enqueue,
                                 eligibility_lookup=lambda _c, dot: _lead(dot_number=dot, legal_name="BadJson Co", phy_street="7 Main"))
    assert isinstance(trace, dict)
    assert "actions" in trace
    # DB row still readable (no corruption side-effect)
    row = conn.execute("SELECT phase FROM cyber2027_series WHERE business_id=?", (res["business_id"],)).fetchone()
    assert row is not None


# (6) intro_content_id for step 1 arm A exactly ON the expiry date vs one day after

def test_intro_content_id_c1a_expiry_boundary_exact():
    expiry = date(2027, 1, 12)
    day_after = date(2027, 1, 13)
    assert c27.intro_content_id(1, "A", expiry) == "C1A"
    assert c27.intro_content_id(1, "A", day_after) == "C1A_EVERGREEN"
    # sanity: arm B is unaffected around boundary
    assert c27.intro_content_id(1, "B", expiry) == "C1B"
    assert c27.intro_content_id(1, "B", day_after) == "C1B"
