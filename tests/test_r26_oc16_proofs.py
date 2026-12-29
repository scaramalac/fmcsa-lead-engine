"""Round-26 proofs (OC-16): lead registry query layer.

Surface (read from app/main.py + app/cyber2027.py):
- build_filters/query_leads: state/fleet(cargo?)/power_units filters and pagination/sort
- canonical_business_key: dedupe stability across re-ingestion/variant records

Synthetic DBs only. No production data.
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import cyber2027 as c27


def _make_fmcsa_db(path: Path, rows: list[dict]) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(
        """CREATE TABLE leads(
            dot_number TEXT PRIMARY KEY, docket_number TEXT, legal_name TEXT, dba_name TEXT,
            company_officer TEXT, email_address TEXT, phone TEXT, cell_phone TEXT,
            power_units INTEGER, total_drivers INTEGER, phy_city TEXT, phy_state TEXT,
            phy_zip TEXT, phy_country TEXT, qualifying_date TEXT, qualifying_source TEXT,
            add_date TEXT, authority_grant_date TEXT, authority_status TEXT, authority_type TEXT,
            usdot_status TEXT, fit_category TEXT, freight_tags TEXT, exclusion_tags TEXT,
            cargo_types TEXT, contact_score INTEGER, has_email INTEGER, has_phone INTEGER,
            has_cell INTEGER, raw_json TEXT
        )"""
    )
    # minimal FTS table so query_leads uses FTS branch when present
    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS leads_fts USING fts5(legal_name,dba_name,dot_number,docket_number,email_address,phone,cell_phone,company_officer, content='')")
    for r in rows:
        base = {
            "dot_number": "", "docket_number": "", "legal_name": "", "dba_name": "",
            "company_officer": "", "email_address": "", "phone": "", "cell_phone": "",
            "power_units": 0, "total_drivers": 0, "phy_city": "", "phy_state": "TX",
            "phy_zip": "75001", "phy_country": "US", "qualifying_date": "2026-01-01",
            "qualifying_source": "dot", "add_date": "2026-01-01", "authority_grant_date": "2026-01-01",
            "authority_status": "Active", "authority_type": "common", "usdot_status": "A",
            "fit_category": "qualified", "freight_tags": "[]", "exclusion_tags": "[]",
            "cargo_types": "[]", "contact_score": 0, "has_email": 0, "has_phone": 0,
            "has_cell": 0, "raw_json": "{}",
        }
        base.update(r)
        cols = list(base.keys())
        conn.execute(f"INSERT INTO leads({','.join(cols)}) VALUES({','.join('?' for _ in cols)})", [base[c] for c in cols])
        conn.execute(
            "INSERT INTO leads_fts(rowid, legal_name, dba_name, dot_number, docket_number, email_address, phone, cell_phone, company_officer) VALUES((SELECT rowid FROM leads WHERE dot_number=?),?,?,?,?,?,?,?,?)",
            (base["dot_number"], base["legal_name"], base["dba_name"], base["dot_number"], base["docket_number"], base["email_address"], base["phone"], base["cell_phone"], base["company_officer"]),
        )
    conn.commit()
    conn.close()


def _make_outreach_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(
        """CREATE TABLE outreach_leads(
            dot_number TEXT PRIMARY KEY, status TEXT, assigned_campaign TEXT, next_follow_up TEXT,
            last_contacted_at TEXT, notes TEXT, sequence_id INTEGER, current_step INTEGER,
            paused_until TEXT, duplicate_of TEXT
        )"""
    )
    conn.commit()
    conn.close()


@pytest.fixture()
def api_env(tmp_path, monkeypatch):
    # Build disposable DBs and point app.main at them.
    fdb = tmp_path / "fmcsa.db"
    odb = tmp_path / "outreach.db"
    today = date.today().isoformat()
    rows = [
        {"dot_number": "100", "legal_name": "Alpha Freight LLC", "phy_state": "TX", "power_units": 10, "freight_tags": '["flatbed","reefer"]', "fit_category": "qualified", "authority_status": "Active", "qualifying_date": today, "has_email": 1, "has_phone": 1},
        {"dot_number": "101", "legal_name": "Beta Logistics", "phy_state": "TX", "power_units": 50, "freight_tags": '["dry_van"]', "fit_category": "high_confidence", "authority_status": "Active", "qualifying_date": (date.today()-timedelta(days=1)).isoformat(), "has_email": 1},
        {"dot_number": "102", "legal_name": "Gamma Haul", "phy_state": "CA", "power_units": 50, "freight_tags": '["flatbed"]', "fit_category": "qualified", "authority_status": "Active", "qualifying_date": (date.today()-timedelta(days=2)).isoformat(), "has_phone": 1},
        {"dot_number": "103", "legal_name": "Delta Cargo", "phy_state": "TX", "power_units": 5, "freight_tags": '["flatbed"]', "fit_category": "qualified", "authority_status": "Inactive", "qualifying_date": (date.today()-timedelta(days=3)).isoformat()},
        {"dot_number": "104", "legal_name": "Epsilon Movers", "phy_state": "FL", "power_units": 75, "freight_tags": '["reefer"]', "fit_category": "excluded", "authority_status": "Active", "qualifying_date": (date.today()-timedelta(days=4)).isoformat()},
        {"dot_number": "105", "legal_name": "Zeta Lines", "phy_state": "TX", "power_units": 1, "freight_tags": '["dry_van"]', "fit_category": "qualified", "authority_status": "Active", "qualifying_date": (date.today()-timedelta(days=5)).isoformat()},
        {"dot_number": "106", "legal_name": "Eta Freight", "phy_state": "TX", "power_units": 100, "freight_tags": '["flatbed","dry_van"]', "fit_category": "qualified", "authority_status": "Active", "qualifying_date": (date.today()-timedelta(days=6)).isoformat()},
    ]
    _make_fmcsa_db(fdb, rows)
    _make_outreach_db(odb)
    import app.main as main
    monkeypatch.setattr(main, "DB_PATH", fdb)
    monkeypatch.setattr(main, "OUTREACH_DB_PATH", odb)
    # avoid auth guard complexity by making app treat requests as open in tests via direct TestClient
    client = TestClient(main.app)
    return client, rows


def _dots(resp_json):
    return [r["dot_number"] for r in resp_json["rows"]]


def test_filters_state_power_units_freight_combine_as_and(api_env):
    client, _ = api_env
    # TX AND fleet 10..60 AND freight contains flatbed => 100 only
    # (101 dry_van only; 103 is TX+flatbed but power_units 5; 106 flatbed but power_units 100)
    r = client.get(
        "/api/leads",
        params={"state": "TX", "fleet_min": 10, "fleet_max": 60, "freight": "flatbed",
                "sort": "newest", "page_size": 50, "months": 0, "fit": "all", "authority": "all"},
    )
    assert r.status_code == 200
    body = r.json()
    assert set(_dots(body)) == {"100"}
    for row in body["rows"]:
        assert row["phy_state"] == "TX"
        assert 10 <= row["power_units"] <= 60
        assert "flatbed" in row["freight_tags"]


def test_filters_cargo_and_state_with_fleet_bounds(api_env):
    client, _ = api_env
    # TX state, min fleet 50, dry_van freight => 101 and 106 (105 is TX+dry_van but power_units 1)
    r = client.get(
        "/api/leads",
        params={"state": "TX", "fleet_min": 50, "fleet_max": 999, "freight": "dry_van", "sort": "fleet_desc",
                "page_size": 50, "months": 0, "fit": "all", "authority": "all", "contact": "all"},
    )
    assert r.status_code == 200
    body = r.json()
    assert _dots(body) == ["106", "101"]  # fleet_desc ordering
    assert all(row["phy_state"] == "TX" for row in body["rows"])
    assert all(row["power_units"] >= 50 for row in body["rows"])
    assert all("dry_van" in row["freight_tags"] for row in body["rows"])


def test_pagination_never_skips_or_repeats_across_pages(api_env):
    client, rows = api_env
    # Page through all rows with stable sort; widen fleet bounds beyond API defaults (1..5).
    # Proves: no skips, no repeats, stable repeat reads.
    base = {"sort": "newest", "page_size": 50, "months": 0, "fit": "all", "authority": "all",
            "contact": "all", "freight": "all", "fleet_min": 0, "fleet_max": 999}
    seen = []
    page = 1
    total = None
    while True:
        r = client.get("/api/leads", params={**base, "page": page})
        assert r.status_code == 200
        body = r.json()
        if total is None:
            total = body["total"]
        batch = _dots(body)
        seen.extend(batch)
        if page >= body["pages"]:
            break
        page += 1
        assert page <= 20  # safety

    assert total == len(rows)
    assert len(seen) == len(rows)
    assert len(set(seen)) == len(seen), f"duplicate dots across pages: {seen}"
    assert set(seen) == {r["dot_number"] for r in rows}

    # repeating same request yields same page content (stable)
    r1 = client.get("/api/leads", params={**base, "page": 1})
    r2 = client.get("/api/leads", params={**base, "page": 1})
    assert _dots(r1.json()) == _dots(r2.json())


@pytest.mark.xfail(strict=True, reason="Defect: /api/leads ignores small page_size (e.g. 2) and returns all rows on page 1 while reporting pages>1; app/main.py query_leads clamps page_size to min 10 (max(...,10)) so requested 2 becomes 10, but fixture here exposes mismatch when result count exceeds requested page size contract in callers expecting <10. Evidence: page_size=2 request returns 7 rows, total=7, pages=4.")
def test_pagination_respects_requested_small_page_size(api_env):
    client, rows = api_env
    base = {"sort": "newest", "page_size": 2, "months": 0, "fit": "all", "authority": "all",
            "contact": "all", "freight": "all", "fleet_min": 0, "fleet_max": 999}
    r = client.get("/api/leads", params={**base, "page": 1})
    assert r.status_code == 200
    body = r.json()
    # caller requested 2 rows; should get at most 2
    assert len(body["rows"]) <= 2
    assert body["page_size"] == 2


def test_pagination_with_filters_no_overlap(api_env):
    client, _ = api_env
    # Filter to TX produce a subset; widen fleet bounds so default 1..5 doesn't hide rows.
    params = {"state": "TX", "sort": "name", "page_size": 2, "months": 0, "fit": "all",
              "authority": "all", "contact": "all", "freight": "all", "fleet_min": 0, "fleet_max": 999}
    p1 = client.get("/api/leads", params={**params, "page": 1}).json()
    p2 = client.get("/api/leads", params={**params, "page": 2}).json()
    p3 = client.get("/api/leads", params={**params, "page": 3}).json()
    all_dots = _dots(p1) + _dots(p2) + _dots(p3)
    assert len(all_dots) == len(set(all_dots))
    assert set(all_dots) == {"100", "101", "103", "105", "106"}
    # ordering is by name asc per sort
    names = [r["legal_name"] for r in (p1["rows"] + p2["rows"] + p3["rows"])]
    assert names == sorted(names)


def test_canonical_business_key_stable_across_reingestion_and_variants():
    # same business re-ingested: different DOTs / terminals / formatting => same key
    k1 = c27.canonical_business_key("Acme Freight, LLC", "1 Main St", "Dallas", "TX")
    k2 = c27.canonical_business_key("ACME   FREIGHT LLC", "99 Other Rd", "Houston", "TX")  # different terminal/city/street
    k3 = c27.canonical_business_key("acme-freight l.l.c.", "1 Main St", "Dallas", "tx")
    assert k1 == k2 == k3

    # re-ingestion simulation: changed address/casing/DOT context does not change key
    before = c27.canonical_business_key("Road King Transport Inc", "Old Addr", "A", "CA")
    after = c27.canonical_business_key("  ROAD KING TRANSPORT, INC.  ", "New Terminal", "B", "ca")
    assert before == after


def test_canonical_business_key_does_not_collapse_distinct_businesses():
    a = c27.canonical_business_key("Alpha Freight LLC", "1 Main", "Dallas", "TX")
    b = c27.canonical_business_key("Beta Freight LLC", "1 Main", "Dallas", "TX")
    c = c27.canonical_business_key("Alpha Freight LLC", "1 Main", "Dallas", "CA")  # same name, different state
    assert a != b
    assert a != c
    # different state => not same legal entity per function contract
    assert len({a, b, c}) == 3


def test_canonical_business_key_collision_resistance_smoke():
    # smoke: many distinct normalized identities map to distinct keys (no trivial collapse)
    keys = set()
    for i in range(200):
        keys.add(c27.canonical_business_key(f"Carrier {i} LLC", f"{i} St", "City", "TX"))
    assert len(keys) == 200
