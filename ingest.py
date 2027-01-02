#!/usr/bin/env python3
"""FMCSA lead ingestion pipeline.

Builds a local SQLite lead universe from the public FMCSA Company Census and
legacy/MOTUS operating-authority history files.
"""
from __future__ import annotations

import argparse
import shutil
import csv
import io
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable

import httpx

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DB_PATH = ROOT / "data" / "fmcsa_leads.db"
BUILD_DB_PATH = ROOT / "data" / "fmcsa_leads.building.db"
CENSUS_ID = "az4n-8mr2"
MOTUS_AUTHHIST_ID = "yu5v-wbh6"
LEGACY_AUTHHIST_ID = "9mw4-x3tu"
SOCRATA = "https://data.transportation.gov/resource"

CENSUS_SELECT = ",".join([
    "dot_number", "add_date", "mcs150_date", "status_code", "carrier_operation",
    "phone", "cell_phone", "company_officer_1", "truck_units", "power_units",
    "total_drivers", "classdef", "legal_name", "dba_name", "phy_street", "phy_city",
    "phy_country", "phy_state", "phy_zip", "email_address",
    "crgo_genfreight", "crgo_household", "crgo_metalsheet", "crgo_motoveh",
    "crgo_drivetow", "crgo_logpole", "crgo_bldgmat", "crgo_mobilehome",
    "crgo_machlrg", "crgo_produce", "crgo_liqgas", "crgo_intermodal",
    "crgo_passengers", "crgo_oilfield", "crgo_livestock", "crgo_grainfeed",
    "crgo_coalcoke", "crgo_meat", "crgo_garbage", "crgo_usmail", "crgo_chem",
    "crgo_drybulk", "crgo_coldfood", "crgo_beverages", "crgo_paperprod",
    "crgo_utility", "crgo_farmsupp", "crgo_construct", "crgo_waterwell",
    "crgo_cargoothr", "crgo_cargoothr_desc", "docket1prefix", "docket1",
    "docket1_status_code",
])

CARGO_FIELDS = {
    "crgo_genfreight": "General Freight",
    "crgo_household": "Household Goods",
    "crgo_metalsheet": "Metal Sheets",
    "crgo_motoveh": "Motor Vehicles",
    "crgo_drivetow": "Driveaway/Towaway",
    "crgo_logpole": "Logs/Poles/Beams",
    "crgo_bldgmat": "Building Materials",
    "crgo_mobilehome": "Mobile Homes",
    "crgo_machlrg": "Large Machinery",
    "crgo_produce": "Produce",
    "crgo_liqgas": "Liquids/Gases",
    "crgo_intermodal": "Intermodal",
    "crgo_passengers": "Passengers",
    "crgo_oilfield": "Oilfield Equipment",
    "crgo_livestock": "Livestock",
    "crgo_grainfeed": "Grain/Feed",
    "crgo_coalcoke": "Coal/Coke",
    "crgo_meat": "Meat",
    "crgo_garbage": "Garbage/Refuse",
    "crgo_usmail": "US Mail",
    "crgo_chem": "Chemicals",
    "crgo_drybulk": "Dry Bulk",
    "crgo_coldfood": "Cold Food",
    "crgo_beverages": "Beverages",
    "crgo_paperprod": "Paper Products",
    "crgo_utility": "Utility",
    "crgo_farmsupp": "Farm Supplies",
    "crgo_construct": "Construction",
    "crgo_waterwell": "Water Well",
    "crgo_cargoothr": "Other Cargo",
}

FLATBED_STRONG = {"Metal Sheets", "Logs/Poles/Beams", "Large Machinery", "Oilfield Equipment", "Mobile Homes"}
FLATBED_GENERAL = {"Building Materials", "Construction"}
REEFER_CARGO = {"Cold Food", "Meat", "Produce"}
DRYVAN_CARGO = {"General Freight", "Beverages", "Paper Products"}

EXCLUDE_CARGO = {
    "Household Goods": "household_goods",
    "US Mail": "us_mail",
    "Motor Vehicles": "car_hauler",
    "Driveaway/Towaway": "towaway",
    "Garbage/Refuse": "garbage_refuse",
    "Coal/Coke": "coal_coke",
    "Grain/Feed": "grain_feed",
    "Dry Bulk": "dry_bulk",
    "Liquids/Gases": "liquid_gas",
    "Chemicals": "chemicals",
    "Passengers": "passengers",
    "Livestock": "livestock",
    "Intermodal": "intermodal",
}

EXCLUDE_NAME_PATTERNS = [
    (r"\bTOW(?:ING)?\b|WRECKER|RECOVERY|ROADSIDE|ROTATOR", "tow"),
    (r"\bDUMP\b|AGGREGATE|SAND\s+GRAVEL", "dump"),
    (r"HOT\s?SHOT|EXPEDITE(?:D)?", "hotshot"),
    (r"MOVERS?|MOVING|COURIER|LAST\s+MILE|DELIVERY", "moving_delivery"),
    (r"BOX\s+TRUCK", "box_truck"),
    (r"GRAIN|HOPPER|AGRIBUSINESS", "grain_hopper"),
    (r"AUTO\s+TRANS|CAR\s+HAUL|CAR\s+CARRIER|VEHICLE\s+TRANS|AUTO\s+CARR", "car_hauler"),
    (r"MUNICIPAL|CITY\s+OF|COUNTY\s+OF", "government"),
    (r"TANKER|TANK\s+LINE", "tanker"),
]


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def normalize_dot(value: str | None) -> str:
    s = re.sub(r"[^0-9]", "", value or "")
    return s.lstrip("0") or ("0" if s else "")


def parse_yyyymmdd(value: str | None) -> date | None:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%Y%m%d", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value[:10], fmt).date()
        except ValueError:
            pass
    return None


def iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def int_or_none(value) -> int | None:
    try:
        if value in (None, ""):
            return None
        return int(float(str(value)))
    except Exception:
        return None


def fetch_bytes(url: str, timeout: float = 180.0) -> bytes:
    with httpx.Client(follow_redirects=True, timeout=timeout) as client:
        r = client.get(url)
        r.raise_for_status()
        return r.content


def resource_url(dataset: str, fmt: str, params: dict[str, str]) -> str:
    return f"{SOCRATA}/{dataset}.{fmt}?{urllib.parse.urlencode(params)}"


def read_csv_rows(path_or_bytes) -> list[dict[str, str]]:
    if isinstance(path_or_bytes, (str, Path)):
        fh = open(path_or_bytes, newline="", encoding="utf-8-sig")
        close = True
    else:
        fh = io.StringIO(path_or_bytes.decode("utf-8-sig", errors="replace"))
        close = True
    try:
        return list(csv.DictReader(fh))
    finally:
        if close:
            fh.close()


def ensure_downloads(refresh: bool = False) -> None:
    DATA.mkdir(exist_ok=True)
    motus = DATA / "motus_authhist.csv"
    legacy = DATA / "legacy_authhist_2026.csv"
    if refresh or not motus.exists():
        log("Downloading MOTUS authority history")
        url = resource_url(MOTUS_AUTHHIST_ID, "csv", {"$limit": "2000000"})
        motus.write_bytes(fetch_bytes(url, 240))
    legacy_grants = DATA / "legacy_authhist_grants_all.csv"
    if not legacy_grants.exists():
        log("Downloading static legacy authority grant baseline")
        where = 'original_action_desc="GRANTED"'
        url = resource_url(LEGACY_AUTHHIST_ID, "csv", {"$where": where, "$limit": "2000000"})
        legacy_grants.write_bytes(fetch_bytes(url, 1200))
    if not legacy.exists() and not legacy_grants.exists():
        log("Downloading legacy 2026 authority history")
        where = 'orig_served_date like "%/2026" AND original_action_desc in("GRANTED","REINSTATED")'
        url = resource_url(LEGACY_AUTHHIST_ID, "csv", {"$where": where, "$limit": "100000"})
        legacy.write_bytes(fetch_bytes(url, 240))


def build_authority_index(wanted_dots: set[str] | None = None) -> dict[str, dict]:
    """Return best authority record by normalized DOT number."""
    records: dict[tuple[str, str], dict] = {}

    def rec_for(docket: str, dot: str, auth_type: str) -> dict | None:
        normalized_dot = normalize_dot(dot)
        if wanted_dots is not None and normalized_dot not in wanted_dots:
            return None
        key = (normalized_dot, (docket or "").strip())
        if key not in records:
            records[key] = {
                "dot_number": key[0],
                "docket_number": key[1],
                "op_auth_type": auth_type or "",
                "events": [],
                "grant_dates": [],
                "legacy_latest": None,
            }
        elif auth_type and not records[key].get("op_auth_type"):
            records[key]["op_auth_type"] = auth_type
        return records[key]

    log("Indexing MOTUS authority history")
    for row in read_csv_rows(DATA / "motus_authhist.csv"):
        rec = rec_for(row.get("docket_number", ""), row.get("usdot_number", ""), row.get("op_auth_type", ""))
        if rec is None:
            continue
        d = parse_yyyymmdd(row.get("status_change_date"))
        event = {
            "date": d,
            "status": row.get("op_auth_status", ""),
            "reason": row.get("reason", ""),
            "source": "motus",
        }
        rec["events"].append(event)
        if (row.get("reason") or "").strip().lower() == "granted" and d:
            rec["grant_dates"].append(d)

    legacy_grants_path = DATA / "legacy_authhist_grants_all.csv"
    legacy_path = legacy_grants_path if legacy_grants_path.exists() else DATA / "legacy_authhist_2026.csv"
    if legacy_path.exists():
        log(f"Indexing legacy authority history from {legacy_path.name}")
        for row in iter_csv_rows(legacy_path):
            rec = rec_for(row.get("docket_number", ""), row.get("dot_number", ""), row.get("mod_col_1", ""))
            if rec is None:
                continue
            original_date = parse_yyyymmdd(row.get("orig_served_date"))
            action = (row.get("original_action_desc") or "").strip().upper()
            if action == "GRANTED" and original_date:
                rec["grant_dates"].append(original_date)
            event_date = parse_yyyymmdd(row.get("disp_served_date") or row.get("orig_served_date"))
            compact = {
                "event_date": event_date,
                "original_action_desc": row.get("original_action_desc") or "",
                "orig_served_date": row.get("orig_served_date") or "",
                "disp_action_desc": row.get("disp_action_desc") or "",
                "disp_decided_date": row.get("disp_decided_date") or "",
                "disp_served_date": row.get("disp_served_date") or "",
            }
            prior = rec.get("legacy_latest")
            if event_date and (not prior or not prior.get("event_date") or event_date >= prior["event_date"]):
                rec["legacy_latest"] = compact

    by_dot: dict[str, list[dict]] = defaultdict(list)
    today = date.today()
    for rec in records.values():
        events = [e for e in rec["events"] if e.get("date")]
        events.sort(key=lambda e: e["date"])
        latest = events[-1] if events else None
        first_grant = min(rec["grant_dates"]) if rec["grant_dates"] else None
        status = latest["status"] if latest else ""
        reason = latest["reason"] if latest else ""
        last_event = latest["date"] if latest else None

        if not latest and rec.get("legacy_latest"):
            # Static legacy fallback. A GRANTED row with no final adverse action was active as of 2026-05-14.
            latest_legacy = rec["legacy_latest"]
            if latest_legacy:
                final_action = (latest_legacy.get("disp_action_desc") or "").upper()
                original_action = (latest_legacy.get("original_action_desc") or "").upper()
                if final_action:
                    if "REVOKE" in final_action:
                        status = "Revoked"
                    elif "SUSPEND" in final_action:
                        status = "Suspended"
                    elif "DISCONTINUED" in final_action:
                        status = "Discontinued"
                    elif "CANCEL" in final_action:
                        status = "Cancelled"
                    else:
                        status = "Active"
                    reason = final_action.title()
                    last_event = parse_yyyymmdd(latest_legacy.get("disp_served_date") or latest_legacy.get("disp_decided_date"))
                elif original_action == "GRANTED":
                    status = "Active"
                    reason = "Legacy granted, no final adverse action"
                    last_event = parse_yyyymmdd(latest_legacy.get("orig_served_date"))

        rec["first_grant_date"] = first_grant
        rec["latest_status"] = status
        rec["latest_reason"] = reason
        rec["last_event_date"] = last_event
        rec["authority_age_days"] = (today - first_grant).days if first_grant else None
        by_dot[rec["dot_number"]].append(rec)

    # Prefer active property-carrier authority, then any property authority, then newest grant.
    def score(rec: dict):
        auth_type = (rec.get("op_auth_type") or "").lower()
        property_carrier = "motor carrier of property" in auth_type or "motor property" in auth_type
        excluded_type = "broker" in auth_type or "freight forwarder" in auth_type
        active = (rec.get("latest_status") or "").lower() == "active"
        grant = rec.get("first_grant_date") or date.min
        return (int(property_carrier and not excluded_type), int(active), grant.toordinal())

    return {dot: max(vals, key=score) for dot, vals in by_dot.items()}


def cargo_list(row: dict[str, str]) -> list[str]:
    vals = [label for field, label in CARGO_FIELDS.items() if (row.get(field) or "").strip().upper() == "X"]
    other = (row.get("crgo_cargoothr_desc") or "").strip()
    if other and other.upper() not in {"UNSPECIFIED", "NONE"}:
        vals.append(other.title())
    return vals


def classify(row: dict[str, str]) -> tuple[list[str], list[str], str]:
    cargo = set(cargo_list(row))
    name = f"{row.get('legal_name','')} {row.get('dba_name','')}".upper()

    exclusions = []
    for label, tag in EXCLUDE_CARGO.items():
        if label in cargo:
            exclusions.append(tag)
    for pattern, tag in EXCLUDE_NAME_PATTERNS:
        if re.search(pattern, name):
            exclusions.append(tag)
    exclusions = sorted(set(exclusions))

    tags = []
    if re.search(r"FLATBED|STEP\s+DECK|LOWBOY|\bRGN\b|HEAVY\s+HAUL|OPEN\s+DECK|OVERSIZE", name):
        tags.append("name_flatbed")
    if re.search(r"REEFER|REFRIGERATED|COLD\s+CHAIN|TEMP\s+CONTROL|PRODUCE", name):
        tags.append("name_reefer")
    if re.search(r"POWER\s+ONLY|DRAYAGE|CONTAINER", name):
        tags.append("name_power_only")
    if cargo & FLATBED_STRONG:
        tags.append("cargo_flatbed_strong")
    if cargo & REEFER_CARGO:
        tags.append("cargo_reefer")
    if cargo & FLATBED_GENERAL:
        tags.append("cargo_flatbed_general")
    if cargo & {"Beverages", "Paper Products"}:
        tags.append("cargo_dry_van")
    if cargo == {"General Freight"} or ("General Freight" in cargo and not (cargo & (FLATBED_STRONG | REEFER_CARGO))):
        tags.append("cargo_power_only_or_dry_van")
    tags = sorted(set(tags))

    # fit requires a positive FLATBED/step-deck signal — operator directive Dec 31:
    # all outreach leads must be flatbed-signal only. Anti-signals (power-only, reefer,
    # dry-van cargo) never qualify a lead on their own, and neither does ambiguous
    # General Freight. Previously ANY tag qualified — including cargo_power_only_or_dry_van
    # — and ANY name_ tag was high_confidence, including the power-only anti-signal.
    if exclusions:
        fit = "excluded"
    elif "name_flatbed" in tags:
        fit = "high_confidence"
    elif "cargo_flatbed_strong" in tags or "cargo_flatbed_general" in tags:
        fit = "qualified"
    else:
        fit = "unclassified"
    return tags, exclusions, fit


def create_schema(conn: sqlite3.Connection, reset: bool = False) -> None:
    if reset:
        conn.execute("DROP TABLE IF EXISTS leads")
    conn.execute("""
    CREATE TABLE IF NOT EXISTS leads (
      dot_number TEXT PRIMARY KEY,
      docket_number TEXT,
      legal_name TEXT,
      dba_name TEXT,
      company_officer TEXT,
      email_address TEXT,
      phone TEXT,
      cell_phone TEXT,
      power_units INTEGER,
      truck_units INTEGER,
      total_drivers INTEGER,
      classdef TEXT,
      carrier_operation TEXT,
      phy_street TEXT,
      phy_city TEXT,
      phy_state TEXT,
      phy_zip TEXT,
      phy_country TEXT,
      add_date TEXT,
      mcs150_date TEXT,
      authority_grant_date TEXT,
      authority_status TEXT,
      usdot_status TEXT,
      authority_type TEXT,
      authority_reason TEXT,
      authority_last_event_date TEXT,
      qualifying_date TEXT,
      qualifying_source TEXT,
      authority_age_days INTEGER,
      dot_age_days INTEGER,
      cargo_types TEXT,
      freight_tags TEXT,
      exclusion_tags TEXT,
      fit_category TEXT,
      has_email INTEGER,
      has_phone INTEGER,
      has_cell INTEGER,
      contact_score INTEGER,
      last_synced_at TEXT
    )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_qualifying ON leads(qualifying_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_state ON leads(phy_state)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_fleet ON leads(power_units)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_fit ON leads(fit_category)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_authority_status ON leads(authority_status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_country_state ON leads(phy_country, phy_state)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_contact ON leads(has_email, has_phone, has_cell)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_core ON leads(power_units, qualifying_date)")
    conn.execute("""
    CREATE TABLE IF NOT EXISTS status_history (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      dot_number TEXT NOT NULL,
      field TEXT NOT NULL,
      old_value TEXT,
      new_value TEXT,
      changed_at TEXT NOT NULL
    )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_status_history_dot ON status_history(dot_number)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_status_history_date ON status_history(changed_at)")
    conn.execute("""
    CREATE TABLE IF NOT EXISTS ingestion_runs (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      started_at TEXT,
      finished_at TEXT,
      census_rows INTEGER,
      authority_rows INTEGER,
      leads_written INTEGER,
      notes TEXT
    )
    """)
    conn.commit()


def census_where_for_recent(cutoff: date) -> str:
    cutoff_s = cutoff.strftime("%Y%m%d")
    return (
        'power_units in("1","2","3","4","5") '
        'AND classdef like "%AUTHORIZED FOR HIRE%" '
        f'AND add_date >= "{cutoff_s}"'
    )


def iter_csv_rows(path: Path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        yield from csv.DictReader(fh)


def download_recent_census(cutoff: date, refresh: bool) -> list[dict[str, str]]:
    path = DATA / "census_newdot_9m.csv"
    if refresh or not path.exists():
        log("Downloading recent-DOT census cohort")
        url = resource_url(CENSUS_ID, "csv", {
            "$select": CENSUS_SELECT,
            "$where": census_where_for_recent(cutoff),
            "$limit": "150000",
        })
        path.write_bytes(fetch_bytes(url, 300))
    rows = read_csv_rows(path)
    log(f"Loaded {len(rows):,} recent-DOT census rows")
    return rows


def census_where_full() -> str:
    return (
        'power_units in("1","2","3","4","5","6","7","8","9","10") '
        'AND classdef like "%AUTHORIZED FOR HIRE%"'
    )


def download_full_census(refresh: bool) -> Path:
    path = DATA / "census_active_auth_hire_1_10.csv"
    if refresh or not path.exists():
        log("Downloading full active authorized-for-hire census cohort")
        url = resource_url(CENSUS_ID, "csv", {
            "$select": CENSUS_SELECT,
            "$where": census_where_full(),
            "$limit": "3000000",
        })
        path.write_bytes(fetch_bytes(url, 1200))
    return path


def fetch_census_batch(dot_numbers: list[str]) -> list[dict]:
    nums = ",".join(f'"{x}"' for x in dot_numbers)
    params = {
        "$select": CENSUS_SELECT,
        "$where": f"dot_number in({nums})",
        "$limit": str(len(dot_numbers) + 20),
    }
    url = resource_url(CENSUS_ID, "json", params)
    with httpx.Client(follow_redirects=True, timeout=90) as client:
        r = client.get(url)
        if r.status_code >= 400:
            raise RuntimeError(f"Socrata batch failed {r.status_code}: {r.text[:300]}")
        return r.json()


def fetch_authority_census_rows(candidate_dots: Iterable[str], existing: set[str]) -> list[dict]:
    dots = sorted(set(normalize_dot(x) for x in candidate_dots if normalize_dot(x)) - existing)
    if not dots:
        return []
    log(f"Fetching census rows for {len(dots):,} authority-only DOTs")
    rows: list[dict] = []
    batch_size = 150
    batches = [dots[i:i + batch_size] for i in range(0, len(dots), batch_size)]

    def one(batch):
        for attempt in range(3):
            try:
                return fetch_census_batch(batch)
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(1 + attempt)

    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(one, batch): batch for batch in batches}
        done = 0
        for fut in as_completed(futs):
            try:
                rows.extend(fut.result() or [])
            except Exception as e:
                log(f"Warning: batch failed: {e}")
            done += 1
            if done % 10 == 0 or done == len(futs):
                log(f"Authority census batches: {done}/{len(futs)}")
    log(f"Loaded {len(rows):,} authority-only census rows")
    return rows


def normalize_authority_status(status: str | None) -> str:
    s = (status or "").strip()
    u = s.upper()
    if u == "A":
        return "Active"
    if u == "I":
        return "Inactive"
    if u == "P":
        return "Pending"
    canonical = {
        "ACTIVE": "Active", "INACTIVE": "Inactive", "PENDING": "Pending",
        "REVOKED": "Revoked", "SUSPENDED": "Suspended", "WITHDRAWN": "Withdrawn",
        "OUT OF SERVICE": "Out of service", "NONE": "None",
    }
    if u in canonical:
        return canonical[u]
    return s


def prepare_lead(row: dict, auth: dict | None, today: date) -> dict:
    dot = normalize_dot(row.get("dot_number"))
    add_d = parse_yyyymmdd(row.get("add_date"))
    mcs_d = parse_yyyymmdd(row.get("mcs150_date"))
    grant_d = auth.get("first_grant_date") if auth else None
    candidates = [(d, "dot") for d in [add_d] if d] + [(d, "authority") for d in [grant_d] if d]
    qualifying_date, qualifying_source = max(candidates, key=lambda x: x[0]) if candidates else (None, "unknown")
    authority_age = (today - grant_d).days if grant_d else None
    dot_age = (today - add_d).days if add_d else None
    tags, exclusions, fit = classify(row)
    email = (row.get("email_address") or "").strip()
    phone = re.sub(r"\D", "", row.get("phone") or "")
    cell = re.sub(r"\D", "", row.get("cell_phone") or "")
    has_email = int(bool(email))
    has_phone = int(bool(phone))
    has_cell = int(bool(cell))
    contact_score = has_email * 2 + has_phone + has_cell * 2
    cargo = cargo_list(row)

    docket = ""
    if auth:
        docket = auth.get("docket_number") or ""
    if not docket and row.get("docket1prefix") and row.get("docket1"):
        docket = f"{row.get('docket1prefix')}{row.get('docket1')}"

    return {
        "dot_number": dot,
        "docket_number": docket,
        "legal_name": (row.get("legal_name") or "").strip(),
        "dba_name": (row.get("dba_name") or "").strip(),
        "company_officer": (row.get("company_officer_1") or "").strip(),
        "email_address": email.lower(),
        "phone": phone,
        "cell_phone": cell,
        "power_units": int_or_none(row.get("power_units")),
        "truck_units": int_or_none(row.get("truck_units")),
        "total_drivers": int_or_none(row.get("total_drivers")),
        "classdef": row.get("classdef") or "",
        "carrier_operation": row.get("carrier_operation") or "",
        "phy_street": row.get("phy_street") or "",
        "phy_city": row.get("phy_city") or "",
        "phy_state": row.get("phy_state") or "",
        "phy_zip": row.get("phy_zip") or "",
        "phy_country": row.get("phy_country") or "",
        "add_date": iso(add_d),
        "mcs150_date": iso(mcs_d),
        "authority_grant_date": iso(grant_d),
        "authority_status": normalize_authority_status(row.get("docket1_status_code") or (auth or {}).get("latest_status") or ""),
        "usdot_status": normalize_authority_status(row.get("status_code") or ""),
        "authority_type": (auth or {}).get("op_auth_type") or "",
        "authority_reason": (auth or {}).get("latest_reason") or "",
        "authority_last_event_date": iso((auth or {}).get("last_event_date")),
        "qualifying_date": iso(qualifying_date),
        "qualifying_source": qualifying_source,
        "authority_age_days": authority_age,
        "dot_age_days": dot_age,
        "cargo_types": json.dumps(cargo),
        "freight_tags": json.dumps(tags),
        "exclusion_tags": json.dumps(exclusions),
        "fit_category": fit,
        "has_email": has_email,
        "has_phone": has_phone,
        "has_cell": has_cell,
        "contact_score": contact_score,
        "last_synced_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }


def write_leads(conn: sqlite3.Connection, leads: list[dict]) -> int:
    cols = list(leads[0].keys()) if leads else []
    if not cols:
        return 0
    placeholders = ",".join("?" for _ in cols)
    sql = f"INSERT OR REPLACE INTO leads ({','.join(cols)}) VALUES ({placeholders})"
    conn.executemany(sql, [[lead.get(c) for c in cols] for lead in leads])
    conn.commit()
    return len(leads)


def run_ingest(months: int = 9, refresh: bool = False, include_authority_only: bool = True, scope: str = "full") -> None:
    started = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    DATA.mkdir(exist_ok=True)
    ensure_downloads(refresh=refresh)
    cutoff = date.today() - timedelta(days=round(months * 30.4))
    today = date.today()

    census_path = None
    wanted_dots = None
    if scope == "full":
        census_path = download_full_census(refresh=refresh)
        log("Scanning census DOT numbers before authority indexing")
        wanted_dots = {
            normalize_dot(row.get("dot_number"))
            for row in iter_csv_rows(census_path)
            if normalize_dot(row.get("dot_number"))
        }
        log(f"Scanning authority history for {len(wanted_dots):,} census DOT numbers")
        row_iter = iter_csv_rows(census_path)
    else:
        recent_rows = download_recent_census(cutoff, refresh=refresh)
        row_iter = iter(recent_rows)

    authority_index = build_authority_index(wanted_dots=wanted_dots)
    log(f"Authority index contains {len(authority_index):,} DOT numbers")

    if BUILD_DB_PATH.exists():
        BUILD_DB_PATH.unlink()
    conn = sqlite3.connect(BUILD_DB_PATH)
    create_schema(conn, reset=True)
    written = 0
    census_seen: set[str] = set()
    census_count = 0
    batch: list[dict] = []

    def flush() -> None:
        nonlocal written, batch
        if batch:
            written += write_leads(conn, batch)
            log(f"Wrote {written:,} leads")
            batch = []

    if scope == "full":
        log("Streaming full census cohort into SQLite")

    for row in row_iter:
        dot = normalize_dot(row.get("dot_number"))
        if not dot or dot in census_seen:
            continue
        power_units = int_or_none(row.get("power_units"))
        if power_units is None or power_units > 10:
            continue
        census_seen.add(dot)
        census_count += 1
        batch.append(prepare_lead(row, authority_index.get(dot), today))
        if len(batch) >= 5000:
            flush()

    # In recent-only mode, supplement the DOT-age cohort with carriers whose DOT is older
    # but whose first known authority grant is inside the selected window. Full mode already
    # includes these rows because it does not filter by ADD_DATE.
    if scope != "full" and include_authority_only:
        candidate_dots = []
        for dot, auth in authority_index.items():
            grant = auth.get("first_grant_date")
            auth_type = (auth.get("op_auth_type") or "").lower()
            if grant and grant >= cutoff and "broker" not in auth_type and "freight forwarder" not in auth_type:
                candidate_dots.append(dot)
        for row in fetch_authority_census_rows(candidate_dots, census_seen):
            dot = normalize_dot(row.get("dot_number"))
            if not dot or dot in census_seen:
                continue
            power_units = int_or_none(row.get("power_units"))
            if power_units is None or power_units > 10:
                continue
            census_seen.add(dot)
            census_count += 1
            batch.append(prepare_lead(row, authority_index.get(dot), today))
            if len(batch) >= 5000:
                flush()

    flush()
    finished = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    conn.execute(
        "INSERT INTO ingestion_runs(started_at,finished_at,census_rows,authority_rows,leads_written,notes) VALUES(?,?,?,?,?,?)",
        (started, finished, census_count, len(authority_index), written, f"scope={scope}; months={months}; cutoff={cutoff.isoformat()}"),
    )
    conn.commit()
    counts = conn.execute("SELECT fit_category,count(*) FROM leads GROUP BY fit_category").fetchall()
    # status history: diff old database against the new build before swapping
    try:
        if DB_PATH.exists():
            conn.execute("ATTACH DATABASE ? AS olddb", (str(DB_PATH),))
            old_cols = [r[1] for r in conn.execute("PRAGMA olddb.table_info(leads)").fetchall()]
            ts_now = datetime.utcnow().isoformat(timespec="seconds") + "Z"
            try:
                conn.execute(
                    "INSERT INTO status_history(dot_number,field,old_value,new_value,changed_at) "
                    "SELECT dot_number,field,old_value,new_value,changed_at FROM olddb.status_history"
                )
                conn.commit()
            except Exception:
                pass
            if "usdot_status" in old_cols:
                conn.execute(
                    "INSERT INTO status_history(dot_number,field,old_value,new_value,changed_at) "
                    "SELECT n.dot_number,'usdot_status',o.usdot_status,n.usdot_status,? "
                    "FROM leads n JOIN olddb.leads o ON o.dot_number=n.dot_number "
                    "WHERE coalesce(n.usdot_status,'') != coalesce(o.usdot_status,'')", (ts_now,))
            if "authority_status" in old_cols:
                conn.execute(
                    "INSERT INTO status_history(dot_number,field,old_value,new_value,changed_at) "
                    "SELECT n.dot_number,'authority_status',o.authority_status,n.authority_status,? "
                    "FROM leads n JOIN olddb.leads o ON o.dot_number=n.dot_number "
                    "WHERE coalesce(n.authority_status,'') != coalesce(o.authority_status,'')", (ts_now,))
            n_hist = conn.execute("SELECT count(*) FROM status_history").fetchone()[0]
            conn.commit()
            log(f"Status history: {n_hist:,} recorded changes")
    except Exception as exc:
        log(f"WARNING: status history diff failed: {exc}")
    try:
        t0 = time.time()
        conn.execute("DROP TABLE IF EXISTS leads_fts")
        conn.execute("CREATE VIRTUAL TABLE leads_fts USING fts5(legal_name, dba_name, dot_number, docket_number, email_address, phone, cell_phone, company_officer)")
        conn.execute(
            "INSERT INTO leads_fts(rowid, legal_name, dba_name, dot_number, docket_number, email_address, phone, cell_phone, company_officer) "
            "SELECT rowid, coalesce(legal_name,''), coalesce(dba_name,''), coalesce(dot_number,''), coalesce(docket_number,''), coalesce(email_address,''), coalesce(phone,''), coalesce(cell_phone,''), coalesce(company_officer,'') FROM leads"
        )
        conn.commit()
        log(f"FTS index rebuilt in {time.time()-t0:.0f}s")
    except Exception as exc:
        log(f"WARNING: FTS rebuild failed: {exc}")
    # independent-audit P0.4 data preservation: the build-and-replace design must not ERASE
    # carriers the refresh simply did not see (absent from this census export, filtered by
    # scope, or dropped by a partial download). carriers are evidence — merge-forward every
    # pre-existing row the new build does not contain before the replace.
    preserved = 0
    try:
        if DB_PATH.exists():
            try:
                conn.execute("DETACH DATABASE olddb")
            except Exception:
                pass
            conn.execute("ATTACH DATABASE ? AS olddb", (str(DB_PATH),))
            cur = conn.execute(
                "INSERT OR IGNORE INTO leads SELECT * FROM olddb.leads WHERE dot_number NOT IN (SELECT dot_number FROM leads)"
            )
            preserved = cur.rowcount or 0
            try:
                conn.execute("DETACH DATABASE olddb")
            except Exception:
                pass
            conn.commit()
            if preserved:
                log(f"Preserved {preserved:,} pre-existing carriers absent from this refresh")
    except Exception as exc:
        log(f"WARNING: cohort preservation failed: {exc}")
    conn.close()
    os.replace(BUILD_DB_PATH, DB_PATH)
    log(f"Wrote {written:,} leads to {DB_PATH}")
    log(f"Fit distribution: {dict(counts)}")
    # rebuild normalized email -> carrier count table in the outreach db (indexed filing-agent lookups)
    try:
        outreach_db = DB_PATH.parent / "outreach.db"
        if outreach_db.exists():
            oc = sqlite3.connect(str(outreach_db), timeout=30)
            oc.execute("CREATE TABLE IF NOT EXISTS email_carrier_counts (email TEXT PRIMARY KEY, carriers INTEGER NOT NULL DEFAULT 0, rebuilt_at TEXT)")
            try:
                oc.execute("ATTACH DATABASE ? AS fmcsa", (str(DB_PATH),))
                oc.execute("DELETE FROM email_carrier_counts")
                oc.execute(
                    "INSERT INTO email_carrier_counts(email,carriers,rebuilt_at) "
                    "SELECT lower(trim(email_address)), count(*), datetime('now') FROM fmcsa.leads "
                    "WHERE email_address IS NOT NULL AND trim(email_address) != '' GROUP BY lower(trim(email_address))"
                )
                oc.commit()
                n = oc.execute("SELECT count(*) FROM email_carrier_counts").fetchone()[0]
                log(f"Rebuilt email_carrier_counts: {n:,} rows")
            finally:
                oc.close()
    except Exception as exc:
        log(f"WARNING: email_carrier_counts rebuild failed: {exc}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--months", type=int, default=9)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--no-authority-only", action="store_true")
    parser.add_argument("--scope", choices=["full", "recent"], default="full")
    parser.add_argument("--source-dir", type=str, default="", help="read census/authority CSVs from this local directory instead of downloading")
    args = parser.parse_args()
    if args.source_dir:
        srcdir = Path(args.source_dir)
        if not srcdir.is_dir():
            log(f"ERROR: --source-dir {args.source_dir} is not a directory")
            raise SystemExit(2)
        copied = 0
        for f in sorted(srcdir.glob("*.csv")):
            shutil.copy2(f, DATA / f.name)
            log(f"source-dir: using local file {f.name}")
            copied += 1
        if copied == 0:
            log(f"ERROR: --source-dir {args.source_dir} contains no CSV files")
            raise SystemExit(2)
        args.refresh = False
    try:
        run_ingest(months=args.months, refresh=args.refresh, include_authority_only=not args.no_authority_only, scope=args.scope)
    except Exception as e:
        log(f"ERROR: {e}")
        raise
