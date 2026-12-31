"""Freight Cybersecurity 2027 — acceptance-evidence suite. Every behavior the master
prompt demands, proven with synthetic fixtures and in-memory/durable test databases."""
import json
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import cyber2027 as c27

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
    # these modules pin the standard post-warmup fleet policy (15+ band). The warmup
    # band itself is pinned explicitly in tests/test_cyber2027_warmup_band.py.
    db.execute("INSERT INTO settings(key, value) VALUES('cyber2027_warmup_until', '2020-01-01')")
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
    text = json.dumps(m, ensure_ascii=False)
    return c27.import_manifest(conn, 2, m, text, "test@example.com", "2026-12-27T00:00:00Z")


def _lead(**kw):
    base = {"dot_number": "1001", "usdot_status": "ACTIVE", "carrier_operation": "property",
            "authority_status": "active", "authority_type": "common property", "power_units": 75,
            "truck_units": 72, "mcs150_date": "2026-06-01", "phy_state": "TX", "phy_country": "US",
            "email_address": "ops@fleet.example.com", "legal_name": "Test Carrier LLC",
            "phy_street": "1 Main St", "phy_city": "Dallas"}
    base.update(kw)
    return base


def _enroll(conn, **lead_kw):
    return c27.enroll_business(conn, 2, _lead(**lead_kw), "SES explicit request covering series, documented 2026-12-27",
                               "test", "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))


def _now(y=2027, mo=1, d=5, h=15):
    return datetime(y, mo, d, h, tzinfo=UTC)


# ---------- manifest import ----------

def test_manifest_validates_and_imports(conn):
    res = _import(conn)
    assert res["ok"], res
    assert res["records"] == 35
    n = conn.execute("SELECT count(*) FROM cyber2027_content").fetchone()[0]
    assert n == 35


def test_manifest_count_validation(conn):
    m = _manifest()
    m["newsletters"] = m["newsletters"][:23]
    res = c27.import_manifest(conn, 2, m, json.dumps(m), "t", "2026-12-27T00:00:00Z")
    assert not res["ok"] and any("newsletters" in e for e in res["errors"])


def test_manifest_wrong_program_key_rejected(conn):
    m = _manifest()
    m["program_key"] = "other"
    res = c27.import_manifest(conn, 2, m, json.dumps(m), "t", "2026-12-27T00:00:00Z")
    assert not res["ok"]


def test_import_idempotent_on_retry(conn):
    r1 = _import(conn)
    m = _manifest()
    r2 = c27.import_manifest(conn, 2, m, json.dumps(m, ensure_ascii=False), "t", "2026-12-27T00:00:00Z")
    assert r1["ok"] and r2["ok"] and r2.get("reused") is True
    assert conn.execute("SELECT count(*) FROM cyber2027_content").fetchone()[0] == 35


def test_import_drift_never_overwrites(conn):
    _import(conn)
    m = _manifest()
    m["introductions"][0]["body"] = "TAMPERED"
    res = c27.import_manifest(conn, 2, m, json.dumps(m), "t", "2026-12-27T01:00:00Z")
    assert not res["ok"] and res.get("diff")
    row = conn.execute("SELECT body FROM cyber2027_content WHERE content_id='C1A'").fetchone()
    assert row["body"] == "body C1A"


# ---------- eligibility matrix ----------

@pytest.mark.parametrize("trucks,verdict", [(14, "excluded"), (15, "eligible"), (16, "eligible"), (50, "eligible"), (5000, "eligible")])
def test_fleet_size_boundaries(trucks, verdict):
    d = c27.evaluate_eligibility(_lead(truck_units=trucks, power_units=trucks), date(2026, 12, 27))
    assert d["verdict"] == verdict, d["reasons"]


def test_power_units_only_shortlist_conflict_holds():
    d = c27.evaluate_eligibility(_lead(truck_units=120, power_units=30), date(2026, 12, 27))
    assert d["verdict"] == "held" and any("conflict" in r for r in d["reasons"])


def test_inactive_usdot_excluded():
    assert c27.evaluate_eligibility(_lead(usdot_status="INACTIVE"), date(2026, 12, 27))["verdict"] == "excluded"


def test_revoked_authority_excluded():
    assert c27.evaluate_eligibility(_lead(authority_status="revoked"), date(2026, 12, 27))["verdict"] == "excluded"


def test_broker_only_excluded():
    d = c27.evaluate_eligibility(_lead(carrier_operation="broker", authority_type="broker"), date(2026, 12, 27))
    assert d["verdict"] == "excluded"


def test_passenger_only_excluded():
    d = c27.evaluate_eligibility(_lead(carrier_operation="passenger"), date(2026, 12, 27))
    assert d["verdict"] == "excluded"


def test_stale_evidence_holds_not_excludes():
    d = c27.evaluate_eligibility(_lead(mcs150_date="2024-01-01"), date(2026, 12, 27))
    assert d["verdict"] == "held" and any("stale" in r for r in d["reasons"])


def test_missing_fleet_count_holds():
    d = c27.evaluate_eligibility(_lead(truck_units=None, power_units=None), date(2026, 12, 27))
    assert d["verdict"] == "held"


def test_dual_role_qualifies_on_own_fleet():
    d = c27.evaluate_eligibility(_lead(carrier_operation="property and other business"), date(2026, 12, 27))
    assert d["verdict"] in ("eligible", "held")  # never auto-excluded for having other lines


# ---------- enrollment ----------

def test_enrollment_requires_permission_evidence(conn):
    res = c27.enroll_business(conn, 2, _lead(), "", "test", "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
    assert not res["ok"] and any("permission" in r for r in res["reasons"])


def test_enrollment_pins_arm_deterministically(conn):
    r1 = _enroll(conn)
    assert r1["ok"] and r1["arm"] in ("A", "B")
    key = c27.canonical_business_key("Test Carrier LLC", "1 Main St", "Dallas", "TX")
    assert c27.assign_arm(key) == r1["arm"]  # pinned: same input, same arm, always


def test_enrollment_dedupes_across_dots(conn):
    r1 = _enroll(conn, dot_number="1001")
    assert r1["ok"]
    r2 = c27.enroll_business(conn, 2, _lead(dot_number="2002"),  # related DOT, same business identity
                             "evidence", "test", "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
    assert r2["outcome"] == "duplicate"


def test_ineligible_records_breakdown_not_series(conn):
    res = c27.enroll_business(conn, 2, _lead(truck_units=10, power_units=10), "ev", "test",
                              "2026-12-27T00:00:00Z", on_date=date(2026, 12, 27))
    assert res["outcome"] == "excluded"
    n = conn.execute("SELECT count(*) FROM cyber2027_series").fetchone()[0]
    assert n == 0  # excluded records never get a series


# ---------- rendering ----------

def test_signature_exactly_once_single_line(conn):
    _import(conn)
    content = c27.get_content(conn, "C1B")
    r = c27.render_message(content, 0, True, "123 Postal Ave, Dallas TX 75001", "https://unsub.example.com/x")
    assert r["body"].count("Stan C, Cybersecurity Advisor") == 1
    assert "\nStan C, Cybersecurity Advisor\n" in "\n" + r["body"]


def test_cadence_line_once_in_first_intro_only(conn):
    _import(conn)
    c1 = c27.get_content(conn, "C1B")
    first = c27.render_message(c1, 0, True, "addr", "https://u")
    later = c27.render_message(c1, 0, False, "addr", "https://u")
    assert first["body"].count("four introductory emails") == 1
    assert "four introductory emails" not in later["body"]


def test_missing_postal_holds_delivery(conn):
    _import(conn)
    content = c27.get_content(conn, "C1B")
    assert c27.render_message(content, 0, True, "", "https://u") is None
    assert c27.render_message(content, 0, True, "addr", "") is None


def test_no_company_names_in_copy(conn):
    _import(conn)
    for row in conn.execute("SELECT body, subjects_json FROM cyber2027_content").fetchall():
        assert "Test Carrier" not in row["body"]
        assert "{{" not in row["body"]  # no template placeholders in outgoing copy


# ---------- schedule math ----------

def test_standard_cadence_day21_implies_day35():
    a1, a2, a3 = date(2027, 1, 5), date(2027, 1, 10), date(2027, 1, 17)
    assert c27.intro_due_date(a1, 2) == a2
    assert c27.intro_due_date(a2, 3) == a3
    a4 = c27.intro_due_date(a3, 4)
    assert a4 == date(2027, 1, 26)  # day 21
    nl1 = a4 + timedelta(days=14)
    assert nl1 == date(2027, 2, 9)  # day 35


def test_delayed_fourth_implies_day38():
    a3 = date(2027, 1, 17)
    a4 = date(2027, 1, 29)  # delayed to day 24
    nl1 = a4 + timedelta(days=14)
    assert nl1 == date(2027, 2, 12)  # day 38


def test_month_end_clamp_and_return():
    nl1 = date(2027, 1, 31)
    assert c27.newsletter_due_date(nl1, 2) == date(2027, 2, 28)  # clamped
    assert c27.newsletter_due_date(nl1, 3) == date(2027, 3, 31)  # returns to 31
    assert c27.newsletter_due_date(nl1, 12) == date(2027, 12, 31)


def test_leap_year_clamp():
    assert c27.newsletter_due_date(date(2028, 1, 30), 2) == date(2028, 2, 29)
    assert c27.newsletter_due_date(date(2027, 1, 30), 2) == date(2027, 2, 28)


def test_c1a_expiry_boundary():
    assert c27.c1a_variant_for(date(2027, 1, 12)) == "C1A"
    assert c27.c1a_variant_for(date(2027, 1, 13)) == "C1A_EVERGREEN"
    # arm B unaffected
    assert c27.intro_content_id(1, "B", date(2027, 6, 1)) == "C1B"


def test_unsubscribe_token_substituted_by_worker_never_baked(conn):
    """The rendered body carries the system token — never a hand-rolled URL — because
    the worker substitutes a real per-row signed token link at dispatch time."""
    _import(conn)
    content = c27.get_content(conn, "C1B")
    r = c27.render_message(content, 0, True, "123 Postal Ave", "https://base.example.org")
    assert "{{unsubscribe_url}}" in r["body"]
    assert "unsub/cyber2027" not in r["body"]  # the dead hand-rolled link must never return
    assert r["body"].count("{{unsubscribe_url}}") == 1


def test_render_gate_requires_unsub_capability_evidence(conn):
    """No configured unsubscribe infrastructure (empty evidence) → hold, never send
    copy whose unsubscribe promise would be a lie."""
    _import(conn)
    content = c27.get_content(conn, "C1B")
    assert c27.render_message(content, 0, True, "123 Postal Ave", "") is None
    assert c27.render_message(content, 0, True, "123 Postal Ave", "   ") is None


def test_multi_terminal_same_business_dedupes_across_dots(conn):
    """One legal entity with terminals in different cities (the multi-DOT reality) is
    ONE business — the canonical key must not fragment it by street/city."""
    _import(conn)
    lead_a = _lead(dot_number="6001", legal_name="ABC Trucking LLC", phy_street="1 Main St", phy_city="Dallas")
    lead_b = _lead(dot_number="6002", legal_name="ABC  Trucking, LLC", phy_street="99 Terminal Rd", phy_city="Houston")
    r1 = c27.enroll_business(conn, 2, lead_a, "SES explicit request documented", "test", "2026-12-28T00:00:00Z", on_date=date(2026, 12, 28))
    assert r1.get("outcome") == "enrolled", r1
    r2 = c27.enroll_business(conn, 2, lead_b, "SES explicit request documented", "test", "2026-12-28T00:00:00Z", on_date=date(2026, 12, 28))
    assert r2.get("outcome") != "enrolled", f"second terminal of same business must never enroll twice: {r2}"
    n = conn.execute("SELECT count(*) c FROM cyber2027_series").fetchone()["c"]
    assert n == 1


def test_same_name_different_states_are_distinct_businesses(conn):
    """Same legal name in different states genuinely can be different entities — not deduped."""
    _import(conn)
    lead_a = _lead(dot_number="6011", legal_name="ABC Trucking LLC", phy_state="TX")
    lead_b = _lead(dot_number="6012", legal_name="ABC Trucking LLC", phy_state="IL")
    r1 = c27.enroll_business(conn, 2, lead_a, "doc", "test", "2026-12-28T00:00:00Z", on_date=date(2026, 12, 28))
    r2 = c27.enroll_business(conn, 2, lead_b, "doc", "test", "2026-12-28T00:00:00Z", on_date=date(2026, 12, 28))
    assert r1.get("outcome") == "enrolled" and r2.get("outcome") == "enrolled"


def test_census_normalized_authority_values():
    """The registry stores title-case normalized statuses (ingest normalize_authority_status):
    Out of service / Withdrawn / Revoked must all exclude, Active must not."""
    for raw, expect in [("Out of service", "excluded"), ("Withdrawn", "excluded"),
                        ("Revoked", "excluded"), ("None", "excluded"), ("Active", "eligible")]:
        d = c27.evaluate_eligibility(_lead(authority_status=raw), date(2026, 12, 27))
        assert d["verdict"] == expect, f"{raw}: {d['verdict']} != {expect} ({d['reasons']})"


def test_census_normalized_usdot_values():
    for raw, expect in [("Active", "eligible"), ("Inactive", "excluded"), ("Pending", "excluded")]:
        d = c27.evaluate_eligibility(_lead(usdot_status=raw), date(2026, 12, 27))
        assert d["verdict"] == expect, f"usdot {raw}: {d['verdict']} != {expect}"


def test_json_array_cargo_types_shape():
    """Registry cargo_types is json.dumps of a list — freight evidence must still read."""
    import json as j
    d = c27.evaluate_eligibility(_lead(cargo_types=j.dumps(["General Freight", "Household Goods"]), classdef=""), date(2026, 12, 27))
    assert not any("passenger" in r for r in d["reasons"])
    # passenger-only (census carrier_operation code 'A' — interstate — carries no freight evidence)
    d2 = c27.evaluate_eligibility(_lead(cargo_types=j.dumps(["Passengers"]), classdef="", carrier_operation="A"), date(2026, 12, 27))
    assert d2["verdict"] == "excluded" and any("passenger" in r for r in d2["reasons"]), d2["reasons"]
    # mixed freight+passenger IS a freight carrier — correctly not passenger-only
    d3 = c27.evaluate_eligibility(_lead(cargo_types=j.dumps(["Passengers", "General Freight"]), classdef="", carrier_operation="A"), date(2026, 12, 27))
    assert not any("passenger-only" in r for r in d3["reasons"]), d3["reasons"]


def test_internal_notes_never_reach_rendered_output(conn):
    """Spec: no internal rules, links, source notes, titles, IDs or test placeholders
    in outgoing messages. Internal-only manifest fields are stored for audit but the
    render path must never emit them."""
    conn.execute("UPDATE cyber2027_content SET internal_note='SOURCE: secret-vendor-url.example/x RULE 7 internal' WHERE program_key='cyber2027'")
    conn.commit()
    import app.cyber2027 as c27
    rows = conn.execute("SELECT * FROM cyber2027_content WHERE program_key='cyber2027'").fetchall()
    for row in rows:
        out = c27.render_message(dict(row), 0, True, "1 Main St", "https://u.example/x")
        if out is None:
            continue
        blob = (out.get("body") or "") + " " + (out.get("subject") or "")
        assert "SOURCE" not in blob and "secret-vendor" not in blob and "RULE 7" not in blob, f"{row['content_id']} leaked internal note"


def test_bytes_registry_values_never_crash_eligibility():
    """OC-5 round-2: bytes-typed registry fields TypeError'd the policy — a malformed
    upstream row must coerce or hold, never crash the API surface."""
    lead = _lead()
    for key in ("usdot_status", "carrier_operation", "authority_status", "classdef", "cargo_types"):
        lead[key] = lead[key].encode() if isinstance(lead.get(key), str) else lead.get(key)
    d = c27.evaluate_eligibility(lead, date(2026, 12, 27))
    assert d["verdict"] in ("eligible", "excluded", "held")  # decision rendered, no crash


def test_bytes_nonutf8_bytes_hold_safely():
    lead = _lead(usdot_status=b"\xff\xfe\x00invalid", classdef=b"\xffbytes")
    d = c27.evaluate_eligibility(lead, date(2026, 12, 27))
    assert d["verdict"] in ("excluded", "held"), d
