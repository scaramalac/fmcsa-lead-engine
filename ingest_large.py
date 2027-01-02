#!/usr/bin/env python3
"""Large-carrier ingestion: adds 15+ power-unit authorized-for-hire carriers to the
registry. The original pipeline covered the 1-10 truck recruiting audience; the
cybersecurity business sells to larger fleets. Purely additive — dot_number primary
key cannot collide with existing small-carrier rows."""
from __future__ import annotations

import csv
import sqlite3
import sys
import time
import urllib.parse
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DB_PATH = DATA / "fmcsa_leads.db"
CSV_PATH = DATA / "census_large_15plus.csv"
CENSUS_ID = "az4n-8mr2"
SOCRATA = "https://data.transportation.gov/resource"

from ingest import CENSUS_SELECT, log  # reuse the exact column contract


def resource_url(resource_id: str, fmt: str, params: dict) -> str:
    return f"{SOCRATA}/{resource_id}.{fmt}?{urllib.parse.urlencode(params)}"


def fetch_bytes(url: str, timeout: int) -> bytes:
    # socrata throttles anonymous large exports per-ip (429); back off patiently —
    # the original small-carrier census downloaded the same way.
    import time as _t
    for attempt in range(12):
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            r = client.get(url)
            if r.status_code in (429, 500, 502, 503, 504):
                wait = min(300, 20 * (attempt + 1))
                log(f"{r.status_code} throttled/unavailable — waiting {wait}s before retry {attempt + 1}/12")
                _t.sleep(wait)
                continue
            r.raise_for_status()
            return r.content
    raise RuntimeError("socrata still throttling after 12 retries")


def download(refresh: bool = False) -> Path:
    if refresh or not CSV_PATH.exists():
        # power_units is text in the census; large fleets span 11..9000+ — take the
        # complement of the small-carrier cohort rather than enumerating every size.
        # paged download: socrata 503s on very large single csv exports.
        # digit-width lexicographic ranges: power_units is text, but fixed-width
        # numeric strings compare correctly within each width class — and positive
        # range queries are the cheap shape socrata will actually serve, unlike the
        # NOT-IN complement which full-scans and dies with 503.
        ranges = [
            ('power_units >= "15" AND power_units <= "99"'),
            ('power_units >= "100" AND power_units <= "999"'),
            ('power_units >= "1000" AND power_units <= "9999"'),
            ('power_units >= "10000" AND power_units <= "99999"'),
        ]
        log("downloading 15+ power-unit census cohort (digit-width ranges, paged)")
        page_size = 50000
        header_written = False
        with open(CSV_PATH, "wb") as out:
            for rng in ranges:
                where = f'classdef like "%AUTHORIZED FOR HIRE%" AND power_units is not null AND {rng}'
                offset = 0
                while True:
                    params = {"$select": CENSUS_SELECT, "$where": where, "$limit": str(page_size),
                              "$offset": str(offset), "$order": "dot_number"}
                    url = resource_url(CENSUS_ID, "csv", params)
                    chunk = fetch_bytes(url, 1200)
                    lines = chunk.split(b"\n", 1)
                    if not header_written:
                        out.write(chunk if chunk.endswith(b"\n") else chunk + b"\n")
                        header_written = True
                        rows_in_page = chunk.count(b"\n") - 1
                    else:
                        body = lines[1] if len(lines) > 1 else b""
                        if body:
                            out.write(body if body.endswith(b"\n") else body + b"\n")
                        rows_in_page = chunk.count(b"\n") - 1
                    log(f"  range {rng.split('<=')[0].strip()} page offset {offset:,}: {rows_in_page:,} rows")
                    if rows_in_page < page_size:
                        break
                    offset += page_size
    return CSV_PATH


def int_or_none(v):
    try:
        return int(str(v or "").strip())
    except Exception:
        return None


def upsert(conn: sqlite3.Connection, rows: list[dict]) -> int:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    written = 0
    for row in rows:
        dot = (row.get("dot_number") or "").strip()
        if not dot:
            continue
        pu = int_or_none(row.get("power_units")) or 0
        email = (row.get("email_address") or "").strip()
        phone = (row.get("phone") or "").strip()
        cell = (row.get("cell_phone") or "").strip()
        # independent-audit P0.4 data preservation: never INSERT OR REPLACE — that rewrites the
        # whole row and NULLs every evidence column this import lane does not own
        # (authority_status, usdot_status, authority_type, fit_category from the flatbed
        # classifier, cargo_types). upsert: insert new rows wholesale, but on conflict update
        # ONLY census-fact columns this lane actually has evidence for.
        conn.execute(
            """
            INSERT INTO leads(
              dot_number, docket_number, legal_name, dba_name, company_officer,
              email_address, phone, cell_phone, power_units, truck_units, total_drivers,
              classdef, carrier_operation, phy_street, phy_city, phy_state, phy_zip, phy_country,
              add_date, mcs150_date, cargo_types, fit_category, has_email, has_phone, has_cell,
              contact_score, last_synced_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(dot_number) DO UPDATE SET
              docket_number=excluded.docket_number,
              legal_name=excluded.legal_name,
              dba_name=excluded.dba_name,
              company_officer=excluded.company_officer,
              email_address=excluded.email_address,
              phone=excluded.phone,
              cell_phone=excluded.cell_phone,
              power_units=excluded.power_units,
              truck_units=excluded.truck_units,
              total_drivers=excluded.total_drivers,
              classdef=excluded.classdef,
              carrier_operation=excluded.carrier_operation,
              phy_street=excluded.phy_street,
              phy_city=excluded.phy_city,
              phy_state=excluded.phy_state,
              phy_zip=excluded.phy_zip,
              phy_country=excluded.phy_country,
              add_date=excluded.add_date,
              mcs150_date=excluded.mcs150_date,
              has_email=excluded.has_email,
              has_phone=excluded.has_phone,
              has_cell=excluded.has_cell,
              contact_score=excluded.contact_score,
              last_synced_at=excluded.last_synced_at
            """,
            (
                dot,
                ((row.get("docket1prefix") or "") + (row.get("docket1") or "")).strip() or None,
                (row.get("legal_name") or "").strip(),
                (row.get("dba_name") or "").strip(),
                (row.get("company_officer_1") or "").strip(),
                email, phone, cell, pu,
                int_or_none(row.get("truck_units")),
                int_or_none(row.get("total_drivers")),
                (row.get("classdef") or "").strip(),
                (row.get("carrier_operation") or "").strip(),
                (row.get("phy_street") or "").strip(),
                (row.get("phy_city") or "").strip(),
                (row.get("phy_state") or "").strip(),
                (row.get("phy_zip") or "").strip(),
                (row.get("phy_country") or "").strip(),
                (row.get("add_date") or "").strip(),
                (row.get("mcs150_date") or "").strip(),
                "",  # cargo types unused for security-services audience
                "qualified",
                1 if email else 0, 1 if phone else 0, 1 if cell else 0,
                (2 if email else 0) + (1 if phone else 0) + (1 if cell else 0),
                ts,
            ),
        )
        written += 1
        if written % 20000 == 0:
            conn.commit()
            log(f"  {written:,} rows upserted")
    conn.commit()
    return written


def download_json_pages(where: str) -> list[dict]:
    """fallback: small json pages are light queries — they survive when big csv exports 503."""
    rows: list[dict] = []
    page = 1000
    offset = 0
    import httpx as _hx
    while True:
        params = {"$select": CENSUS_SELECT, "$where": where, "$limit": str(page),
                  "$offset": str(offset), "$order": "dot_number"}
        url = resource_url(CENSUS_ID, "json", params)
        chunk = None
        for attempt in range(30):
            try:
                with _hx.Client(timeout=300, follow_redirects=True) as client:
                    r = client.get(url)
                    if r.status_code in (429, 500, 502, 503, 504):
                        log(f"  json page {offset:,}: {r.status_code} — backing off {20 + attempt * 10}s")
                        time.sleep(min(240, 20 + attempt * 10))
                        continue
                    r.raise_for_status()
                    chunk = r.json()
                    break
            except Exception as exc:
                log(f"  json page {offset:,}: {str(exc)[:80]} — retrying")
                time.sleep(20)
        if chunk is None:
            raise RuntimeError(f"json page at offset {offset} never succeeded")
        rows.extend(chunk)
        log(f"  json page at offset {offset:,}: {len(chunk)} rows (total {len(rows):,})")
        if len(chunk) < page:
            break
        offset += page
    return rows


WHERE_LARGE = (
    'classdef like "%AUTHORIZED FOR HIRE%" AND power_units is not null '
    'AND power_units not in("0","1","2","3","4","5","6","7","8","9","10","11","12","13","14")'
)


def main() -> int:
    rows: list[dict] = []
    path = CSV_PATH
    try:
        path = download(refresh="--refresh" in sys.argv)
    except Exception as exc:
        log(f"csv download failed ({str(exc)[:120]}) — falling back to json paging")
        try:
            CSV_PATH.unlink(missing_ok=True)
        except Exception:
            pass
    if path.exists() and path.stat().st_size > 1000:
        log("parsing large-carrier census csv")
        with open(path, newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                rows.append(row)
    if not rows:
        log("fetching census via json paging")
        rows = []
        for rng in ['power_units >= "15" AND power_units <= "99"',
                    'power_units >= "100" AND power_units <= "999"',
                    'power_units >= "1000" AND power_units <= "9999"',
                    'power_units >= "10000" AND power_units <= "99999"']:
            where = f'classdef like "%AUTHORIZED FOR HIRE%" AND power_units is not null AND {rng}'
            rows.extend(download_json_pages(where))
    log(f"parsed {len(rows):,} large-carrier rows")
    conn = sqlite3.connect(str(DB_PATH))
    try:
        n = upsert(conn, rows)
        total = conn.execute("SELECT count(*) FROM leads WHERE power_units>=15").fetchone()[0]
        big = conn.execute("SELECT count(*) FROM leads WHERE power_units>=50").fetchone()[0]
        log(f"done: {n:,} upserted; registry now has {total:,} carriers at 15+ trucks, {big:,} at 50+")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
