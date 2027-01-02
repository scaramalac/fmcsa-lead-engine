"""Freight Cybersecurity 2027 — program-specific campaign engine.

program_key: freight_cybersecurity_2027_carriers_50_plus

This module implements the P0 master-prompt program as a self-contained state machine:
- versioned idempotent manifest import into the existing Cybersecurity workspace
- ONE eligibility policy (15+ trucks, active US freight carriers) evaluated by a single
  pure function used at every boundary: preview, import, manual selection, autofill,
  scheduling and — critically — rechecked before every single send
- acceptance-coupled series advancement: the generic enrollment machinery advances at
  enqueue time, which this program forbids. Here a step advances exactly once per
  confirmed provider acceptance (send_attempts outcome='accepted'). Queued, failed or
  uncertain attempts never advance anything.
- audience rows enter the shared send_queue — the single authorized submission
  mechanism — so every existing send-time invariant (suppression, reputation guards,
  budgets, windows, enrollment liveness) applies unchanged.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

PROGRAM_KEY = "freight_cybersecurity_2027_carriers_50_plus"
BUSINESS_TZ = ZoneInfo("America/Chicago")
INTRO_GAPS = [0, 5, 7, 9]  # successive local calendar gaps for target days 0, 5, 12, 21
NL1_DELAY_DAYS = 14
ISSUE_COUNT = 12
C1A_EXPIRY = date(2027, 1, 12)  # inclusive, program business timezone
MIN_TRUCKS = 15  # operator directive Dec 31: 15+ trucks (was 50+)
# operator directive Dec 31 (evening): during the sender-warmup period the intake
# band is 10-14 trucks as the test cohort; after warmup the band is 15+.
WARMUP_MIN_TRUCKS = 10
WARMUP_MAX_TRUCKS = 14
WARMUP_WEEKS = 4  # standard sender-warmup horizon; warmup_until is set at launch
FLEET_EVIDENCE_MAX_AGE_MONTHS = 24  # MCS-150 biennial update cycle — defensible freshness rule

EXPECTED_COUNTS = {"introductions": 8, "newsletters": 24, "alternates_and_reply": 3, "intro_subjects": 32}


# ---------------------------------------------------------------------------
# schema
# ---------------------------------------------------------------------------

def ensure_cyber2027_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS cyber2027_import(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        program_key TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        workspace_id INTEGER NOT NULL,
        actor TEXT NOT NULL DEFAULT '',
        record_counts TEXT NOT NULL DEFAULT '{}',
        imported_at TEXT NOT NULL,
        UNIQUE(program_key, sha256)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cyber2027_content(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        program_key TEXT NOT NULL,
        content_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        arm TEXT NOT NULL DEFAULT '',
        step INTEGER NOT NULL DEFAULT 0,
        subjects_json TEXT NOT NULL DEFAULT '[]',
        body TEXT NOT NULL,
        internal_note TEXT NOT NULL DEFAULT '',
        sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(program_key, content_id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cyber2027_business(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        workspace_id INTEGER NOT NULL,
        canonical_key TEXT NOT NULL,
        dot_number TEXT NOT NULL,
        legal_name TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        arm TEXT NOT NULL DEFAULT '',
        permission_evidence TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'candidate',
        eligibility_json TEXT NOT NULL DEFAULT '{}',
        subject_overrides TEXT NOT NULL DEFAULT '{}',
        source TEXT NOT NULL DEFAULT 'import',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(workspace_id, canonical_key)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cyber2027_series(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL UNIQUE REFERENCES cyber2027_business(id),
        phase TEXT NOT NULL DEFAULT 'intro',
        intro_step INTEGER NOT NULL DEFAULT 0,
        acceptances_json TEXT NOT NULL DEFAULT '[]',
        nl1_anchor TEXT,
        newsletter_issue INTEGER NOT NULL DEFAULT 0,
        stopped_reason TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    )""")
    for stmt in [
        "CREATE INDEX IF NOT EXISTS idx_cyber27_biz_status ON cyber2027_business(status)",
        "CREATE INDEX IF NOT EXISTS idx_cyber27_biz_dot ON cyber2027_business(dot_number)",
    ]:
        conn.execute(stmt)
    conn.execute("""CREATE TABLE IF NOT EXISTS cyber2027_autofill_job(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        workspace_id INTEGER NOT NULL,
        idempotency_key TEXT NOT NULL DEFAULT '',
        mode TEXT NOT NULL DEFAULT 'plan',
        status TEXT NOT NULL DEFAULT 'running',
        criteria_json TEXT NOT NULL DEFAULT '{}',
        cursor_dot TEXT NOT NULL DEFAULT '',
        counts_json TEXT NOT NULL DEFAULT '{}',
        samples_json TEXT NOT NULL DEFAULT '{}',
        error TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        finished_at TEXT NOT NULL DEFAULT ''
    )""")
    # queue rows carry the series reference for the send-time recheck hook
    cols = [r[1] for r in conn.execute("PRAGMA table_info(send_queue)").fetchall()]
    if "cyber2027_series_id" not in cols:
        try:
            conn.execute("ALTER TABLE send_queue ADD COLUMN cyber2027_series_id INTEGER")
        except sqlite3.OperationalError:
            pass


# ---------------------------------------------------------------------------
# manifest import — versioned, idempotent, diff-reporting
# ---------------------------------------------------------------------------

def validate_manifest(manifest: dict[str, Any]) -> list[str]:
    """Structural validation — returns a list of violations, empty when valid."""
    errors = []
    if manifest.get("program_key") != PROGRAM_KEY:
        errors.append(f"program_key mismatch: {manifest.get('program_key')!r}")
    intros = manifest.get("introductions") or []
    news = manifest.get("newsletters") or []
    alts = manifest.get("alternates_and_reply") or []
    if len(intros) != EXPECTED_COUNTS["introductions"]:
        errors.append(f"introductions: expected 8, got {len(intros)}")
    if len(news) != EXPECTED_COUNTS["newsletters"]:
        errors.append(f"newsletters: expected 24, got {len(news)}")
    if len(alts) != EXPECTED_COUNTS["alternates_and_reply"]:
        errors.append(f"alternates: expected 3, got {len(alts)}")
    n_subj = sum(len(x.get("subjects") or []) for x in intros)
    if n_subj != EXPECTED_COUNTS["intro_subjects"]:
        errors.append(f"intro subject options: expected 32, got {n_subj}")
    ids = [x.get("id") for x in intros + news + alts]
    if len(set(ids)) != len(ids):
        errors.append("duplicate content ids in manifest")
    for x in intros + news + alts:
        if not (x.get("body") or "").strip():
            errors.append(f"{x.get('id')}: empty body")
        if not x.get("subjects"):
            errors.append(f"{x.get('id')}: no subjects")
    if manifest.get("intro_days") != [0, 5, 12, 21]:
        errors.append(f"intro_days unexpected: {manifest.get('intro_days')}")
    if int(manifest.get("first_newsletter_days_after_fourth_acceptance") or 0) != NL1_DELAY_DAYS:
        errors.append("newsletter-1 delay mismatch")
    if int(manifest.get("issue_count") or 0) != ISSUE_COUNT:
        errors.append("issue_count mismatch")
    return errors


def manifest_sha(manifest_text: str) -> str:
    return hashlib.sha256(manifest_text.strip("\n").encode("utf-8")).hexdigest()


def import_manifest(conn: sqlite3.Connection, workspace_id: int, manifest: dict[str, Any],
                    manifest_text: str, actor: str, now_iso: str) -> dict[str, Any]:
    """Idempotent versioned import. Same sha256 re-import is a no-op with reused=True.
    A differing sha imports as a new version and NEVER overwrites content rows that
    operators may have edited — instead it reports the diff and requires explicit
    reapproval, so a retry can never silently mutate approved copy."""
    ensure_cyber2027_schema(conn)
    errors = validate_manifest(manifest)
    if errors:
        return {"ok": False, "errors": errors}
    sha = manifest_sha(manifest_text)
    existing = conn.execute(
        "SELECT id, sha256, imported_at FROM cyber2027_import WHERE program_key=? ORDER BY id DESC LIMIT 1",
        (PROGRAM_KEY,),
    ).fetchone()
    if existing and existing["sha256"] == sha:
        return {"ok": True, "reused": True, "sha256": sha, "import_id": existing["id"],
                "note": "identical manifest already imported — no changes"}
    records = []
    for kind, items in (("intro", manifest["introductions"]),
                        ("newsletter", manifest["newsletters"]),
                        ("alternate", manifest["alternates_and_reply"])):
        for x in items:
            records.append({
                "content_id": x["id"], "kind": kind, "arm": x.get("arm") or "",
                "step": int(x.get("step") or 0), "subjects": x.get("subjects") or [],
                "body": x["body"], "internal_note": x.get("internal_only") or "",
            })
    diffs = []
    for rec in records:
        row = conn.execute(
            "SELECT body, subjects_json FROM cyber2027_content WHERE program_key=? AND content_id=?",
            (PROGRAM_KEY, rec["content_id"]),
        ).fetchone()
        if row:
            old_subj = json.loads(row["subjects_json"])
            if row["body"] != rec["body"] or old_subj != rec["subjects"]:
                diffs.append({"content_id": rec["content_id"], "change": "body or subjects differ — NOT overwritten, reapproval required"})
    if diffs:
        return {"ok": False, "errors": ["content drift detected — existing rows preserved"], "diff": diffs}
    cur = conn.execute(
        "INSERT OR IGNORE INTO cyber2027_import(program_key, sha256, workspace_id, actor, record_counts, imported_at) VALUES(?,?,?,?,?,?)",
        (PROGRAM_KEY, sha, int(workspace_id), actor or "",
         json.dumps({"introductions": 8, "newsletters": 24, "alternates": 3, "intro_subjects": 32}), now_iso),
    )
    for rec in records:
        conn.execute(
            "INSERT OR IGNORE INTO cyber2027_content(program_key, content_id, kind, arm, step, subjects_json, body, internal_note, sha256, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (PROGRAM_KEY, rec["content_id"], rec["kind"], rec["arm"], rec["step"],
             json.dumps(rec["subjects"]), rec["body"], rec["internal_note"], sha, now_iso),
        )
    conn.commit()
    return {"ok": True, "reused": False, "sha256": sha, "import_id": cur.lastrowid, "records": len(records)}


def get_content(conn: sqlite3.Connection, content_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM cyber2027_content WHERE program_key=? AND content_id=?", (PROGRAM_KEY, content_id)
    ).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# eligibility — ONE policy decision, evaluated by this single function at
# every boundary (preview, import, manual selection, autofill, API, scheduling
# and the send-time recheck). Never widen silently: unknown/stale/conflicting
# evidence always holds with a reason.
# ---------------------------------------------------------------------------

def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    v = str(value).strip()[:10]
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    return None


def _months_between(d1: date, d2: date) -> int:
    return (d2.year - d1.year) * 12 + (d2.month - d1.month) - (1 if d2.day < d1.day else 0)



def business_date_of(ts) -> date:
    """The acceptance timestamp's calendar date in the program business timezone.
    Raw UTC slicing (ts[:10]) shifts the chain by a day for evening acceptances —
    gaps count LOCAL dates, so the conversion must be tz-aware. Naive timestamps
    are treated as UTC, matching the storage convention."""
    if isinstance(ts, datetime):
        dt = ts
    else:
        s = str(ts).strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            dt = datetime.fromisoformat(s[:19])
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(BUSINESS_TZ).date()


def _text(v) -> str:
    """Defensive text coercion for registry values: bytes decode utf-8-lossy, None -> '',
    anything else str()-ified. The eligibility policy compares strings — a non-str field
    must never crash the decision (OC-5 round-2: bytes input TypeError'd the API surfaces)."""
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if not isinstance(v, str):
        return str(v)
    return v


def warmup_is_active(conn: sqlite3.Connection, on_date: date | None = None) -> bool:
    """Warmup state from settings key cyber2027_warmup_until (ISO date, inclusive).
    Unset/malformed => warmup active — the conservative pre-launch default. The
    operator (or the launch runbook) sets it to launch_date + WARMUP_WEEKS."""
    on_date = on_date or datetime.now(BUSINESS_TZ).date()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key='cyber2027_warmup_until'").fetchone()
    except Exception:
        return True
    raw = ""
    if row is not None:
        raw = row["value"] if not isinstance(row, tuple) else row[0]
    until = _parse_iso_date((raw or "").strip())
    if until is None:
        return True
    return on_date <= until


def evaluate_eligibility(lead: dict[str, Any], on_date: date | None = None,
                         warmup_active: bool | None = False) -> dict[str, Any]:
    """Active US freight motor carrier within the intake fleet band.

    warmup_active=True — warmup band 10-14 trucks (test cohort); fleets 15+ are
    HELD as deferred (not excluded) because they become eligible when warmup ends.
    warmup_active=False — standard band 15+ trucks.
    warmup_active=None — no size gate: used by the post-enrollment recheck, because
    the intake band is a point-in-time funnel policy, not a continuing-eligibility
    invariant (a 12-truck fleet enrolled during warmup must finish its series).

    power_units is a SHORTLIST input only — never proof. truck_units is the closer
    fleet signal where present; conflicting or missing evidence holds the record.
    verdict: eligible | excluded | held. Every non-eligible verdict carries reasons.
    """
    on_date = on_date or datetime.now(BUSINESS_TZ).date()
    reasons: list[str] = []
    evidence: dict[str, Any] = {}

    usdot_status = _text(lead.get("usdot_status")).strip().lower()
    evidence["usdot_status"] = usdot_status or None
    if not usdot_status:
        reasons.append("held: USDOT status unknown")
    elif usdot_status not in ("active", "a"):
        reasons.append(f"excluded: USDOT status {usdot_status} (inactive/pending/revoked/suspended)")

    # Operation evidence: classdef is the FMCSA carrier classification string
    # ("AUTHORIZED FOR HIRE - PROPERTY", "PRIVATE - PASSENGER", ...). carrier_operation
    # is the interstate/intrastate field — never freight/passenger proof by itself.
    classdef = _text(lead.get("classdef")).strip().lower()
    carrier_op = _text(lead.get("carrier_operation")).strip().lower()
    cargo = _text(lead.get("cargo_types")).strip().lower()
    evidence["classdef"] = classdef or None
    evidence["carrier_operation"] = carrier_op or None
    op_text = " ".join(p for p in (classdef, carrier_op) if p)
    freight_words = ("property", "cargo", "freight", "intermodal", "household goods", "general freight")
    has_freight = any(k in op_text for k in freight_words) or any(
        k in cargo for k in ("general freight", "property", "flatbed", "reefer", "dry van", "intermodal")
    )
    has_passenger = "passenger" in op_text or "passengers" in cargo
    brokerage_only = ("broker" in op_text or "forwarder" in op_text) and not has_freight
    if brokerage_only:
        reasons.append("excluded: brokerage/forwarding-only — no carrier operation")
    elif has_passenger and not has_freight:
        reasons.append("excluded: passenger-only operation")
    elif not op_text and not cargo:
        reasons.append("held: carrier operation type unknown")
    elif not has_freight:
        reasons.append(f"held: freight operation unverifiable (classdef={classdef or '—'})")

    auth_status = _text(lead.get("authority_status")).strip().lower()
    auth_type = _text(lead.get("authority_type")).strip().lower()
    evidence["authority_status"] = auth_status or None
    evidence["authority_type"] = auth_type or None
    if auth_status in ("revoked", "suspended", "inactive", "pending", "withdrawn", "none"):
        reasons.append(f"excluded: operating authority {auth_status}")
    elif auth_status in ("oos", "out-of-service", "out_of_service", "out of service"):
        reasons.append("excluded: authority out of service")
    elif not auth_status:
        reasons.append("held: authority status unknown — freight authority unverifiable")
    elif auth_status not in ("active", "a", "granted"):
        reasons.append(f"held: authority status ambiguous ({auth_status})")
    if auth_type and "broker" in auth_type and "property" not in auth_type and "carrier" not in auth_type and "common" not in auth_type and "contract" not in auth_type:
        reasons.append("excluded: brokerage-only authority")

    cargo = _text(lead.get("cargo_types")).lower()
    evidence["cargo_types_present"] = bool(cargo.strip())

    power_units = lead.get("power_units")
    truck_units = lead.get("truck_units")
    try:
        power_units = int(power_units) if power_units is not None else None
    except (TypeError, ValueError):
        power_units = None
    try:
        truck_units = int(truck_units) if truck_units is not None else None
    except (TypeError, ValueError):
        truck_units = None
    evidence["power_units"] = power_units
    evidence["truck_units"] = truck_units

    fleet = truck_units if truck_units is not None else power_units
    evidence["fleet_basis"] = "truck_units" if truck_units is not None else ("power_units" if power_units is not None else None)
    if fleet is None:
        reasons.append("held: no fleet count evidence")
    elif warmup_active is True:
        if fleet < WARMUP_MIN_TRUCKS:
            reasons.append(f"excluded: fleet {fleet} below warmup band ({WARMUP_MIN_TRUCKS}-{WARMUP_MAX_TRUCKS} trucks)")
        elif fleet > WARMUP_MAX_TRUCKS:
            reasons.append(f"held: fleet {fleet} deferred until warmup completes (warmup band {WARMUP_MIN_TRUCKS}-{WARMUP_MAX_TRUCKS}, then {MIN_TRUCKS}+)")
    elif warmup_active is False and fleet < MIN_TRUCKS:
        reasons.append(f"excluded: fleet {fleet} below {MIN_TRUCKS} trucks")
    if truck_units is not None and power_units is not None and abs(truck_units - power_units) > max(truck_units, power_units) * 0.5:
        reasons.append(f"held: conflicting fleet evidence (truck_units={truck_units} vs power_units={power_units})")

    mcs150 = _parse_iso_date(lead.get("mcs150_date"))
    evidence["mcs150_date"] = mcs150.isoformat() if mcs150 else None
    if mcs150 is None:
        reasons.append("held: no MCS-150 fleet evidence date — freshness unverifiable")
    elif _months_between(mcs150, on_date) > FLEET_EVIDENCE_MAX_AGE_MONTHS:
        reasons.append(f"held: MCS-150 evidence stale ({mcs150.isoformat()}, >{FLEET_EVIDENCE_MAX_AGE_MONTHS} months old)")

    country = (_text(lead.get("phy_country")) or "US").strip().upper()
    if country and country not in ("US", "USA", "UNITED STATES", ""):
        reasons.append(f"excluded: not a US carrier ({country})")
    state = _text(lead.get("phy_state")).strip().upper()
    evidence["phy_state"] = state or None
    if not state:
        reasons.append("held: no US state evidence")

    email = _text(lead.get("email_address")).strip()
    if not email or "@" not in email:
        reasons.append("excluded: no usable business email")

    if any(r.startswith("excluded") for r in reasons):
        verdict = "excluded"
    elif reasons:
        verdict = "held"
    else:
        verdict = "eligible"
    return {"verdict": verdict, "reasons": reasons, "evidence": evidence, "fleet": fleet}


# ---------------------------------------------------------------------------
# business identity — one decision-maker per verified business, deduped across
# related DOT records and normalized addresses
# ---------------------------------------------------------------------------

def canonical_business_key(legal_name: str, phy_street: str, phy_city: str, phy_state: str) -> str:
    """Business identity = normalized legal name + state. One legal entity operating
    multiple terminals (different street/city) or several DOT numbers is ONE business —
    exactly the dedupe the spec mandates. phy_street/phy_city are accepted for signature
    stability but intentionally unused: including them fragments one business into many.
    Within a state the same legal name cannot register twice, so false-merge risk is
    minimal — and the exclusion/dedupe breakdown keeps every collapse reviewable."""
    def norm(s: str) -> str:
        return "".join(c for c in (s or "").lower() if c.isalnum())
    base = f"{norm(legal_name)}|{(phy_state or '').strip().upper()}"
    return hashlib.sha256(base.encode()).hexdigest()[:24]


def assign_arm(canonical_key: str) -> str:
    """Deterministic 50/50 arm assignment pinned per business across all four
    introductions and all 12 newsletters. Hash parity — no randomness, no adaptive
    selection, stable across retries and re-imports."""
    return "A" if int(hashlib.sha256(("arm:" + canonical_key).encode()).hexdigest(), 16) % 2 == 0 else "B"


# ---------------------------------------------------------------------------
# schedule math — pure functions, IANA-aware. The successive local calendar
# gaps are 0/5/7/9 days counted from the PRECEDING ACTUAL ACCEPTANCE, never
# compressed after pauses. Newsletters anchor to newsletter 1's actual send
# date: issues 2-12 at months 1-11, clamped to month-end with return-to-day.
# ---------------------------------------------------------------------------

def _add_months_clamped(anchor: date, months: int) -> date:
    """Anchor + N calendar months. If the target month lacks the anchor day use its
    last day — but RETURN to the original day in subsequent months (the clamp does
    not propagate)."""
    total = (anchor.year * 12 + anchor.month - 1) + months
    y, m = total // 12, total % 12 + 1
    import calendar
    last = calendar.monthrange(y, m)[1]
    return date(y, m, min(anchor.day, last))


def intro_due_date(prev_acceptance: date | None, step: int) -> date | None:
    """step 1 is due when the series starts (caller supplies), steps 2-4 count their
    gap from the preceding actual acceptance. Returns None when not yet computable."""
    if step == 1:
        return prev_acceptance  # caller passes series start date
    if prev_acceptance is None:
        return None
    return prev_acceptance + timedelta(days=INTRO_GAPS[step - 1])


def newsletter_due_date(nl1_actual_send: date, issue: int) -> date:
    """issue 1 anchors the series; issues 2-12 are months 1-11 from nl1's ACTUAL send."""
    return _add_months_clamped(nl1_actual_send, issue - 1)


NEWSLETTER_STAGGER_DAYS = 7  # cohort spread window — operator directive Dec 31:
# newsletters go out staggered across ~a week, never as a same-day herd.


def newsletter_stagger_offset(series_id: int) -> int:
    """Deterministic per-series jitter in [0, NEWSLETTER_STAGGER_DAYS). Hash parity —
    no randomness: the same series always gets the same offset, so monthly spacing
    is preserved while a same-day cohort spreads across the window dynamically."""
    digest = hashlib.sha256(("nl-stagger|%d" % int(series_id)).encode()).hexdigest()
    return int(digest[:8], 16) % NEWSLETTER_STAGGER_DAYS


def c1a_variant_for(send_date: date) -> str:
    """C1A usable through 2027-01-12 inclusive in program business time; after that
    the entire undated alternate replaces subject AND body together. Never a partial mix."""
    return "C1A" if send_date <= C1A_EXPIRY else "C1A_EVERGREEN"


def intro_content_id(step: int, arm: str, send_date: date) -> str:
    if step == 1 and arm == "A":
        return c1a_variant_for(send_date)
    return f"C{step}{arm}"


def newsletter_content_id(issue: int, arm: str) -> str:
    return f"M{issue:02d}{arm}"


# conditional content release gates — unresolved claims hold, never substitute
def content_release_blockers(content_id: str, approvals: dict[str, bool]) -> list[str]:
    """C2A needs 2027-forecast verification; C3x needs pricing approval or PRICE swap;
    C4A needs written critical-incident targets confirmed. Evergreen/PRICE/SCORE carry
    their own notes. Approvals are operator-recorded flags, absent means unapproved."""
    blockers = []
    if content_id == "C2A" and not approvals.get("c2a_forecast_verified"):
        blockers.append("C2A: 2027 vendor forecast not verified — verify before use, retire end of 2027")
    if content_id in ("C3A", "C3B") and not approvals.get("c3_pricing_confirmed"):
        blockers.append(f"{content_id}: illustrative pricing unconfirmed — approve or switch to PRICE alternate")
    if content_id == "C4A" and not approvals.get("c4_targets_confirmed"):
        blockers.append("C4A: written critical-incident targets unconfirmed — confirm before use")
    if content_id == "C2A" and date.today() > date(2027, 12, 31):
        blockers.append("C2A: forecast retired after end of 2027")
    return blockers


# ---------------------------------------------------------------------------
# series state machine — acceptance-coupled advancement.
#
# State per business (cyber2027_series row):
#   phase: intro | newsletter | done | stopped
#   intro_step: next intro step to send (1-4); 0 = not started
#   acceptances_json: [{kind, step|issue, accepted_at, logical_id}] — append-only evidence
#   nl1_anchor: actual send date of newsletter 1 (ISO date)
#   newsletter_issue: next newsletter issue to send (1-12)
#
# ADVANCEMENT RULE: a step advances exactly once, when reconcile() finds the
# acceptance row (send_attempts outcome='accepted') for that logical id. Enqueue,
# failure, and uncertainty NEVER advance. The continuation (newsletter phase) is
# created atomically exactly once, only after all four distinct intro acceptances
# in order.
# ---------------------------------------------------------------------------

SERIES_MESSAGE_CAP = 16  # 4 intros + 12 newsletters, hard ceiling per business


def logical_id_for(business_id: int, kind: str, n: int) -> str:
    return f"cyber2027:b{business_id}:{kind}{n}"


def series_state(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"], "business_id": row["business_id"], "phase": row["phase"],
        "intro_step": int(row["intro_step"]), "acceptances": json.loads(row["acceptances_json"] or "[]"),
        "nl1_anchor": row["nl1_anchor"], "newsletter_issue": int(row["newsletter_issue"]),
        "stopped_reason": row["stopped_reason"] or "",
    }


def accepted_steps(acceptances: list[dict], kind: str) -> list[int]:
    out = []
    for a in acceptances:
        if a.get("kind") == kind:
            out.append(int(a.get("n") or 0))
    return sorted(out)


def next_action(state: dict[str, Any], today: date) -> dict[str, Any] | None:
    """Pure: given series state, what (if anything) is due and when. Returns
    {kind, n, content_step, due} or None. Never advances past missing acceptance:
    the chain is strictly sequential."""
    if state["phase"] in ("done", "stopped"):
        return None
    acc = state["acceptances"]
    if state["phase"] == "intro":
        intro_acc = accepted_steps(acc, "intro")
        step = state["intro_step"] or 1
        if step in intro_acc:
            # acceptance recorded but step counter lagging — caller reconciles counters;
            # next_action stays honest by treating the next unaccepted step as current
            for s in range(1, 5):
                if s not in intro_acc:
                    step = s
                    break
            else:
                step = 5
        if step > 4:
            return None  # continuation handled by reconcile
        if step == 1:
            due = today  # series start — caller decides initial eligibility timing
        else:
            prev = next((a for a in acc if a.get("kind") == "intro" and int(a.get("n") or 0) == step - 1), None)
            if prev is None:
                return None  # previous step unaccepted — nothing due, ever, until it is
            due = intro_due_date(business_date_of(prev["accepted_at"]), step)
        return {"kind": "intro", "n": step, "due": due}
    if state["phase"] == "newsletter":
        issue = state["newsletter_issue"] or 1
        if issue > ISSUE_COUNT:
            return None
        nl_acc = accepted_steps(acc, "newsletter")
        if issue in nl_acc:
            for i in range(1, ISSUE_COUNT + 1):
                if i not in nl_acc:
                    issue = i
                    break
            else:
                return None
        jitter = timedelta(days=newsletter_stagger_offset(state.get("id") or 0))
        if issue == 1:
            fourth = next((a for a in acc if a.get("kind") == "intro" and int(a.get("n") or 0) == 4), None)
            if fourth is None:
                return None
            due = business_date_of(fourth["accepted_at"]) + timedelta(days=NL1_DELAY_DAYS) + jitter
        else:
            anchor = state.get("nl1_anchor")
            if not anchor:
                return None  # continuation anchor not yet established by acceptance of nl1
            due = newsletter_due_date(date.fromisoformat(str(anchor)[:10]), issue) + jitter
        return {"kind": "newsletter", "n": issue, "due": due}
    return None


def count_messages(acceptances: list[dict]) -> int:
    return len({(a.get("kind"), int(a.get("n") or 0)) for a in acceptances})


# ---------------------------------------------------------------------------
# enrollment — one verified business per canonical key, arm pinned at creation,
# permission evidence mandatory (SES: documented explicit request covering the
# series). No permission evidence, no enrollment — ever.
# ---------------------------------------------------------------------------

def enroll_business(conn: sqlite3.Connection, workspace_id: int, lead: dict[str, Any],
                    permission_evidence: str, source: str, now_iso: str,
                    on_date: date | None = None) -> dict[str, Any]:
    """Enroll one business into the program. Evaluates eligibility fresh, dedupes on
    the canonical key, pins the arm exactly once. Returns the outcome with reasons.
    NEVER creates permission from silence — permission_evidence must be a non-empty
    documented explicit request covering the series."""
    ensure_cyber2027_schema(conn)
    decision = evaluate_eligibility(lead, on_date, warmup_active=warmup_is_active(conn, on_date))
    key = canonical_business_key(lead.get("legal_name") or "", lead.get("phy_street") or "",
                                 lead.get("phy_city") or "", lead.get("phy_state") or "")
    existing = conn.execute(
        "SELECT id, status FROM cyber2027_business WHERE workspace_id=? AND canonical_key=?",
        (int(workspace_id), key),
    ).fetchone()
    if existing:
        # warmup-deferral upgrade path (operator directive Dec 31): fleets held during
        # warmup as "deferred" become eligible when warmup ends — and more generally any
        # business whose evidence improves (authority reinstated, fleet corrected). An
        # excluded/held row is NOT a permanent enrollment bar: only an active/completed
        # series is. The arm pins here exactly once, at first real enrollment.
        if (existing["status"] in ("excluded", "held") and decision["verdict"] == "eligible"
                and (permission_evidence or "").strip()):
            arm = assign_arm(key)
            conn.execute(
                """UPDATE cyber2027_business SET dot_number=?, legal_name=?, email=?, arm=?,
                   permission_evidence=?, status='active', eligibility_json=?, source=?, updated_at=?
                   WHERE id=?""",
                (str(lead.get("dot_number") or ""), lead.get("legal_name") or "",
                 (lead.get("email_address") or "").strip().lower(), arm, permission_evidence.strip(),
                 json.dumps(decision), source, now_iso, int(existing["id"])),
            )
            conn.execute(
                "INSERT INTO cyber2027_series(business_id, phase, intro_step, acceptances_json, newsletter_issue, updated_at) VALUES(?,?,?,?,?,?)",
                (int(existing["id"]), "intro", 1, "[]", 1, now_iso),
            )
            conn.commit()
            return {"ok": True, "outcome": "enrolled", "business_id": int(existing["id"]), "arm": arm,
                    "note": "upgraded from " + existing["status"]}
        return {"ok": False, "outcome": "duplicate", "business_id": existing["id"],
                "note": "business already enrolled (deduped across related DOTs)"}
    if decision["verdict"] != "eligible":
        # record excluded/held for the operator breakdown — but no series, no queue rows
        cur = conn.execute(
            """INSERT INTO cyber2027_business(workspace_id, canonical_key, dot_number, legal_name, email, arm,
               permission_evidence, status, eligibility_json, source, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (int(workspace_id), key, str(lead.get("dot_number") or ""), lead.get("legal_name") or "",
             (lead.get("email_address") or "").strip().lower(), "", "",
             decision["verdict"], json.dumps(decision), source, now_iso, now_iso),
        )
        conn.commit()
        return {"ok": False, "outcome": decision["verdict"], "reasons": decision["reasons"], "business_id": cur.lastrowid}
    if not (permission_evidence or "").strip():
        return {"ok": False, "outcome": "held", "reasons": ["held: no documented permission evidence covering the series"]}
    arm = assign_arm(key)
    cur = conn.execute(
        """INSERT INTO cyber2027_business(workspace_id, canonical_key, dot_number, legal_name, email, arm,
           permission_evidence, status, eligibility_json, source, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (int(workspace_id), key, str(lead.get("dot_number") or ""), lead.get("legal_name") or "",
         (lead.get("email_address") or "").strip().lower(), arm, permission_evidence.strip(),
         "active", json.dumps(decision), source, now_iso, now_iso),
    )
    business_id = cur.lastrowid
    conn.execute(
        "INSERT INTO cyber2027_series(business_id, phase, intro_step, acceptances_json, newsletter_issue, updated_at) VALUES(?,?,?,?,?,?)",
        (business_id, "intro", 1, "[]", 1, now_iso),
    )
    conn.commit()
    return {"ok": True, "outcome": "enrolled", "business_id": business_id, "arm": arm}


# ---------------------------------------------------------------------------
# rendering — exact copy, signature once on a single line, cadence line once in
# the first email footer. No company names anywhere. No placeholders ever printed.
# ---------------------------------------------------------------------------

SIGNATURE = "Stan C, Cybersecurity Advisor"
CADENCE_LINE = ("You’ll receive four introductory emails from me. Two weeks after the fourth email, "
                "I’ll send the first of 12 monthly freight cybersecurity updates. You can unsubscribe at any time.")


def render_message(content: dict[str, Any], subject_choice: int, is_first_intro: bool,
                   postal_address: str, unsub_url: str, cta_arm: str | None = None) -> dict[str, str] | None:
    """Render one message. Mandatory commercial elements must be VERIFIED present —
    missing postal or unsubscribe holds delivery (returns None), never prints brackets."""
    subjects = json.loads(content["subjects_json"]) if isinstance(content.get("subjects_json"), str) else content.get("subjects", [])
    if not subjects:
        return None
    idx = min(max(0, int(subject_choice or 0)), len(subjects) - 1)
    subject = subjects[idx]
    body = content["body"]
    footer_parts = []
    if is_first_intro:
        footer_parts.append(CADENCE_LINE)
    if not (postal_address or "").strip() or not (unsub_url or "").strip():
        return None  # mandatory elements missing — hold, never print placeholders
    footer_parts.append(postal_address.strip())
    # the unsubscribe LINK itself is never baked here: the worker substitutes the
    # system token with a real per-row signed token URL at dispatch time. what this
    # gate verifies is that unsub infrastructure is configured (non-empty evidence).
    footer_parts.append("To stop marketing emails from me, reply “stop” or use the unsubscribe link below.\n{{unsubscribe_url}}")
    # typed CTA link block: exactly once, immediately above the signature. the marker
    # is resolved at the MIME boundary — stored copy never carries raw markup or URLs.
    cta_line = ""
    if cta_arm:
        from app.cyber_cta import marker as _cta_marker
        cta_line = _cta_marker(cta_arm) + "\n\n"
    full = body.rstrip() + "\n\n" + cta_line + SIGNATURE + "\n\n" + "\n\n".join(footer_parts)
    if "[" in full and "]" in full:
        import re
        if re.search(r"\[(Valid sender postal address|Working unsubscribe link|[^\]]*placeholder[^\]]*)\]", full, re.I):
            return None
    return {"subject": subject, "body": full}


# ---------------------------------------------------------------------------
# reconcile — the advancement engine. Runs on the same cadence as queue processing.
# For each active series:
#   1. read acceptance evidence (send_attempts outcome='accepted') for every
#      logical id belonging to the series; append newly discovered acceptances
#   2. establish the newsletter anchor when newsletter 1's acceptance lands
#   3. create the continuation atomically exactly once after the 4th intro acceptance
#   4. for due actions: recheck eligibility + permission + suppression, render with
#      the persisted subject choice, insert into the shared send_queue (idempotent
#      on logical id) with the series reference for the send-time recheck hook
# Nothing here ever advances on enqueue, failure or uncertainty.
# ---------------------------------------------------------------------------

def _acceptance_rows(conn: sqlite3.Connection, logical_ids: list[str]) -> dict[str, sqlite3.Row]:
    if not logical_ids:
        return {}
    out: dict[str, sqlite3.Row] = {}
    cols = [r[1] for r in conn.execute("PRAGMA table_info(send_attempts)").fetchall()]
    lid_col = "logical_id" if "logical_id" in cols else None
    for lid in logical_ids:
        row = None
        if lid_col:
            row = conn.execute(
                "SELECT * FROM send_attempts WHERE logical_id=? AND outcome='accepted' ORDER BY id LIMIT 1", (lid,)
            ).fetchone()
        if row is None:
            row = conn.execute(
                """SELECT sa.* FROM send_attempts sa JOIN send_queue sq ON sq.id=sa.queue_id
                   WHERE sq.logical_id=? AND sa.outcome='accepted' ORDER BY sa.id LIMIT 1""", (lid,)
            ).fetchone()
        if row:
            out[lid] = row
    return out


def reconcile_series(conn: sqlite3.Connection, series_row: sqlite3.Row, biz: sqlite3.Row,
                     now: datetime, enqueue_fn=None, eligibility_lookup=None,
                     opt_out_check=None) -> dict[str, Any]:
    """Advance one series. Returns a trace dict for tests/operator visibility.
    `enqueue_fn(conn, row_dict)` performs the actual queue insertion (shared submission
    path); injected for testability. `eligibility_lookup(dot) -> lead dict` re-fetches
    current registry evidence; injected for testability."""
    ensure_cyber2027_schema(conn)
    state = series_state(series_row)
    trace: dict[str, Any] = {"business_id": biz["id"], "actions": []}
    if state["phase"] in ("done", "stopped"):
        trace["actions"].append(f"series {state['phase']} — no action")
        return trace
    today = now.astimezone(BUSINESS_TZ).date()
    now_iso = now.isoformat()

    # --- stop conditions: opt-out, reply conversation, active deal -----------------
    if opt_out_check and opt_out_check(conn, biz):
        conn.execute(
            "UPDATE cyber2027_series SET phase='stopped', stopped_reason='opt-out or suppression', updated_at=? WHERE id=?",
            (now_iso, state["id"]),
        )
        conn.execute("UPDATE cyber2027_business SET status='stopped', updated_at=? WHERE id=?", (now_iso, biz["id"]))
        conn.commit()
        trace["actions"].append("stopped: opt-out/suppression")
        return trace

    # --- 1. gather acceptance evidence ---------------------------------------------
    expected = []
    for step in range(1, 5):
        expected.append(("intro", step, logical_id_for(biz["id"], "i", step)))
    for issue in range(1, ISSUE_COUNT + 1):
        expected.append(("newsletter", issue, logical_id_for(biz["id"], "n", issue)))
    lids = [lid for _, _, lid in expected]
    found = _acceptance_rows(conn, lids)
    known = {(a.get("kind"), int(a.get("n") or 0)) for a in state["acceptances"]}
    new_acc = []
    for kind, n, lid in expected:
        if (kind, n) in known or lid not in found:
            continue
        row = found[lid]
        accepted_at = row["finished_at"] or row["started_at"]
        new_acc.append({"kind": kind, "n": n, "accepted_at": str(accepted_at), "logical_id": lid})
    if new_acc:
        # in-order validation: intro acceptances must be 1<2<3<4 in order; an
        # out-of-order acceptance is evidence corruption — hold, never advance
        merged = state["acceptances"] + new_acc
        intro_ts = sorted((str(a["accepted_at"]), int(a["n"])) for a in merged if a["kind"] == "intro")
        order = [n for _, n in intro_ts]
        if order != sorted(order):
            trace["actions"].append("HELD: out-of-order intro acceptance evidence — manual review required")
            conn.execute(
                "UPDATE cyber2027_series SET phase='stopped', stopped_reason='acceptance evidence out of order — manual review', updated_at=? WHERE id=?",
                (now_iso, state["id"]))
            conn.commit()
            return trace
        state["acceptances"] = merged
        trace["actions"].append(f"recorded {len(new_acc)} new acceptance(s): {[(a['kind'], a['n']) for a in new_acc]}")

    # --- 2. continuation: all four distinct intros accepted in order ----------------
    intro_done = all(("intro", s) in {(a["kind"], int(a["n"])) for a in state["acceptances"]} for s in (1, 2, 3, 4))
    if state["phase"] == "intro" and intro_done:
        state["phase"] = "newsletter"
        state["intro_step"] = 5
        trace["actions"].append("continuation created: all four intros accepted in order — newsletter phase begins")

    # --- 3. newsletter anchor from nl1's ACTUAL acceptance date ---------------------
    if state["phase"] == "newsletter" and not state["nl1_anchor"]:
        nl1 = next((a for a in state["acceptances"] if a["kind"] == "newsletter" and int(a["n"]) == 1), None)
        if nl1:
            state["nl1_anchor"] = business_date_of(nl1["accepted_at"]).isoformat()
            trace["actions"].append(f"newsletter anchor established: {state['nl1_anchor']}")

    # advance counters from evidence: intro_step / newsletter_issue track the first
    # unaccepted step. Counters are derived state — the acceptance log is the truth.
    intro_acc = accepted_steps(state["acceptances"], "intro")
    for s in range(1, 6):
        if s not in intro_acc:
            state["intro_step"] = s
            break
    else:
        state["intro_step"] = 5
    if state["phase"] == "newsletter":
        nl_acc = accepted_steps(state["acceptances"], "newsletter")
        for i in range(1, ISSUE_COUNT + 2):
            if i not in nl_acc:
                state["newsletter_issue"] = i
                break
        else:
            state["newsletter_issue"] = ISSUE_COUNT + 1

    # hard ceiling: 16 automated messages ever
    if count_messages(state["acceptances"]) >= SERIES_MESSAGE_CAP and state["newsletter_issue"] > ISSUE_COUNT:
        state["phase"] = "done"

    if state["phase"] == "newsletter" and int(state.get("newsletter_issue") or 1) > ISSUE_COUNT:
        state["phase"] = "done"
        trace["actions"].append("series complete: 12 issues sent — no issue 13, ever")

    conn.execute(
        "UPDATE cyber2027_series SET phase=?, intro_step=?, acceptances_json=?, nl1_anchor=?, newsletter_issue=?, updated_at=? WHERE id=?",
        (state["phase"], state["intro_step"], json.dumps(state["acceptances"]), state["nl1_anchor"],
         state["newsletter_issue"], now_iso, state["id"]),
    )
    conn.commit()

    # --- 4. due action → recheck → enqueue ------------------------------------------
    action = next_action(state, today)
    if action is None or action["due"] is None or action["due"] > today:
        return trace

    # eligibility recheck with CURRENT registry evidence — holds stop the chain
    if eligibility_lookup is not None:
        lead = eligibility_lookup(conn, biz["dot_number"])
        if lead is None:
            trace["actions"].append("HELD: registry record missing — eligibility unverifiable")
            return trace
        decision = evaluate_eligibility(lead, today, warmup_active=None)
        if decision["verdict"] != "eligible":
            conn.execute(
                "UPDATE cyber2027_business SET status='held', eligibility_json=?, updated_at=? WHERE id=?",
                (json.dumps(decision), now_iso, biz["id"]))
            conn.execute(
                "UPDATE cyber2027_series SET phase='stopped', stopped_reason=?, updated_at=? WHERE id=?",
                ("eligibility lost: " + "; ".join(decision["reasons"])[:400], now_iso, state["id"]))
            conn.commit()
            trace["actions"].append(f"stopped: eligibility lost ({decision['reasons'][0] if decision['reasons'] else '?'})")
            return trace

    kind, n = action["kind"], action["n"]
    lid = logical_id_for(biz["id"], "i" if kind == "intro" else "n", n)

    # already queued or evidence exists? idempotent — never double-enqueue
    dupe = conn.execute(
        "SELECT count(*) c FROM send_queue WHERE logical_id=? AND status IN ('pending','processing','uncertain','sent')", (lid,)
    ).fetchone()
    if dupe and int(dupe["c"] or 0) > 0:
        return trace
    acc_evidence = conn.execute(
        "SELECT count(*) c FROM send_attempts sa JOIN send_queue sq ON sq.id=sa.queue_id WHERE sq.logical_id=? AND sa.outcome='accepted'", (lid,)
    ).fetchone()
    if acc_evidence and int(acc_evidence["c"] or 0) > 0:
        return trace

    # content selection + release gates
    if kind == "intro":
        cid = intro_content_id(n, biz["arm"], today)
    else:
        cid = newsletter_content_id(n, biz["arm"])
    content = get_content(conn, cid)
    if content is None:
        trace["actions"].append(f"HELD: content {cid} missing — import incomplete")
        return trace
    approvals = {}
    try:
        row = conn.execute("SELECT value FROM settings WHERE key='cyber2027_content_approvals'").fetchone()
        approvals = json.loads(row["value"]) if row else {}
    except Exception:
        approvals = {}
    blockers = content_release_blockers(cid, approvals)
    if blockers:
        trace["actions"].append(f"HELD: {'; '.join(blockers)}")
        return trace

    overrides = json.loads(biz["subject_overrides"] or "{}")
    subject_choice = int(overrides.get(cid, 0))
    postal, unsub = "", ""
    try:
        pr = conn.execute("SELECT value FROM settings WHERE key='postal_address'").fetchone()
        postal = pr["value"] if pr else ""
    except Exception:
        pass
    try:
        # unsubscribe capability evidence: a public base URL must be configured so the
        # worker can mint real per-row signed token links at dispatch. missing config
        # means the unsubscribe promise would be a lie — hold, never fake a link.
        ur = conn.execute("SELECT value FROM settings WHERE key='public_base_url'").fetchone()
        unsub = (ur["value"] if ur else "").strip()
    except Exception:
        unsub = ""
    cta_arm = ""
    try:
        from app.cyber_cta import cta_enabled as _cta_on
        cr = conn.execute("SELECT value FROM settings WHERE key='cyber_cta_enabled'").fetchone()
        if cr and _cta_on({"cyber_cta_enabled": cr["value"]}):
            cta_arm = (biz["arm"] or "A").strip().upper()
    except Exception:
        cta_arm = ""
    rendered = render_message(content, subject_choice, is_first_intro=(kind == "intro" and n == 1),
                              postal_address=postal, unsub_url=unsub, cta_arm=cta_arm or None)
    if rendered is None:
        trace["actions"].append("HELD: mandatory commercial elements missing (postal/unsubscribe) or copy invalid — live delivery held")
        return trace

    if enqueue_fn is None:
        trace["actions"].append(f"due: {kind} {n} ({cid}) — no enqueue_fn injected, dry trace")
        return trace
    enqueued = enqueue_fn(conn, {
        "logical_id": lid, "dot_number": biz["dot_number"], "recipient": biz["email"],
        "subject": rendered["subject"], "body": rendered["body"], "series_id": state["id"],
        "workspace_id": biz["workspace_id"],
    })
    if enqueued:
        trace["actions"].append(f"enqueued {kind} {n} ({cid}) due {action['due']}")
    return trace


def reconcile_all(conn: sqlite3.Connection, now: datetime, enqueue_fn=None,
                  eligibility_lookup=None, opt_out_check=None, limit: int = 200,
                  workspace_id: int | None = None) -> list[dict[str, Any]]:
    ensure_cyber2027_schema(conn)
    # round-robin keyset cursor (independent-audit P0): a bare LIMIT re-reads the same
    # first rows every pass — series that never advance starve every later business
    # forever. the cursor persists per-workspace in settings, walks forward by series id,
    # and wraps when the page comes back short. every business is reached within
    # ceil(total/limit) passes regardless of how stuck the head of the table is.
    cur_key = "cyber2027_reconcile_cursor_ws%s" % (workspace_id if workspace_id is not None else "all")
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (cur_key,)).fetchone()
        cursor = int((row["value"] if hasattr(row, "keys") else row[0]) or 0) if row else 0
    except Exception:
        cursor = 0
    sql = """SELECT s.*, b.id as bid, b.workspace_id, b.dot_number, b.legal_name, b.email, b.arm,
                  b.permission_evidence, b.status as bstatus, b.subject_overrides
           FROM cyber2027_series s JOIN cyber2027_business b ON b.id=s.business_id
           WHERE s.phase IN ('intro','newsletter') AND b.status='active' AND s.id > ?"""
    params: list[Any] = [cursor]
    if workspace_id is not None:
        sql += " AND b.workspace_id=?"
        params.append(int(workspace_id))
    sql += " ORDER BY s.id LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    if rows:
        try:
            last_id = max(int(r["id"]) for r in rows)
            wrapped = len(rows) < limit
            conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES (?,?,?)",
                         (cur_key, "0" if wrapped else str(last_id), datetime.utcnow().isoformat()))
            conn.commit()
        except Exception:
            pass
    else:
        # nothing beyond the cursor — wrap to the beginning so the next pass starts over
        try:
            conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES (?,?,?)",
                         (cur_key, "0", datetime.utcnow().isoformat()))
            conn.commit()
        except Exception:
            pass
    traces = []
    for r in rows:
        series_row = {"id": r["id"], "business_id": r["business_id"], "phase": r["phase"],
                      "intro_step": r["intro_step"], "acceptances_json": r["acceptances_json"],
                      "nl1_anchor": r["nl1_anchor"], "newsletter_issue": r["newsletter_issue"],
                      "stopped_reason": r["stopped_reason"]}
        biz = {"id": r["bid"], "workspace_id": r["workspace_id"], "dot_number": r["dot_number"],
               "legal_name": r["legal_name"], "email": r["email"], "arm": r["arm"],
               "permission_evidence": r["permission_evidence"], "subject_overrides": r["subject_overrides"]}
        class _R:
            def __init__(self, d): self._d = d
            def __getitem__(self, k): return self._d[k]
        try:
            traces.append(reconcile_series(conn, _R(series_row), _R(biz), now,
                                           enqueue_fn=enqueue_fn, eligibility_lookup=eligibility_lookup,
                                           opt_out_check=opt_out_check))
        except Exception as exc:
            # corrupted evidence (malformed acceptances_json etc.) holds THAT series —
            # never crashes the pass for every other business
            traces.append({"business_id": biz["id"], "actions": [f"HELD: series evidence corrupted — {exc}"]})
    return traces


# ---------------------------------------------------------------------------
# autofill plan — read-only registry scan, batch-persisted, restartable
# ---------------------------------------------------------------------------

def autofill_scan_batch(conn: sqlite3.Connection, job_id: int, batch_size: int = 500,
                        on_date: date | None = None) -> dict[str, Any]:
    """One batch of the autofill plan scan. Reads registry rows keyset-paginated from the
    job cursor, evaluates eligibility, dedupes canonical keys, persists counters. Purely
    read-only against program state — NEVER enrolls, NEVER writes business rows."""
    job = conn.execute("SELECT * FROM cyber2027_autofill_job WHERE id=?", (int(job_id),)).fetchone()
    if not job:
        return {"ok": False, "error": "job not found"}
    counts = json.loads(job["counts_json"] or "{}")
    samples = json.loads(job["samples_json"] or "{}")
    seen_keys = set(counts.get("_seen_keys") or [])
    cursor = job["cursor_dot"] or ""
    # composite fleet-ascending cursor "power_units:dot" (smallest fleets first —
    # operator directive Dec 31). A legacy bare-dot cursor predates the ordering
    # change: restart the scan from the top — per-key dedupe makes re-scans no-ops.
    if ":" in cursor:
        _cps, _cur_dot = cursor.split(":", 1)
        try:
            _cur_pu = int(_cps)
        except Exception:
            _cur_pu, _cur_dot = -1, ""
    elif cursor:
        _cur_pu, _cur_dot = -1, ""
    else:
        _cur_pu, _cur_dot = -1, ""
    try:
        rows_batch = conn.execute(
            """SELECT * FROM fmcsa.leads WHERE power_units >= 10 AND (coalesce(power_units, 999999) > ? OR (coalesce(power_units, 999999) = ? AND dot_number > ?))
               ORDER BY coalesce(power_units, 999999) ASC, dot_number ASC LIMIT ?""",
            (_cur_pu, _cur_pu, _cur_dot, int(batch_size)),
        ).fetchall()
    except sqlite3.OperationalError:
        conn.execute(
            "UPDATE cyber2027_autofill_job SET status='failed', error=?, updated_at=? WHERE id=?",
            ("registry unreadable", datetime.now(UTC).isoformat(), int(job_id)),
        )
        conn.commit()
        return {"ok": False, "error": "registry unreadable"}
    for lead in rows_batch:
        lead_d = dict(lead)
        dot = str(lead_d.get("dot_number") or "")
        counts["scanned"] = counts.get("scanned", 0) + 1
        key = canonical_business_key(lead_d.get("legal_name") or "", lead_d.get("phy_street") or "",
                                     lead_d.get("phy_city") or "", lead_d.get("phy_state") or "")
        if key in seen_keys:
            counts["multi_dot_collapsed"] = counts.get("multi_dot_collapsed", 0) + 1
            try:
                _pu_this = int(lead_d.get("power_units") or 999999)
            except Exception:
                _pu_this = 999999
            cursor = "%d:%s" % (_pu_this, dot)
            continue
        seen_keys.add(key)
        existing = conn.execute(
            "SELECT id FROM cyber2027_business WHERE workspace_id=? AND canonical_key=?",
            (int(job["workspace_id"]), key),
        ).fetchone()
        if existing:
            counts["already_enrolled_duplicate"] = counts.get("already_enrolled_duplicate", 0) + 1
            try:
                _pu_this = int(lead_d.get("power_units") or 999999)
            except Exception:
                _pu_this = 999999
            cursor = "%d:%s" % (_pu_this, dot)
            continue
        decision = evaluate_eligibility(lead_d, on_date, warmup_active=warmup_is_active(conn, on_date))
        verdict = decision["verdict"]
        if verdict == "eligible":
            counts["eligible"] = counts.get("eligible", 0) + 1
        elif verdict == "excluded":
            counts["excluded"] = counts.get("excluded", 0) + 1
        else:
            counts["held"] = counts.get("held", 0) + 1
        bucket = samples.setdefault(verdict, [])
        if len(bucket) < 50:
            bucket.append({
                "dot": dot, "legal_name": lead_d.get("legal_name") or "",
                "state": lead_d.get("phy_state") or "",
                "power_units": lead_d.get("power_units"),
                "reasons": decision.get("reasons") or [],
            })
        try:
            _pu_this = int(lead_d.get("power_units") or 999999)
        except Exception:
            _pu_this = 999999
        cursor = "%d:%s" % (_pu_this, dot)
    # persist — seen-key set capped: beyond 200k keys we stop exact cross-batch dedupe
    # memory-blowout protection; at real registry scale the full set fits comfortably
    counts["_seen_keys"] = sorted(seen_keys)[:200000]
    done = len(rows_batch) < int(batch_size)
    ts = datetime.now(UTC).isoformat()
    conn.execute(
        """UPDATE cyber2027_autofill_job SET cursor_dot=?, counts_json=?, samples_json=?,
           status=?, updated_at=?, finished_at=? WHERE id=?""",
        (cursor, json.dumps(counts), json.dumps(samples),
         "completed" if done else "running", ts, ts if done else "", int(job_id)),
    )
    conn.commit()
    return {"ok": True, "done": done, "batch": len(rows_batch)}


def autofill_plan_counts_public(counts: dict[str, Any]) -> dict[str, Any]:
    """Strip internal bookkeeping keys before showing counts to operators."""
    return {k: v for k, v in (counts or {}).items() if not k.startswith("_")}


def autofill_commit_batch(conn: sqlite3.Connection, job_id: int, batch_size: int = 200,
                          on_date: date | None = None) -> dict[str, Any]:
    """One batch of the autofill COMMIT scan: re-evaluates eligibility fresh (decisions at
    commit time, never stale plan data) and enrolls eligible businesses with the job's
    recorded blanket attestation. Idempotent through canonical-key dedupe inside
    enroll_business — reprocessing a batch is safe by construction."""
    job = conn.execute("SELECT * FROM cyber2027_autofill_job WHERE id=?", (int(job_id),)).fetchone()
    if not job:
        return {"ok": False, "error": "job not found"}
    criteria = json.loads(job["criteria_json"] or "{}")
    evidence = (criteria.get("permission_evidence") or "").strip()
    if not evidence:
        return {"ok": False, "error": "job carries no permission evidence — refusing to enroll"}
    counts = json.loads(job["counts_json"] or "{}")
    cursor = job["cursor_dot"] or ""
    # composite fleet-ascending cursor "power_units:dot" (smallest fleets first —
    # operator directive Dec 31). A legacy bare-dot cursor predates the ordering
    # change: restart the scan from the top — per-key dedupe makes re-scans no-ops.
    if ":" in cursor:
        _cps, _cur_dot = cursor.split(":", 1)
        try:
            _cur_pu = int(_cps)
        except Exception:
            _cur_pu, _cur_dot = -1, ""
    elif cursor:
        _cur_pu, _cur_dot = -1, ""
    else:
        _cur_pu, _cur_dot = -1, ""
    ts = datetime.now(UTC).isoformat()
    try:
        rows_batch = conn.execute(
            """SELECT * FROM fmcsa.leads WHERE power_units >= 10 AND (coalesce(power_units, 999999) > ? OR (coalesce(power_units, 999999) = ? AND dot_number > ?))
               ORDER BY coalesce(power_units, 999999) ASC, dot_number ASC LIMIT ?""",
            (_cur_pu, _cur_pu, _cur_dot, int(batch_size)),
        ).fetchall()
    except sqlite3.OperationalError:
        conn.execute(
            "UPDATE cyber2027_autofill_job SET status='failed', error=?, updated_at=? WHERE id=?",
            ("registry unreadable", ts, int(job_id)),
        )
        conn.commit()
        return {"ok": False, "error": "registry unreadable"}
    for lead in rows_batch:
        lead_d = dict(lead)
        dot = str(lead_d.get("dot_number") or "")
        counts["scanned"] = counts.get("scanned", 0) + 1
        try:
            out = enroll_business(conn, int(job["workspace_id"]), lead_d, evidence,
                                  "autofill-batch", ts, on_date=on_date)
            outcome = out.get("outcome") or "error"
        except Exception as exc:
            outcome = "error"
            counts["errors"] = counts.get("errors", 0) + 1
        if outcome in ("enrolled", "duplicate", "excluded", "held"):
            counts[outcome] = counts.get(outcome, 0) + 1
        try:
            _pu_this = int(lead_d.get("power_units") or 999999)
        except Exception:
            _pu_this = 999999
        cursor = "%d:%s" % (_pu_this, dot)
    done = len(rows_batch) < int(batch_size)
    ts2 = datetime.now(UTC).isoformat()
    conn.execute(
        """UPDATE cyber2027_autofill_job SET cursor_dot=?, counts_json=?, status=?, updated_at=?,
           finished_at=? WHERE id=?""",
        (cursor, json.dumps(counts), "completed" if done else "running", ts2, ts2 if done else "", int(job_id)),
    )
    conn.commit()
    return {"ok": True, "done": done, "batch": len(rows_batch)}
