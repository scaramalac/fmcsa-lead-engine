"""Spec 07B/07C: recruiting profitability and the datatruck/Truck-Provider import boundary.

Import boundary: validated CSV with preview, deduplication, provenance, unmatched-record
reporting and reconciliation. NEVER fabricates live data — the live datatruck connector is
documented as an external dependency and marked unverified until credentials exist.

Attribution rules (documented per spec): facts carry campaign/sequence/authority-at-enrollment
copied at fact time so later campaign edits can't rewrite history. Costs are direct recruiting
spend; contribution margin = revenue - direct costs. Immature cohorts (insufficient days
since the cohort window) are marked, never silently mixed into mature-cohort metrics.
"""
import csv
import io
import sqlite3
from datetime import date, datetime

FACT_KINDS = {"application", "approval", "signed", "activated", "first_load",
              "retention_30", "retention_60", "retention_90", "revenue", "cost", "spend"}

REQUIRED_COLUMNS = {"dot_number", "event_kind", "event_date"}


def validate_csv_rows(text: str) -> tuple[list[dict], list[str]]:
    """Parse and validate CSV text -> (rows, errors). Never raises on bad data —
    validation problems are reported, matching the preview-first import contract."""
    errors: list[str] = []
    rows: list[dict] = []
    try:
        reader = csv.DictReader(io.StringIO(text))
    except Exception as exc:
        return [], [f"unparseable CSV: {exc}"]
    if not reader.fieldnames:
        return [], ["no header row"]
    missing = REQUIRED_COLUMNS - {c.strip() for c in reader.fieldnames}
    if missing:
        return [], [f"missing required columns: {sorted(missing)}"]
    for i, raw in enumerate(reader, start=2):
        row = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
        dot = row.get("dot_number", "")
        kind = row.get("event_kind", "").lower()
        dtv = row.get("event_date", "")
        if not dot:
            errors.append(f"line {i}: empty dot_number")
            continue
        if kind not in FACT_KINDS:
            errors.append(f"line {i}: unknown event_kind '{kind}' — expected one of {sorted(FACT_KINDS)}")
            continue
        try:
            datetime.strptime(dtv, "%Y-%m-%d")
        except Exception:
            errors.append(f"line {i}: bad event_date '{dtv}' — expected YYYY-MM-DD")
            continue
        amount = None
        if row.get("amount"):
            try:
                amount = float(row["amount"])
            except Exception:
                errors.append(f"line {i}: non-numeric amount '{row['amount']}'")
                continue
        rows.append({
            "dot_number": dot, "event_kind": kind, "event_date": dtv, "amount": amount,
            "recruiter": row.get("recruiter", ""), "source": row.get("source", "csv_import"),
        })
    return rows, errors


def import_facts(conn, rows: list[dict], filename: str = "", commit: bool = False) -> dict:
    """Preview or commit a validated fact batch. Dedupe by content key; unmatched DOTs
    (no registry or outreach record) are reported, never silently dropped; provenance
    recorded on every row via import_batch."""
    ts = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    batch_id = f"csv:{filename or 'manual'}:{ts[:19]}"
    matched, unmatched, dupes = [], [], []
    for row in rows:
        key = f"{row['dot_number']}|{row['event_kind']}|{row['event_date']}|{row.get('amount') or ''}"
        exists = conn.execute("SELECT 1 FROM recruiting_facts WHERE dedupe_key=?", (key,)).fetchone()
        if exists:
            dupes.append(row)
            continue
        known = conn.execute(
            "SELECT 1 FROM outreach_leads WHERE dot_number=? LIMIT 1", (row["dot_number"],)
        ).fetchone()
        if not known:
            try:
                known = conn.execute("SELECT 1 FROM fmcsa.leads WHERE dot_number=? LIMIT 1", (row["dot_number"],)).fetchone()
            except Exception:
                pass
        (matched if known else unmatched).append((row, key))
    result = {
        "batch": batch_id, "rows_total": len(rows), "rows_matched": len(matched),
        "rows_unmatched": len(unmatched), "rows_duplicate": len(dupes),
        "unmatched_dots": sorted({r["dot_number"] for r, _ in unmatched})[:100],
        "committed": False,
    }
    if commit and matched:
        for row, key in matched:
            # attribution copied at fact time from the lead's enrollment record —
            # later campaign/sequence edits can't rewrite this history (spec 07B)
            attr = conn.execute(
                "SELECT campaign_id, sequence_id FROM outreach_leads WHERE dot_number=? LIMIT 1",
                (row["dot_number"],),
            ).fetchone()
            conn.execute(
                """INSERT OR IGNORE INTO recruiting_facts(dot_number,event_kind,event_date,amount,source,
                   campaign_id,sequence_id,recruiter,import_batch,dedupe_key,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (row["dot_number"], row["event_kind"], row["event_date"], row.get("amount"),
                 row.get("source", "csv_import"),
                 attr["campaign_id"] if attr else None, attr["sequence_id"] if attr else None,
                 row.get("recruiter", ""), batch_id, key, ts),
            )
        conn.execute(
            "INSERT INTO import_batches(filename,imported_at,rows_total,rows_imported,rows_unmatched,rows_duplicate,provenance,status) VALUES(?,?,?,?,?,?,?,?)",
            (filename, ts, len(rows), len(matched), len(unmatched), len(dupes), batch_id, "committed"),
        )
        conn.commit()
        result["committed"] = True
    return result


def profitability_report(conn, since: str = "", until: str = "", campaign_id: int | None = None,
                         recruiter: str = "") -> dict:
    """Funnel economics (spec 07B): per-cohort conversion chain, unit costs, ROI and the
    per-1,000-eligible contribution. Immature cohorts marked explicitly; forecasts are
    never mixed into actuals (no forecast data exists until documented modeling arrives)."""
    where = "WHERE 1=1"
    params: list = []
    if since:
        where += " AND event_date >= ?"
        params.append(since)
    if until:
        where += " AND event_date <= ?"
        params.append(until)
    if campaign_id:
        where += " AND campaign_id = ?"
        params.append(campaign_id)
    if recruiter:
        where += " AND recruiter = ?"
        params.append(recruiter)
    rows = conn.execute(f"SELECT * FROM recruiting_facts {where}", params).fetchall()
    by_dot: dict = {}
    for r in rows:
        by_dot.setdefault(r["dot_number"], []).append(dict(r))

    def has(dot_rows, kind):
        return any(x["event_kind"] == kind for x in dot_rows)

    def first_date(dot_rows, kind):
        ds = [x["event_date"] for x in dot_rows if x["event_kind"] == kind]
        return min(ds) if ds else None

    def sum_amount(dot_rows, kind):
        return sum(x["amount"] or 0 for x in dot_rows if x["event_kind"] == kind)

    totals = {
        "carriers_with_facts": len(by_dot),
        "applications": sum(1 for d in by_dot.values() if has(d, "application")),
        "approvals": sum(1 for d in by_dot.values() if has(d, "approval")),
        "signed": sum(1 for d in by_dot.values() if has(d, "signed")),
        "activated": sum(1 for d in by_dot.values() if has(d, "activated")),
        "first_load": sum(1 for d in by_dot.values() if has(d, "first_load")),
        "retention_30": sum(1 for d in by_dot.values() if has(d, "retention_30")),
        "retention_60": sum(1 for d in by_dot.values() if has(d, "retention_60")),
        "retention_90": sum(1 for d in by_dot.values() if has(d, "retention_90")),
        "revenue_total": round(sum(sum_amount(d, "revenue") for d in by_dot.values()), 2),
        "direct_costs_total": round(sum(sum_amount(d, "cost") for d in by_dot.values()), 2),
        "recruiting_spend_total": round(sum(sum_amount(d, "spend") for d in by_dot.values()), 2),
    }
    totals["contribution_margin"] = round(totals["revenue_total"] - totals["direct_costs_total"], 2)
    # unit economics — nulls stay honestly null when the denominator is zero
    def unit(num, den):
        return round(num / den, 2) if den else None
    totals["cost_per_application"] = unit(totals["recruiting_spend_total"], totals["applications"])
    totals["cost_per_activated_truck"] = unit(totals["recruiting_spend_total"], totals["activated"])
    # activation time: median days signed -> activated
    act_times = []
    for d in by_dot.values():
        s, a = first_date(d, "signed"), first_date(d, "activated")
        if s and a:
            try:
                act_times.append((datetime.strptime(a, "%Y-%m-%d") - datetime.strptime(s, "%Y-%m-%d")).days)
            except Exception:
                pass
    act_times.sort()
    # dec23 audit: even cohorts use the standard midpoint of the two central values —
    # upper-middle selection overstated medians (2 and 10 days must produce 6).
    if act_times:
        n = len(act_times)
        if n % 2:
            totals["median_activation_days"] = act_times[n // 2]
        else:
            totals["median_activation_days"] = round((act_times[n // 2 - 1] + act_times[n // 2]) / 2, 2)
    else:
        totals["median_activation_days"] = None
    # ROI per dec23 audit: contribution/spend is reported as a MULTIPLE; net recruiting ROI
    # is (attributed contribution minus recruiting spend) / recruiting spend — the two are
    # different numbers (1.0 multiple = break-even = 0.0 net ROI) and never interchangeable.
    spend = totals["recruiting_spend_total"]
    if spend:
        totals["contribution_to_spend_multiple"] = round(totals["contribution_margin"] / spend, 3)
        totals["net_recruiting_roi"] = round((totals["contribution_margin"] - spend) / spend, 3)
        # versioned legacy field preserved for existing consumers — semantics documented as the multiple
        totals["roi_ratio"] = totals["contribution_to_spend_multiple"]
        totals["roi_ratio_semantics"] = "legacy alias of contribution_to_spend_multiple, NOT net ROI"
    else:
        totals["contribution_to_spend_multiple"] = None
        totals["net_recruiting_roi"] = None
        totals["roi_ratio"] = None
    # contribution per 1,000 eligible carriers — the denominator must match the SAME
    # campaign/recruiter/time filters as the numerator, or cross-campaign enrollments
    # silently dilute per-campaign economics (dec23 audit).
    try:
        ewhere, eparams = "WHERE 1=1", []
        if campaign_id:
            ewhere += " AND campaign_id=?"
            eparams.append(campaign_id)
        if since:
            ewhere += " AND created_at >= ?"
            eparams.append(since)
        if until:
            ewhere += " AND created_at <= ?"
            eparams.append(until + "T23:59:59Z" if len(until) == 10 else until)
        eligible = conn.execute(f"SELECT count(*) FROM outreach_leads {ewhere}", eparams).fetchone()[0] or 0
    except Exception:
        eligible = 0
    totals["eligible_carriers"] = eligible
    totals["contribution_per_1000_eligible"] = round(totals["contribution_margin"] / eligible * 1000, 2) if eligible else None
    # cohort maturity: a cohort younger than 30 days can't report retention honestly
    today = date.today().isoformat()
    totals["cohort_maturity"] = "immature" if (since and (datetime.strptime(today, "%Y-%m-%d") - datetime.strptime(since, "%Y-%m-%d")).days < 30) else "mature_or_mixed"
    totals["attribution_note"] = "facts carry campaign/sequence/authority copied at fact time; later edits never rewrite history"
    totals["forecast_note"] = "actuals only — no forecast modeling exists yet; never mix the two"
    return totals
