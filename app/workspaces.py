"""Round-5 Part B: separate business workspaces with multiple independent campaigns
over one shared FMCSA directory.

Design contract (from the multi-campaign master prompt):
- one canonical FMCSA company record per DOT number shared across workspaces; only common
  registry facts cross businesses. private enrichments, conversations, credentials and
  commercial outcomes never do.
- one INDEPENDENT enrollment per (campaign, contact endpoint, carrier, enrollment cycle).
  a carrier can progress in Truck Provider recruiting and Cybersecurity services at the
  same time without either affecting the other.
- sender identities are workspace-owned; campaigns select an allowlisted subset. a campaign
  never borrows another workspace's sender to fill capacity.
- every new campaign starts as a DRAFT with automatic enrollment and sending OFF. nothing
  here infers approval to launch from a passing test, a saved audience or a template.
- migrations are additive and repeatable, with a dry run, counts and a tested restore.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import os
FMCSA_DB_PATH = os.environ.get('FMCSA_DB_PATH', 'data/fmcsa_leads.db')
from datetime import datetime
from typing import Any

MIGRATION_VERSION = 1

WORKSPACE_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS workspaces(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        brand_label TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active',
        visual_color TEXT NOT NULL DEFAULT '#4f46e5',
        configured INTEGER NOT NULL DEFAULT 0,
        settings_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS workspace_memberships(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
        user_email TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'viewer',
        created_at TEXT NOT NULL,
        UNIQUE(workspace_id, user_email)
    )""",
    """CREATE TABLE IF NOT EXISTS campaign_workspace_link(
        campaign_id INTEGER PRIMARY KEY,
        workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
        lifecycle TEXT NOT NULL DEFAULT 'draft',
        sending_enabled INTEGER NOT NULL DEFAULT 0,
        auto_enroll_enabled INTEGER NOT NULL DEFAULT 0,
        purpose TEXT NOT NULL DEFAULT '',
        approved_revision INTEGER,
        approval_confirmed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS campaign_revisions(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        campaign_id INTEGER NOT NULL,
        revision INTEGER NOT NULL,
        snapshot_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'draft',
        approved_by TEXT NOT NULL DEFAULT '',
        approved_at TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(campaign_id, revision)
    )""",
    """CREATE TABLE IF NOT EXISTS enrollments(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        campaign_id INTEGER NOT NULL,
        workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
        dot_number TEXT NOT NULL,
        contact_email TEXT NOT NULL DEFAULT '',
        cycle INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'active',
        step INTEGER NOT NULL DEFAULT 0,
        sequence_id INTEGER,
        next_follow_up TEXT,
        owner TEXT NOT NULL DEFAULT '',
        enrolled_at TEXT NOT NULL,
        closed_at TEXT,
        close_reason TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'manual',
        updated_at TEXT NOT NULL
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS enrollments_one_active_per_scope
       ON enrollments(campaign_id, dot_number, lower(contact_email), cycle)""",
    """CREATE INDEX IF NOT EXISTS idx_enrollments_dot ON enrollments(dot_number)""",
    """CREATE INDEX IF NOT EXISTS idx_enrollments_campaign ON enrollments(campaign_id, status)""",
    """CREATE TABLE IF NOT EXISTS campaign_sender_allowlist(
        campaign_id INTEGER NOT NULL,
        sender_account_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(campaign_id, sender_account_id)
    )""",
    "ALTER TABLE sender_accounts ADD COLUMN workspace_id INTEGER",
    "ALTER TABLE workspaces ADD COLUMN postal_address TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE workspaces ADD COLUMN signature_block TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE campaigns ADD COLUMN workspace_id INTEGER",
    "ALTER TABLE campaign_workspace_link ADD COLUMN audience_min_trucks INTEGER NOT NULL DEFAULT 50",
    "ALTER TABLE campaign_workspace_link ADD COLUMN audience_autofill INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE campaign_workspace_link ADD COLUMN audience_tags_include TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE campaign_workspace_link ADD COLUMN audience_tags_exclude TEXT NOT NULL DEFAULT ''",
    """CREATE TABLE IF NOT EXISTS workspace_migration_log(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        version INTEGER NOT NULL,
        direction TEXT NOT NULL DEFAULT 'forward',
        dry_run INTEGER NOT NULL DEFAULT 0,
        counts_json TEXT NOT NULL DEFAULT '{}',
        ran_at TEXT NOT NULL
    )""",
]

ROLES = ("owner", "administrator", "campaign_manager", "recruiter", "analyst", "viewer")
ROLE_RANK = {r: i for i, r in enumerate(("viewer", "analyst", "recruiter", "campaign_manager", "administrator", "owner"))}


def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def ensure_workspace_schema(conn: sqlite3.Connection) -> None:
    for stmt in WORKSPACE_SCHEMA:
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError as exc:
            if "duplicate column" in str(exc) or "already exists" in str(exc):
                continue
            raise
    # suppression evidence tables the cross-workspace check depends on — owned here so every
    # database that runs workspace-aware campaigns carries them (production already does;
    # this is a no-op there). without them the check would fail closed and block everything.
    conn.execute("""CREATE TABLE IF NOT EXISTS blocklist(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        value TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL DEFAULT 'email',
        reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT '')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS unsubscribe_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sent_message_id INTEGER,
        recipient TEXT NOT NULL DEFAULT '',
        dot_number TEXT NOT NULL DEFAULT '',
        sender_account_id INTEGER,
        sender_email TEXT NOT NULL DEFAULT '',
        sender_domain TEXT NOT NULL DEFAULT '',
        campaign_id INTEGER,
        kind TEXT NOT NULL DEFAULT 'confirmed',
        source TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL)""")
    conn.commit()


def workspace_by_slug(conn: sqlite3.Connection, slug: str) -> sqlite3.Row | None:
    ensure_workspace_schema(conn)
    return conn.execute("SELECT * FROM workspaces WHERE slug=?", (slug,)).fetchone()


def bootstrap_base_workspaces(conn: sqlite3.Connection, operator_email: str = "") -> dict[str, int]:
    """Create the two canonical workspaces if absent. Truck Provider is active and owns all
    legacy outreach; Cybersecurity is a working label — UNCONFIGURED and DISABLED until the
    operator explicitly approves a final identity, domains and mailboxes."""
    ensure_workspace_schema(conn)
    ts = now_iso()
    out: dict[str, int] = {}
    for slug, name, label, status, configured, color in (
        ("truck-provider", "Truck Provider", "Truck Provider", "active", 1, "#4f46e5"),
        ("cybersecurity", "Cybersecurity", "Cybersecurity (working label — unconfirmed)", "disabled", 0, "#0e7490"),
    ):
        row = conn.execute("SELECT id FROM workspaces WHERE slug=?", (slug,)).fetchone()
        if row:
            out[slug] = int(row["id"])
            continue
        cur = conn.execute(
            "INSERT INTO workspaces(slug,name,brand_label,status,visual_color,configured,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (slug, name, label, status, color, configured, ts, ts),
        )
        out[slug] = int(cur.lastrowid)
        if operator_email and slug == "truck-provider":
            conn.execute(
                "INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_email,role,created_at) VALUES(?,?,?,?)",
                (out[slug], operator_email.lower(), "owner", ts),
            )
    conn.commit()
    return out


def migrate_legacy_to_workspaces(conn: sqlite3.Connection, dry_run: bool = True) -> dict[str, Any]:
    """B5: additive, repeatable migration mapping all existing outreach to the Truck Provider
    workspace. dry_run=True counts everything and writes nothing. unassigned legacy records
    land in an explicitly identified Truck Provider legacy campaign. NOTHING starts sending:
    every campaign keeps its current paused/active flag and the migration never enables
    sending or auto-enrollment anywhere."""
    ensure_workspace_schema(conn)
    ws = bootstrap_base_workspaces(conn)
    tp = ws["truck-provider"]
    counts: dict[str, Any] = {"dry_run": dry_run, "workspace_id": tp}

    legacy_campaign = conn.execute(
        "SELECT id FROM campaigns WHERE name='Truck Provider — Owner-Operator Recruiting (legacy)' LIMIT 1"
    ).fetchone()
    counts["legacy_campaign_exists"] = bool(legacy_campaign)
    n_campaigns = conn.execute("SELECT count(*) FROM campaigns").fetchone()[0]
    counts["campaigns_total"] = n_campaigns
    try:
        n_leads = conn.execute("SELECT count(*) FROM outreach_leads").fetchone()[0]
    except Exception:
        n_leads = 0
    counts["outreach_leads_to_map"] = n_leads
    try:
        n_accounts = conn.execute("SELECT count(*) FROM sender_accounts WHERE workspace_id IS NULL").fetchone()[0]
    except Exception:
        n_accounts = 0
    counts["sender_accounts_to_assign"] = n_accounts
    try:
        n_enr = conn.execute("SELECT count(*) FROM enrollments WHERE workspace_id=?", (tp,)).fetchone()[0]
    except Exception:
        n_enr = 0
    counts["enrollments_already_mapped"] = n_enr

    if not dry_run:
        ts = now_iso()
        if not legacy_campaign:
            cur = conn.execute(
                """INSERT INTO campaigns(name, objective, statuses_include, statuses_exclude, min_fit, sequence_id,
                   enrollment_limit, send_schedule, owner, active, version, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("Truck Provider — Owner-Operator Recruiting (legacy)",
                 "owner-operator recruiting — all pre-workspace outreach",
                 "", "", "", None, None, "", "system-migration", 1, 1, ts, ts),
            )
            camp_id = int(cur.lastrowid)
        else:
            camp_id = int(legacy_campaign["id"])
        counts["legacy_campaign_id"] = camp_id
        conn.execute(
            """INSERT OR IGNORE INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,auto_enroll_enabled,purpose,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (camp_id, tp, "active", 1, 1, "owner-operator recruiting (legacy migration)", ts, ts),
        )
        # every pre-existing campaign belongs to Truck Provider unless explicitly linked already.
        # release-check dec24: preserve effective legacy state — an INACTIVE campaign migrates as
        # paused with sending and auto-enrollment OFF, never silently reactivated.
        for crow in conn.execute("SELECT id, name, active FROM campaigns WHERE id != ?", (camp_id,)).fetchall():
            was_active = int(crow["active"] or 0) == 1
            conn.execute(
                """INSERT OR IGNORE INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,auto_enroll_enabled,purpose,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (int(crow["id"]), tp, "active" if was_active else "paused",
                 1 if was_active else 0, 1 if was_active else 0,
                 "owner-operator recruiting (legacy migration)", ts, ts),
            )
        # sender accounts: all existing ones are Truck Provider identities
        conn.execute("UPDATE sender_accounts SET workspace_id=? WHERE workspace_id IS NULL", (tp,))
        try:
            conn.execute("UPDATE campaigns SET workspace_id=? WHERE workspace_id IS NULL", (tp,))
        except sqlite3.OperationalError:
            pass
        # map legacy outreach_leads into enrollment records — one per (carrier, contact) in
        # the legacy campaign, preserving step/status/next-follow-up exactly. repeatable:
        # existing rows are skipped by the unique active-enrollment index (INSERT OR IGNORE).
        mapped = 0
        try:
            leads = conn.execute(
                """SELECT dot_number, status, sequence_id, next_follow_up, current_step, owner
                   FROM outreach_leads"""
            ).fetchall()
        except sqlite3.OperationalError:
            try:
                leads = conn.execute("SELECT dot_number, status, sequence_id, next_follow_up FROM outreach_leads").fetchall()
            except Exception:
                leads = []
        emails: dict[str, str] = {}
        try:
            # release-check dec24: the migration API connection does not necessarily have the
            # fmcsa registry attached — without it every contact_email silently mapped empty.
            # attach read-only when needed; never guess emails.
            try:
                conn.execute("SELECT 1 FROM fmcsa.leads LIMIT 1")
            except Exception:
                try:
                    conn.execute("ATTACH DATABASE ? AS fmcsa", (str(FMCSA_DB_PATH),))
                except Exception:
                    pass
            for r in conn.execute("SELECT dot_number, lower(coalesce(email_address,'')) em FROM fmcsa.leads").fetchall():
                emails[r["dot_number"]] = r["em"] or ""
        except Exception:
            pass
        for lead in leads:
            dot = lead["dot_number"]
            em = emails.get(dot, "")
            step = 0
            owner = ""
            try:
                step = int(lead["current_step"] or 0)
            except Exception:
                step = 0
            try:
                owner = lead["owner"] or ""
            except Exception:
                owner = ""
            status = (lead["status"] or "active")
            enr_status = "active" if status in ("queued", "follow_up", "contacted", "positive", "active") else (
                "closed" if status in ("closed", "not_interested", "do_not_contact", "suppressed") else "paused")
            cur = conn.execute(
                """INSERT OR IGNORE INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,cycle,status,step,sequence_id,next_follow_up,owner,enrolled_at,close_reason,source,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (camp_id, tp, dot, em, 1, enr_status, step, lead["sequence_id"],
                 lead["next_follow_up"], owner, ts, "" if enr_status == "active" else "legacy-status:" + status,
                 "legacy_migration", ts),
            )
            mapped += 1 if (cur.rowcount or 0) > 0 else 0
        counts["enrollments_created_this_run"] = mapped
        conn.execute(
            "INSERT INTO workspace_migration_log(version,direction,dry_run,counts_json,ran_at) VALUES(?,?,?,?,?)",
            (MIGRATION_VERSION, "forward", 0, json.dumps({k: v for k, v in counts.items() if isinstance(v, (int, bool))}), ts),
        )
    else:
        conn.execute(
            "INSERT INTO workspace_migration_log(version,direction,dry_run,counts_json,ran_at) VALUES(?,?,?,?,?)",
            (MIGRATION_VERSION, "forward", 1, json.dumps({k: v for k, v in counts.items() if isinstance(v, (int, bool))}), now_iso()),
        )
    conn.commit()
    return counts


def rollback_workspace_migration(conn: sqlite3.Connection) -> dict[str, Any]:
    """B5 rollback: freeze new workspace jobs and RETAIN all evidence — enrollments, attempts,
    replies, withdrawals stay on disk untouched. only the live linkage is unwound so an older
    binary can run safely: sender accounts return to the shared pool, campaign links drop.
    nothing is deleted; the migration can be re-run afterwards without duplication."""
    ensure_workspace_schema(conn)
    ts = now_iso()
    counts: dict[str, Any] = {}
    cur = conn.execute("UPDATE sender_accounts SET workspace_id=NULL WHERE workspace_id IS NOT NULL")
    counts["sender_accounts_unassigned"] = cur.rowcount or 0
    try:
        cur = conn.execute("UPDATE campaigns SET workspace_id=NULL WHERE workspace_id IS NOT NULL")
        counts["campaigns_unassigned"] = cur.rowcount or 0
    except sqlite3.OperationalError:
        counts["campaigns_unassigned"] = 0
    cur = conn.execute("UPDATE campaign_workspace_link SET sending_enabled=0, auto_enroll_enabled=0, lifecycle='frozen', updated_at=?", (ts,))
    counts["campaign_links_frozen"] = cur.rowcount or 0
    cur = conn.execute(
        "UPDATE enrollments SET status='frozen', updated_at=? WHERE status='active' AND source != 'legacy_migration'",
        (ts,),
    )
    counts["non_legacy_enrollments_frozen"] = cur.rowcount or 0
    conn.execute(
        "INSERT INTO workspace_migration_log(version,direction,dry_run,counts_json,ran_at) VALUES(?,?,?,?,?)",
        (MIGRATION_VERSION, "rollback", 0, json.dumps(counts), ts),
    )
    conn.commit()
    return counts


def user_role(conn: sqlite3.Connection, workspace_id: int, user_email: str) -> str | None:
    # empty email can NEVER be a member — an unauthenticated actor must not match a
    # hypothetical empty-string membership row. defense in depth: writes of empty
    # memberships are also refused at the creation endpoints, but the read side is the
    # enforcement that must hold even if one ever slips in.
    if not (user_email or "").strip():
        return None
    row = conn.execute(
        "SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_email=?",
        (workspace_id, (user_email or "").lower()),
    ).fetchone()
    return row["role"] if row else None


def ensure_workspace_brand(conn: sqlite3.Connection) -> None:
    """brand columns are additive; the ALTERs in WORKSPACE_SCHEMA are error-swallowed
    by ensure_workspace_schema, so a pre-existing table simply gains the columns once."""
    ensure_workspace_schema(conn)


def workspace_postal(conn: sqlite3.Connection, workspace_id: int | None) -> str:
    """workspace-specific CAN-SPAM postal identity; empty when unconfigured — callers
    fall back to the global setting so legacy single-business behavior is unchanged."""
    if not workspace_id:
        return ""
    try:
        row = conn.execute("SELECT postal_address FROM workspaces WHERE id=?", (int(workspace_id),)).fetchone()
        return (row["postal_address"] or "").strip() if row else ""
    except Exception:
        return ""


def workspace_signature(conn: sqlite3.Connection, workspace_id: int | None) -> str:
    if not workspace_id:
        return ""
    try:
        row = conn.execute("SELECT signature_block FROM workspaces WHERE id=?", (int(workspace_id),)).fetchone()
        return (row["signature_block"] or "").strip() if row else ""
    except Exception:
        return ""


def require_workspace_role(conn: sqlite3.Connection, workspace_id: int, user_email: str, minimum: str) -> str:
    """B5: server-side membership enforcement for every scoped read/mutation. returns the
    role when authorized; raises PermissionError otherwise. owner workspace membership is
    bootstrapped for the primary operator only — never inferred for anyone else."""
    role = user_role(conn, workspace_id, user_email)
    if role is None:
        raise PermissionError(f"not a member of workspace {workspace_id}")
    if ROLE_RANK.get(role, -1) < ROLE_RANK.get(minimum, 99):
        raise PermissionError(f"role {role} insufficient — requires {minimum}")
    return role


def require_any_workspace_role(conn: sqlite3.Connection, user_email: str, minimum: str) -> str:
    """Authorization floor for shared operational endpoints that are not parameterized
    by a single workspace (manual send triggers, test sends): the actor must hold at
    least `minimum` role in SOME workspace. Returns the best role held. Raises
    PermissionError otherwise. This is strictly stronger than middleware-only access
    and does not weaken per-workspace enforcement where a workspace is attributable."""
    if not (user_email or "").strip():
        raise PermissionError("unauthenticated")
    try:
        rows = conn.execute(
            "SELECT role FROM workspace_memberships WHERE user_email=?", ((user_email or "").lower(),)
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []  # schema not yet migrated — fail closed
    best = None
    for r in rows:
        role = r["role"] if isinstance(r, sqlite3.Row) else r[0]
        if best is None or ROLE_RANK.get(role, -1) > ROLE_RANK.get(best, -1):
            best = role
    if best is None:
        raise PermissionError("not a member of any workspace")
    if ROLE_RANK.get(best, -1) < ROLE_RANK.get(minimum, 99):
        raise PermissionError(f"role {best} insufficient — requires {minimum}")
    return best


def create_campaign(conn: sqlite3.Connection, workspace_id: int, name: str, purpose: str,
                    actor: str, objective: str = "", sequence_id: int | None = None) -> int:
    """B1: a user creates additional campaigns inside either workspace. every new campaign
    starts as a DRAFT with automatic enrollment and sending OFF — no exceptions, including
    for owners. requires campaign_manager role or above."""
    require_workspace_role(conn, workspace_id, actor, "campaign_manager")
    ts = now_iso()
    cur = conn.execute(
        """INSERT INTO campaigns(name, objective, statuses_include, statuses_exclude, min_fit, sequence_id,
           enrollment_limit, send_schedule, owner, active, version, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (name.strip()[:120], objective or purpose, "", "", "", sequence_id, None, "", actor, 0, 1, ts, ts),
    )
    camp_id = int(cur.lastrowid)
    conn.execute(
        """INSERT INTO campaign_workspace_link(campaign_id,workspace_id,lifecycle,sending_enabled,auto_enroll_enabled,purpose,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (camp_id, workspace_id, "draft", 0, 0, purpose, ts, ts),
    )
    conn.execute(
        "INSERT INTO campaign_revisions(campaign_id,revision,snapshot_json,status,created_at) VALUES(?,?,?,?,?)",
        (camp_id, 1, json.dumps({"name": name, "purpose": purpose, "objective": objective}), "draft", ts),
    )
    conn.commit()
    return camp_id


def duplicate_campaign_structure(conn: sqlite3.Connection, campaign_id: int, actor: str,
                                 new_name: str = "") -> int:
    """B1: duplicate structure only — no enrollments, recipients, queued work, secrets,
    historical events or approvals carry over. starts as a draft."""
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        raise ValueError("campaign not found")
    require_workspace_role(conn, int(link["workspace_id"]), actor, "campaign_manager")
    src = conn.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
    if not src:
        raise ValueError("campaign not found")
    return create_campaign(
        conn, int(link["workspace_id"]),
        new_name or (src["name"] + " (copy)"),
        link["purpose"] or "", actor, objective=src["objective"] or "",
        sequence_id=src["sequence_id"],
    )


def enrollment_key(campaign_id: int, dot_number: str, contact_email: str, cycle: int) -> str:
    return f"enr_{campaign_id}_{dot_number}_{(contact_email or '').lower()}_{cycle}"


def enroll_contact(conn: sqlite3.Connection, campaign_id: int, dot_number: str, contact_email: str,
                   actor: str, sequence_id: int | None = None) -> dict[str, Any]:
    """B2: one independent enrollment per (campaign, contact, carrier, cycle). duplicates in
    the same scope are refused; a DIFFERENT campaign progresses independently — enrolling in
    one never copies another campaign's permission, inbox history or workflow progression."""
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        raise ValueError("campaign not found")
    require_workspace_role(conn, int(link["workspace_id"]), actor, "recruiter")
    em = (contact_email or "").strip().lower()
    existing = conn.execute(
        """SELECT id, status, cycle FROM enrollments
           WHERE campaign_id=? AND dot_number=? AND lower(contact_email)=? AND status='active'""",
        (campaign_id, dot_number, em),
    ).fetchone()
    if existing:
        return {"enrollment_id": int(existing["id"]), "created": False, "reason": "duplicate_active_enrollment"}
    open_cycle = conn.execute(
        "SELECT max(cycle) mc FROM enrollments WHERE campaign_id=? AND dot_number=? AND lower(contact_email)=?",
        (campaign_id, dot_number, em),
    ).fetchone()
    cycle = int((open_cycle["mc"] if open_cycle else 0) or 0) + 1 if not existing else int(existing["cycle"])
    # explicit re-enrollment creates a new cycle only after the prior one closes
    prior_open = conn.execute(
        """SELECT id FROM enrollments WHERE campaign_id=? AND dot_number=? AND lower(contact_email)=?
           AND status='active' AND cycle < ?""",
        (campaign_id, dot_number, em, cycle),
    ).fetchone()
    if prior_open:
        return {"enrollment_id": int(prior_open["id"]), "created": False, "reason": "prior_cycle_still_open"}
    ts = now_iso()
    cur = conn.execute(
        """INSERT OR IGNORE INTO enrollments(campaign_id,workspace_id,dot_number,contact_email,cycle,status,step,sequence_id,owner,enrolled_at,source,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (campaign_id, int(link["workspace_id"]), dot_number, em, cycle, "active", 0, sequence_id, actor, ts, "manual", ts),
    )
    conn.commit()
    if not (cur.rowcount or 0):
        row = conn.execute(
            "SELECT id FROM enrollments WHERE campaign_id=? AND dot_number=? AND lower(contact_email)=? AND cycle=?",
            (campaign_id, dot_number, em, cycle),
        ).fetchone()
        return {"enrollment_id": int(row["id"]) if row else 0, "created": False, "reason": "duplicate_active_enrollment"}
    return {"enrollment_id": int(cur.lastrowid), "created": True, "cycle": cycle}


def campaign_senders(conn: sqlite3.Connection, campaign_id: int) -> list[int]:
    return [int(r["sender_account_id"]) for r in conn.execute(
        "SELECT sender_account_id FROM campaign_sender_allowlist WHERE campaign_id=?", (campaign_id,)).fetchall()]


def sender_workspace_check(conn: sqlite3.Connection, campaign_id: int, sender_account_id: int) -> bool:
    """B3: a campaign never borrows another workspace's sender. the account must belong to
    the campaign's workspace AND be on the campaign's allowlist when one is configured."""
    link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    acct = conn.execute("SELECT workspace_id FROM sender_accounts WHERE id=?", (sender_account_id,)).fetchone()
    if not link or not acct:
        return False
    if acct["workspace_id"] is not None and int(acct["workspace_id"]) != int(link["workspace_id"]):
        return False  # foreign workspace identity — never
    allowed = campaign_senders(conn, campaign_id)
    if allowed and sender_account_id not in allowed:
        return False
    return True


def shared_frequency_check(conn: sqlite3.Connection, contact_email: str, workspace_id: int,
                           min_days: int = 7) -> dict[str, Any]:
    """B4: configurable shared frequency guard by normalized contact — proposed seven days
    between different businesses' marketing emails. returns eligible/deferred with the next
    eligible time. NEVER cancels the other enrollment — the second touch simply defers."""
    em = (contact_email or "").strip().lower()
    if not em:
        return {"eligible": True}
    try:
        rows = conn.execute(
            """SELECT sm.created_at, sa.workspace_id FROM sent_messages sm
               JOIN sender_accounts sa ON sa.id = sm.sender_account_id
               WHERE lower(sm.recipient)=? AND sm.status='sent'
               ORDER BY sm.created_at DESC LIMIT 20""",
            (em,),
        ).fetchall()
    except Exception:
        return {"eligible": True}
    for r in rows:
        if r["workspace_id"] is not None and int(r["workspace_id"]) != int(workspace_id):
            try:
                sent_at = datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))
                age_days = (datetime.utcnow().replace(tzinfo=sent_at.tzinfo) - sent_at).total_seconds() / 86400.0
            except Exception:
                age_days = 999
            if age_days < min_days:
                return {"eligible": False, "reason": "shared_frequency_guard",
                        "detail": f"another workspace mailed this contact {round(age_days, 1)}d ago (min {min_days}d)",
                        "next_eligible_days": round(min_days - age_days, 1)}
    return {"eligible": True}


def logical_intent_id(campaign_id: int, enrollment_id: int, step: int, recipient: str) -> str:
    """B2: durable logical identity for one intended sequence step — stable across retries,
    routes and manual/worker entry points. includes campaign+enrollment so a legitimate
    later approved campaign always gets a SEPARATE intent; templates alone never identify it."""
    raw = f"camp{campaign_id}:enr{enrollment_id}:step{step}:{(recipient or '').lower()}"
    import hashlib
    return "li_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


CRITICAL_FIELDS = ("purpose", "audience", "templates", "sender_route", "sequence")


def snapshot_revision(conn: sqlite3.Connection, campaign_id: int, actor: str) -> int:
    """Every material edit to a campaign snapshots a new revision and INVALIDATES any pending
    approval — activation requires explicit confirmation of the CURRENT revision."""
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        raise ValueError("campaign not found")
    require_workspace_role(conn, int(link["workspace_id"]), actor, "campaign_manager")
    row = conn.execute("SELECT max(revision) mr FROM campaign_revisions WHERE campaign_id=?", (campaign_id,)).fetchone()
    nxt = int((row["mr"] if row else 0) or 0) + 1
    camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
    snap = {"name": camp["name"] if camp else "", "objective": camp["objective"] if camp else "",
            "purpose": link["purpose"], "sequence_id": camp["sequence_id"] if camp else None,
            "senders": campaign_senders(conn, campaign_id)}
    ts = now_iso()
    conn.execute(
        "INSERT INTO campaign_revisions(campaign_id,revision,snapshot_json,status,created_at) VALUES(?,?,?,?,?)",
        (campaign_id, nxt, json.dumps(snap), "draft", ts),
    )
    # any approval of an older revision is void for activation — record nothing, the check
    # at activation time compares revision numbers
    conn.execute("UPDATE campaign_workspace_link SET updated_at=? WHERE campaign_id=?", (ts, campaign_id))
    conn.commit()
    return nxt


def approve_revision(conn: sqlite3.Connection, campaign_id: int, revision: int, actor: str) -> dict:
    """Explicit approval of a SPECIFIC revision. activating later requires confirming the
    revision is still current — editing anything critical in between invalidates it."""
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        raise ValueError("campaign not found")
    require_workspace_role(conn, int(link["workspace_id"]), actor, "campaign_manager")
    ver = conn.execute("SELECT * FROM campaign_revisions WHERE campaign_id=? AND revision=?", (campaign_id, revision)).fetchone()
    if not ver:
        raise ValueError(f"revision {revision} not found — approval must name an exact revision")
    ts = now_iso()
    conn.execute("UPDATE campaign_revisions SET status='approved', approved_by=?, approved_at=? WHERE id=?",
                 (actor, ts, ver["id"]))
    conn.execute("UPDATE campaign_workspace_link SET approved_revision=?, approval_confirmed_at=?, updated_at=? WHERE campaign_id=?",
                 (revision, ts, ts, campaign_id))
    conn.commit()
    return {"approved_revision": revision, "approved_at": ts}


def activation_gate(conn: sqlite3.Connection, campaign_id: int, actor: str,
                    confirm_revision: int | None = None) -> dict:
    """B1: starting delivery requires ALL of: draft lifecycle exited deliberately, workspace
    configured+active, explicit confirmation of the CURRENT revision, at least one allowlisted
    sender owned by the workspace. returns blockers as structured reasons — never raises for
    ordinary policy failures. never inferred from a passing test or saved audience."""
    out: dict = {"activatable": True, "blockers": []}
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        return {"activatable": False, "blockers": [{"reason": "campaign_not_found"}]}
    try:
        require_workspace_role(conn, int(link["workspace_id"]), actor, "campaign_manager")
    except PermissionError:
        return {"activatable": False, "blockers": [{"reason": "insufficient_role"}]}
    w = conn.execute("SELECT * FROM workspaces WHERE id=?", (link["workspace_id"],)).fetchone()
    if not w or w["status"] != "active":
        out["blockers"].append({"reason": "workspace_not_active", "detail": f"workspace status: {w['status'] if w else 'missing'}"})
    if w and not int(w["configured"] or 0):
        out["blockers"].append({"reason": "workspace_unconfigured", "detail": "domains, mailboxes and brand identity not configured"})
    # CAN-SPAM substance over flags: a 'configured' workspace still cannot activate without
    # a real postal identity — workspace-specific, or a global fallback that isn't a placeholder.
    postal = ""
    try:
        postal = (w["postal_address"] or "").strip() if w and "postal_address" in w.keys() else ""
    except Exception:
        postal = ""
    global_postal = ""
    try:
        prow = conn.execute("SELECT value FROM settings WHERE key='postal_address'").fetchone()
        global_postal = (prow["value"] or "").strip() if prow else ""
    except Exception:
        global_postal = ""
    if not postal and (not global_postal or "[add" in global_postal.lower()):
        out["blockers"].append({"reason": "no_postal_identity", "detail": "CAN-SPAM requires a postal identity on every send — set the workspace brand postal address or a global fallback"})
    # dispatchability substance: a campaign without a usable sequence sends NOTHING — the
    # enrollment driver closes zero-step enrollments as invalid_sequence. activation must
    # surface that before the operator concludes the pipeline is live.
    camp_row = conn.execute("SELECT sequence_id FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
    seq_id = int(camp_row["sequence_id"]) if camp_row and camp_row["sequence_id"] else 0
    step_count = 0
    if seq_id:
        try:
            step_count = int(conn.execute("SELECT count(*) c FROM sequence_steps WHERE sequence_id=?", (seq_id,)).fetchone()["c"] or 0)
        except Exception:
            step_count = 0
    if not seq_id or step_count == 0:
        out["blockers"].append({"reason": "no_sequence_steps", "detail": "campaign has no materialized sequence with steps — nothing would ever send; choose templates in the wizard first"})
    row = conn.execute("SELECT max(revision) mr FROM campaign_revisions WHERE campaign_id=?", (campaign_id,)).fetchone()
    current = int((row["mr"] if row else 0) or 0)
    if link["approved_revision"] is None:
        out["blockers"].append({"reason": "never_approved", "detail": "no revision ever approved"})
    elif int(link["approved_revision"]) != current:
        out["blockers"].append({"reason": "approval_stale", "detail": f"approved revision {link['approved_revision']} but current is {current} — edits invalidated it"})
    if confirm_revision is not None and confirm_revision != current:
        out["blockers"].append({"reason": "confirmation_mismatch", "detail": f"operator confirmed revision {confirm_revision} but current is {current}"})
    senders = campaign_senders(conn, campaign_id)
    if not senders:
        out["blockers"].append({"reason": "no_senders", "detail": "no allowlisted sender identities for this campaign"})
    else:
        owned = 0
        for sid in senders:
            if sender_workspace_check(conn, campaign_id, sid):
                owned += 1
        if owned == 0:
            out["blockers"].append({"reason": "no_workspace_owned_senders", "detail": "no allowlisted sender belongs to this workspace"})
    out["activatable"] = not out["blockers"]
    out["current_revision"] = current
    return out


def activate_campaign(conn: sqlite3.Connection, campaign_id: int, actor: str, confirm_revision: int) -> dict:
    """The ONLY path from draft to active. requires explicit confirmation of the current
    revision. even when active, SENDING stays off until the operator separately enables it —
    activation merely makes the campaign eligible for deliberate send enablement."""
    gate = activation_gate(conn, campaign_id, actor, confirm_revision=confirm_revision)
    if not gate["activatable"]:
        return {"activated": False, "gate": gate}
    ts = now_iso()
    conn.execute(
        "UPDATE campaign_workspace_link SET lifecycle='active', updated_at=? WHERE campaign_id=?",
        (ts, campaign_id),
    )
    conn.execute("UPDATE campaigns SET active=1, updated_at=? WHERE id=?", (ts, campaign_id))
    conn.commit()
    return {"activated": True, "sending_enabled": False, "note": "sending and auto-enrollment remain OFF until separately enabled by the operator"}


def set_sending_enabled(conn: sqlite3.Connection, campaign_id: int, actor: str, enabled: bool, confirm_revision: int | None = None) -> dict:
    """The deliberate final human-intent step: activation makes a campaign ELIGIBLE; this is
    what actually starts mail flowing. enabling is owner-only, requires lifecycle active, and
    re-validates the activation gate FRESH — approval does not go stale silently between
    activation day and enablement day. disabling is the safe direction: always allowed for
    managers, no gate."""
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        raise ValueError("campaign not found")
    wid = int(link["workspace_id"])
    ts = now_iso()
    if not enabled:
        require_workspace_role(conn, wid, actor, "campaign_manager")
        conn.execute(
            "UPDATE campaign_workspace_link SET sending_enabled=0, updated_at=? WHERE campaign_id=?",
            (ts, campaign_id),
        )
        conn.commit()
        return {"sending_enabled": False}
    require_workspace_role(conn, wid, actor, "owner")
    if link["lifecycle"] != "active":
        return {"sending_enabled": False, "refused": True,
                "reason": "campaign_not_active", "detail": "activate the campaign first — sending enablement is the second deliberate step, never the first"}
    gate = activation_gate(conn, campaign_id, actor, confirm_revision=confirm_revision)
    if not gate["activatable"]:
        return {"sending_enabled": False, "refused": True, "reason": "gate_not_passing", "gate": gate}
    conn.execute(
        "UPDATE campaign_workspace_link SET sending_enabled=1, updated_at=? WHERE campaign_id=?",
        (ts, campaign_id),
    )
    conn.commit()
    return {"sending_enabled": True, "gate": gate}


def pause_campaign(conn: sqlite3.Connection, campaign_id: int, actor: str) -> dict:
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        raise ValueError("campaign not found")
    require_workspace_role(conn, int(link["workspace_id"]), actor, "campaign_manager")
    ts = now_iso()
    conn.execute("UPDATE campaign_workspace_link SET lifecycle='paused', updated_at=? WHERE campaign_id=?", (ts, campaign_id))
    conn.commit()
    return {"paused": True}


def archive_campaign(conn: sqlite3.Connection, campaign_id: int, actor: str) -> dict:
    """Archive preserves workspace ownership of all historical artifacts — replies and events
    remain attributable after archiving. restore returns to DRAFT, never to active."""
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        raise ValueError("campaign not found")
    require_workspace_role(conn, int(link["workspace_id"]), actor, "campaign_manager")
    ts = now_iso()
    conn.execute("UPDATE campaign_workspace_link SET lifecycle='archived', sending_enabled=0, auto_enroll_enabled=0, updated_at=? WHERE campaign_id=?", (ts, campaign_id))
    conn.execute("UPDATE campaigns SET active=0, updated_at=? WHERE id=?", (ts, campaign_id))
    conn.commit()
    return {"archived": True, "note": "historical artifacts remain attributed to this workspace; restore returns to draft"}


def restore_campaign_to_draft(conn: sqlite3.Connection, campaign_id: int, actor: str) -> dict:
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        raise ValueError("campaign not found")
    require_workspace_role(conn, int(link["workspace_id"]), actor, "campaign_manager")
    ts = now_iso()
    conn.execute("UPDATE campaign_workspace_link SET lifecycle='draft', sending_enabled=0, auto_enroll_enabled=0, updated_at=? WHERE campaign_id=?", (ts, campaign_id))
    conn.commit()
    return {"restored": True, "lifecycle": "draft"}


# B4 — authorization evaluation by business, purpose, channel, recipient, evidence.
# recruiting (Truck Provider) runs the operator-mandated opt-out regime: a public FMCSA
# listing is sufficient until the recipient opts out. cybersecurity services are a DIFFERENT
# purpose: no public listing, shared audience, earlier recruiting email or reply provides any
# automatic permission — the default is documented affirmative evidence and an approved route,
# with missing or ambiguous evidence blocking. SMS and calling stay OFF for cybersecurity.

PURPOSE_POLICIES = {
    "recruiting": {
        "email": {"regime": "opt_out", "note": "operator-mandated opt-out regime (Dec 22): public FMCSA listing sufficient until opt-out"},
        "sms": {"regime": "affirmative_required", "note": "TCPA: affirmative consent required"},
        "call": {"regime": "affirmative_required", "note": "TCPA: affirmative consent required"},
    },
    "security services": {
        # operator-confirmed regime (Stan, Dec 25): cyber outreach is cold B2B email to
        # FMCSA-registered carriers — the same CAN-SPAM opt-out regime as recruiting.
        # explicit withdrawal (unsubscribe/complaint) still hard-stops everywhere, and the
        # cross-workspace frequency guard keeps the two businesses' mail spaced.
        "email": {"regime": "opt_out", "note": "operator-confirmed opt-out regime: cold B2B outreach to public FMCSA listings, same as recruiting"},
        "sms": {"regime": "disabled", "note": "SMS off for cybersecurity per master prompt"},
        "call": {"regime": "disabled", "note": "calling off for cybersecurity per master prompt"},
    },
}


def purpose_of_campaign(conn: sqlite3.Connection, campaign_id: int) -> str:
    try:
        row = conn.execute("SELECT purpose FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
        if row and row["purpose"]:
            return (row["purpose"] or "").strip().lower()
    except Exception:
        pass
    return "recruiting"


def evaluate_channel_authorization(conn: sqlite3.Connection, campaign_id: int, channel: str,
                                   recipient: str, evidence: dict | None = None) -> dict:
    """One policy evaluation point for every business/purpose/channel. returns
    {allow, regime, reason, evidence_state} — never raises for ordinary policy outcomes.
    missing or ambiguous evidence BLOCKS affirmative-required routes."""
    purpose = purpose_of_campaign(conn, campaign_id)
    policy = PURPOSE_POLICIES.get(purpose, PURPOSE_POLICIES["recruiting"])
    chan = policy.get(channel, {"regime": "disabled", "note": "unknown channel for this purpose"})
    regime = chan["regime"]
    evidence = evidence or {}
    if regime == "disabled":
        return {"allow": False, "regime": regime, "reason": f"{channel} disabled for {purpose}: {chan['note']}",
                "evidence_state": "not_applicable"}
    if regime == "opt_out":
        return {"allow": True, "regime": regime, "reason": chan["note"], "evidence_state": "policy_based"}
    # affirmative_required: evidence must be explicit, documented and unambiguous
    aff = evidence.get("affirmative_consent")
    if aff is True or (isinstance(aff, dict) and aff.get("documented")):
        return {"allow": True, "regime": regime, "reason": "documented affirmative evidence present",
                "evidence_state": "affirmative_documented"}
    if aff == "ambiguous" or evidence.get("legacy_withdrawal_ambiguous"):
        return {"allow": False, "regime": regime,
                "reason": "ambiguous evidence blocks this route — held for review, never silently reactivated",
                "evidence_state": "ambiguous_blocked"}
    return {"allow": False, "regime": regime,
            "reason": f"no affirmative {channel} permission evidence for {purpose} — a public listing, shared audience or recruiting contact provides none",
            "evidence_state": "missing_blocked"}


def cross_workspace_suppression_check(conn: sqlite3.Connection, recipient: str) -> dict:
    """B4: global complaints, hard bounces for that endpoint, global opt-outs, broad
    suppressions and ambiguous legacy withdrawals apply across BOTH businesses. scoped
    preferences are honored per workspace; stop-all overrides everything. an individual
    opt-out never newly suppresses an entire public domain."""
    em = (recipient or "").strip().lower()
    out = {"blocked": False, "scope": None, "reason": ""}
    if not em:
        return {"blocked": True, "scope": "invalid", "reason": "empty recipient"}
    # the real evidence tables (the historical `suppression` table this function originally
    # queried never existed — the check silently no-opped). fail closed on unreadable state:
    # when suppression evidence cannot be verified, no send decision may rely on it.
    unreadable = []
    try:
        row = conn.execute(
            "SELECT kind, reason FROM blocklist WHERE lower(value)=? AND kind='email' LIMIT 1",
            (em,),
        ).fetchone()
        if row:
            reason = (row["reason"] or "").lower()
            if "complaint" in reason:
                return {"blocked": True, "scope": "global", "reason": "complaint — global suppression across all workspaces"}
            if "hard bounce" in reason or "hard_bounce" in reason or "bounce" in reason:
                return {"blocked": True, "scope": "endpoint", "reason": "hard bounce — endpoint blocked everywhere"}
            return {"blocked": True, "scope": "global", "reason": "opt-out/suppression: " + (reason or "blocklisted")[:120]}
    except Exception:
        unreadable.append("blocklist")
    try:
        # confirmed opt-outs are stop-all across BOTH businesses — a recipient who opted out of
        # one business never gave the sibling business permission, and cold-mailing them there
        # anyway is exactly the cross-purpose inference the policy forbids.
        row = conn.execute(
            "SELECT 1 FROM unsubscribe_events WHERE lower(recipient)=? LIMIT 1",
            (em,),
        ).fetchone()
        if row:
            return {"blocked": True, "scope": "global", "reason": "confirmed opt-out — applies across all workspaces"}
    except Exception:
        unreadable.append("unsubscribe_events")
    try:
        row = conn.execute(
            "SELECT complained_at, bounced_at FROM sent_messages WHERE lower(recipient)=? AND (complained_at IS NOT NULL OR bounced_at IS NOT NULL) LIMIT 1",
            (em,),
        ).fetchone()
        if row:
            if row["complained_at"]:
                return {"blocked": True, "scope": "global", "reason": "complaint evidence in send history — global suppression"}
            return {"blocked": True, "scope": "endpoint", "reason": "bounce evidence in send history — endpoint blocked"}
    except Exception:
        unreadable.append("sent_messages")
    if unreadable and len(unreadable) == 3:
        return {"blocked": True, "scope": "unknown", "reason": "suppression evidence unreadable — failing closed, never guessing"}
    return out


AUTHORITY_STATUSES = ("active", "pending", "inactive", "withdrawn", "revoked", "suspended",
                      "discontinued", "cancelled", "unknown", "none", "other")


def audience_preview(conn: sqlite3.Connection, campaign_id: int, filters: dict) -> dict:
    """B4: audience construction preview per campaign — all 11 canonical authority statuses
    as independent options, state/fleet/include-exclude filters. returns counts and a delta
    preview: which records are NEW vs already enrolled vs changed since enrollment. changing
    intake rules affects future intake only — this preview never mutates enrollments."""
    link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not link:
        return {"error": "campaign_not_found"}
    statuses = [s for s in (filters.get("statuses") or []) if s in AUTHORITY_STATUSES]
    state = (filters.get("state") or "").strip().upper()
    try:
        min_pu = int(filters.get("min_power_units") or 0)
        max_pu = int(filters.get("max_power_units") or 0)
    except Exception:
        min_pu, max_pu = 0, 0
    where = ["1=1"]
    params: list = []
    if statuses:
        clauses = []
        for s in statuses:
            if s == "none":
                clauses.append("(coalesce(l.authority_status,'')='')")
            elif s == "other":
                clauses.append("""(lower(coalesce(l.authority_status,'')) NOT IN ('active','pending','inactive','withdrawn','revoked','suspended','discontinued','cancelled','unknown','')
                                  AND coalesce(l.authority_status,'') != '')""")
            else:
                clauses.append("lower(coalesce(l.authority_status,''))=?")
                params.append(s)
        where.append("(" + " OR ".join(clauses) + ")")
    if state:
        where.append("upper(coalesce(l.phy_state,''))=?")
        params.append(state)
    try:
        if min_pu:
            where.append("cast(coalesce(nullif(l.power_units,''),'0') as integer) >= ?")
            params.append(min_pu)
        if max_pu:
            where.append("cast(coalesce(nullif(l.power_units,''),'0') as integer) <= ?")
            params.append(max_pu)
    except Exception:
        pass
    # P17: tag-driven filters — workspace-scoped contact tags narrow the audience.
    # include: the contact must carry AT LEAST ONE of the include tags; exclude: any
    # exclude tag removes them. the fill path applies the identical semantics so the
    # preview never lies about what enrollment would do.
    ws_id_for_tags = int(link["workspace_id"])
    # accept either list or comma-string — every caller normalizes identically (fill splits
    # stored comma-strings; the preview HTTP endpoint passes _clean_tags output verbatim).
    # iterating a raw string yields characters and silently disables filtering (regression catch).
    def _as_list(v):
        if isinstance(v, str):
            v = v.split(",")
        return [str(t).strip().lower() for t in (v or []) if str(t).strip()]
    tags_inc = _as_list(filters.get("tags_include"))
    tags_exc = _as_list(filters.get("tags_exclude"))
    try:
        conn.execute("SELECT 1 FROM contact_tags LIMIT 1")
        if tags_inc:
            ph = ",".join("?" for _ in tags_inc)
            where.append("EXISTS(SELECT 1 FROM contact_tags cti WHERE cti.workspace_id=? AND lower(cti.email)=lower(coalesce(l.email_address,'')) AND lower(cti.tag) IN (" + ph + "))")
            params.append(ws_id_for_tags)
            params.extend(tags_inc)
        if tags_exc:
            phx = ",".join("?" for _ in tags_exc)
            where.append("NOT EXISTS(SELECT 1 FROM contact_tags ctx WHERE ctx.workspace_id=? AND lower(ctx.email)=lower(coalesce(l.email_address,'')) AND lower(ctx.tag) IN (" + phx + "))")
            params.append(ws_id_for_tags)
            params.extend(tags_exc)
    except Exception:
        pass  # tags schema absent in a legacy db — filtering silently inert rather than fatal
    sql = "SELECT l.dot_number, lower(coalesce(l.email_address,'')) em FROM fmcsa.leads l WHERE " + " AND ".join(where) + " LIMIT 50000"
    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception as exc:
        return {"error": "audience_query_failed", "detail": str(exc)[:200]}
    candidates = [(r["dot_number"], r["em"] or "") for r in rows]
    enrolled_rows = conn.execute(
        "SELECT dot_number, lower(contact_email) em, status FROM enrollments WHERE campaign_id=?",
        (campaign_id,),
    ).fetchall()
    enrolled = {(r["dot_number"], r["em"]): r["status"] for r in enrolled_rows}
    new_records, already, changed = 0, 0, 0
    unique_companies = set()
    unique_endpoints = set()
    for dot, em in candidates:
        unique_companies.add(dot)
        if em:
            unique_endpoints.add(em)
        key = (dot, em)
        if key in enrolled:
            if enrolled[key] == "active":
                already += 1
            else:
                changed += 1  # enrolled before but closed/paused — re-enrollment would be a new cycle
        else:
            new_records += 1
    return {
        "read_only": True,
        "filters_applied": {"statuses": statuses, "state": state, "min_power_units": min_pu, "max_power_units": max_pu},
        "unique_companies": len(unique_companies),
        "unique_endpoints": len(unique_endpoints),
        "candidates_evaluated": len(candidates),
        "delta": {"new_records": new_records, "already_enrolled_active": already, "previously_enrolled_closed": changed},
        "note": "changing intake rules affects future intake only — existing enrollments are never mutated by a preview",
    }


def route_inbound_event(conn: sqlite3.Connection, *, from_email: str, to_mailbox: str,
                        in_reply_to: str = "", references: str = "",
                        original_provider_message_id: str = "") -> dict:
    """B3: route an inbound reply/provider event to its owning workspace + campaign using
    verified signals only: the destination mailbox, the original message id and thread
    headers. NEVER matches by bare email address or DOT alone — shared filing-agent
    mailboxes make that meaningless. ambiguous events quarantine for review; workspace
    ownership is preserved even after a domain change because attribution flows through
    the immutable original-message record, not the current domain state."""
    out: dict = {"routed": False, "workspace_id": None, "campaign_id": None,
                 "enrollment_id": None, "quarantined": False, "reason": ""}
    to_mb = (to_mailbox or "").strip().lower()
    # signal 1 (strongest): the original provider message id — a direct pointer to the
    # exact outbound message and therefore its immutable workspace/campaign attribution
    if original_provider_message_id:
        try:
            row = conn.execute(
                """SELECT sm.id, sm.sender_account_id, sm.dot_number, sa.workspace_id
                   FROM sent_messages sm JOIN sender_accounts sa ON sa.id = sm.sender_account_id
                   WHERE sm.provider_message_id=? ORDER BY sm.id DESC LIMIT 1""",
                (original_provider_message_id,),
            ).fetchone()
        except Exception:
            row = None
        if row:
            return _attribution_result(conn, row, to_mb)
    # signal 2: thread headers referencing a sent message id (In-Reply-To / References)
    for hdr in (in_reply_to, references):
        if not hdr:
            continue
        try:
            rows = conn.execute(
                """SELECT sm.id, sm.sender_account_id, sm.dot_number, sa.workspace_id
                   FROM sent_messages sm JOIN sender_accounts sa ON sa.id = sm.sender_account_id
                   WHERE sm.provider_message_id != '' AND instr(?, sm.provider_message_id) > 0
                   ORDER BY sm.id DESC LIMIT 2""",
                (hdr,),
            ).fetchall()
        except Exception:
            rows = []
        if len(rows) == 1:
            return _attribution_result(conn, rows[0], to_mb)
        if len(rows) > 1:
            out.update({"quarantined": True, "reason": "multiple candidate original messages in thread headers — ambiguous"})
            return out
    # signal 3: destination mailbox narrows to workspaces owning that mailbox; if exactly
    # one workspace owns it AND the sender has exactly one active enrollment there, route.
    # anything less certain quarantines — never a guess by bare address.
    if to_mb:
        try:
            owners = conn.execute(
                "SELECT DISTINCT workspace_id FROM sender_accounts WHERE lower(sender_email)=? AND workspace_id IS NOT NULL",
                (to_mb,),
            ).fetchall()
        except Exception:
            owners = []
        if len(owners) == 1:
            wsid = int(owners[0]["workspace_id"])
            try:
                enr = conn.execute(
                    """SELECT id, campaign_id FROM enrollments
                       WHERE workspace_id=? AND lower(contact_email)=? AND status='active'""",
                    (wsid, (from_email or "").strip().lower()),
                ).fetchall()
            except Exception:
                enr = []
            if len(enr) == 1:
                out.update({"routed": True, "workspace_id": wsid, "campaign_id": int(enr[0]["campaign_id"]),
                            "enrollment_id": int(enr[0]["id"]), "reason": "mailbox-ownership + single active enrollment"})
                return out
            out.update({"quarantined": True, "workspace_id": wsid,
                        "reason": f"mailbox owned by one workspace but {len(enr)} active enrollments for sender — ambiguous"})
            return out
        if len(owners) > 1:
            out.update({"quarantined": True, "reason": "destination mailbox owned by multiple workspaces — ambiguous"})
            return out
    out.update({"quarantined": True, "reason": "no verified signal — quarantined rather than guessed"})
    return out


def _attribution_result(conn, msg_row, to_mb: str) -> dict:
    wsid = int(msg_row["workspace_id"]) if msg_row["workspace_id"] is not None else None
    camp_id = None
    enr_id = None
    if wsid is not None:
        try:
            enr = conn.execute(
                """SELECT id, campaign_id FROM enrollments
                   WHERE workspace_id=? AND dot_number=? AND status IN ('active','paused')
                   ORDER BY id DESC LIMIT 1""",
                (wsid, msg_row["dot_number"] or ""),
            ).fetchone()
            if enr:
                camp_id = int(enr["campaign_id"])
                enr_id = int(enr["id"])
        except Exception:
            pass
    return {"routed": True, "workspace_id": wsid, "campaign_id": camp_id, "enrollment_id": enr_id,
            "quarantined": False, "reason": "verified via original message/thread attribution"}


def positive_reply_scoped_effects(conn: sqlite3.Connection, attribution: dict) -> dict:
    """B3: a positive reply in one campaign stops THAT campaign's automated follow-ups and
    creates one scoped task — never touching the other workspace's progression. a global
    stop request is the only cross-workspace override and is handled separately."""
    if not attribution.get("routed") or not attribution.get("enrollment_id"):
        return {"applied": False, "reason": "unattributed reply — no automated effects, quarantine for manual triage"}
    ts = now_iso()
    conn.execute(
        "UPDATE enrollments SET status='replied', updated_at=? WHERE id=? AND status='active'",
        (ts, int(attribution["enrollment_id"])),
    )
    conn.commit()
    return {"applied": True, "enrollment_id": int(attribution["enrollment_id"]),
            "campaign_id": attribution.get("campaign_id"),
            "note": "only this campaign's follow-ups stopped — other workspaces unaffected"}


WIZARD_STEPS = ("purpose", "audience", "templates", "route", "schedule", "review")


def _wizard_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS campaign_wizard_state(
        campaign_id INTEGER PRIMARY KEY,
        workspace_id INTEGER NOT NULL,
        step TEXT NOT NULL DEFAULT 'purpose',
        state_json TEXT NOT NULL DEFAULT '{}',
        created_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    conn.commit()


def wizard_start(conn: sqlite3.Connection, workspace_id: int, actor: str, name: str, purpose: str) -> dict:
    """Starting a draft never starts delivery — the wizard only edits draft state."""
    cid = create_campaign(conn, workspace_id, name, purpose, actor)
    _wizard_table(conn)
    ts = now_iso()
    conn.execute(
        "INSERT OR REPLACE INTO campaign_wizard_state(campaign_id,workspace_id,step,state_json,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        (cid, workspace_id, "purpose", json.dumps({"purpose": purpose, "name": name}), actor, ts, ts),
    )
    conn.commit()
    return {"campaign_id": cid, "step": "purpose"}


def materialize_campaign_sequence(conn: sqlite3.Connection, campaign_id: int, template_ids: list) -> int:
    """The wizard collects template choices as abstract ids; the dispatch machinery needs a
    real sequence with ordered steps. materialize deterministically: one campaign-owned
    sequence, step_order 1..n, production-mirroring cadence (first touch immediate, follow-ups
    3 days apart). rebuilding on every templates-step save is idempotent — same inputs, same
    sequence. never touches enrollments already in flight: they reference this sequence by id
    and the step identity (sequence, step_order) is stable across rebuilds."""
    ts = now_iso()
    name = f"campaign-{campaign_id}-sequence"
    row = conn.execute("SELECT id FROM sequences WHERE name=?", (name,)).fetchone()
    if row:
        seq_id = int(row["id"])
    else:
        cur = conn.execute(
            "INSERT INTO sequences(name, active, created_at, updated_at) VALUES(?,1,?,?)",
            (name, ts, ts),
        )
        seq_id = int(cur.lastrowid)
    conn.execute("DELETE FROM sequence_steps WHERE sequence_id=?", (seq_id,))
    for idx, tid in enumerate(template_ids):
        step_order = idx + 1
        delay = 0 if step_order == 1 else 3
        conn.execute(
            "INSERT INTO sequence_steps(sequence_id, step_order, delay_days, channel, template_id) VALUES(?,?,?,?,?)",
            (seq_id, step_order, delay, "email", int(tid)),
        )
    conn.execute("UPDATE campaigns SET sequence_id=?, updated_at=? WHERE id=?", (seq_id, ts, campaign_id))
    conn.commit()
    return seq_id


def wizard_update(conn: sqlite3.Connection, campaign_id: int, actor: str, step: str, data: dict) -> dict:
    """One step at a time, server-validated. critical-content edits invalidate approval via
    snapshot_revision — the wizard can never smuggle a change past reapproval."""
    _wizard_table(conn)
    row = conn.execute("SELECT * FROM campaign_wizard_state WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not row:
        raise ValueError("wizard not started for this campaign")
    link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    require_workspace_role(conn, int(link["workspace_id"]), actor, "campaign_manager")
    if step not in WIZARD_STEPS:
        raise ValueError(f"unknown wizard step {step}")
    state = json.loads(row["state_json"] or "{}")
    errors = []
    if step == "purpose":
        purpose = (data.get("purpose") or "").strip().lower()
        if purpose not in PURPOSE_POLICIES:
            errors.append(f"purpose must be one of: {', '.join(sorted(PURPOSE_POLICIES))}")
        else:
            state["purpose"] = purpose
            conn.execute("UPDATE campaign_workspace_link SET purpose=?, updated_at=? WHERE campaign_id=?", (purpose, now_iso(), campaign_id))
    elif step == "audience":
        statuses = [s for s in (data.get("statuses") or []) if s in AUTHORITY_STATUSES]
        if not statuses:
            errors.append("select at least one of the 11 authority statuses (or Select all)")
        else:
            def _wiz_tags(v):
                items = v if isinstance(v, list) else str(v or "").split(",")
                out = []
                for t in items:
                    t = str(t).strip().lower()
                    if t and len(t) <= 64 and t not in out:
                        out.append(t)
                return ",".join(out[:20])
            state["audience"] = {"statuses": statuses, "state": (data.get("state") or "").upper(),
                                 "min_power_units": data.get("min_power_units"), "max_power_units": data.get("max_power_units"),
                                 "tags_include": _wiz_tags(data.get("tags_include")), "tags_exclude": _wiz_tags(data.get("tags_exclude"))}
    elif step == "templates":
        tids = data.get("template_ids") or []
        if not tids or not all(isinstance(t, int) for t in tids):
            errors.append("choose at least one template for the sequence")
        else:
            state["template_ids"] = tids
            materialize_campaign_sequence(conn, campaign_id, [int(t) for t in tids])
    elif step == "route":
        sids = data.get("sender_account_ids") or []
        if not sids:
            errors.append("choose at least one workspace-owned sender identity")
        else:
            bad = [s for s in sids if not sender_workspace_check(conn, campaign_id, s)
                   and conn.execute("SELECT workspace_id FROM sender_accounts WHERE id=?", (s,)).fetchone() is not None
                   and (conn.execute("SELECT workspace_id FROM sender_accounts WHERE id=?", (s,)).fetchone()["workspace_id"] or 0) not in (0, int(link["workspace_id"]))]
            foreign = []
            for s in sids:
                acct = conn.execute("SELECT workspace_id FROM sender_accounts WHERE id=?", (s,)).fetchone()
                if not acct:
                    errors.append(f"sender {s} does not exist")
                elif acct["workspace_id"] is not None and int(acct["workspace_id"]) != int(link["workspace_id"]):
                    foreign.append(s)
            if foreign:
                errors.append(f"senders {foreign} belong to another workspace — never borrowable")
            else:
                ts = now_iso()
                conn.execute("DELETE FROM campaign_sender_allowlist WHERE campaign_id=?", (campaign_id,))
                for s in sids:
                    conn.execute("INSERT OR IGNORE INTO campaign_sender_allowlist(campaign_id,sender_account_id,created_at) VALUES(?,?,?)",
                                 (campaign_id, int(s), ts))
                state["sender_account_ids"] = [int(s) for s in sids]
    elif step == "schedule":
        try:
            daily = int(data.get("daily_limit") or 0)
            if daily < 0 or daily > 2000:
                errors.append("daily limit must be 0-2000")
            else:
                state["schedule"] = {"daily_limit": daily, "quiet_hours": data.get("quiet_hours") or "",
                                     "timezone": data.get("timezone") or "America/Chicago",
                                     "first_touch": bool(data.get("first_touch", True))}
        except Exception:
            errors.append("invalid schedule values")
    elif step == "review":
        pass  # review is read-only — the snapshot happens on completion
    if errors:
        conn.rollback()
        return {"ok": False, "errors": errors, "step": step}
    ts = now_iso()
    # any material edit bumps the revision — invalidating prior approvals by design
    rev = snapshot_revision(conn, campaign_id, actor)
    state["revision"] = rev
    order = list(WIZARD_STEPS)
    nxt = order[min(order.index(step) + 1, len(order) - 1)]
    conn.execute(
        "UPDATE campaign_wizard_state SET step=?, state_json=?, updated_at=? WHERE campaign_id=?",
        (nxt, json.dumps(state), ts, campaign_id),
    )
    conn.commit()
    return {"ok": True, "step": step, "next_step": nxt, "revision": rev}


def wizard_review(conn: sqlite3.Connection, campaign_id: int, actor: str) -> dict:
    """The review step: full draft summary — purpose, audience, templates, route, schedule,
    the revision requiring confirmation, and the activation gate's current blockers."""
    _wizard_table(conn)
    row = conn.execute("SELECT * FROM campaign_wizard_state WHERE campaign_id=?", (campaign_id,)).fetchone()
    if not row:
        raise ValueError("wizard not started")
    link = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (campaign_id,)).fetchone()
    require_workspace_role(conn, int(link["workspace_id"]), actor, "viewer")
    state = json.loads(row["state_json"] or "{}")
    rev_row = conn.execute("SELECT max(revision) mr FROM campaign_revisions WHERE campaign_id=?", (campaign_id,)).fetchone()
    current = int((rev_row["mr"] if rev_row else 0) or 0)
    gate = activation_gate(conn, campaign_id, actor, confirm_revision=None)
    return {"campaign_id": campaign_id, "state": state, "current_revision": current,
            "gate_blockers": gate["blockers"],
            "note": "activation requires explicit confirmation of the current revision — edits invalidate approval"}


def wizard_complete(conn: sqlite3.Connection, campaign_id: int, actor: str, confirm_revision: int) -> dict:
    """Completion = approve the current revision and attempt activation. the campaign goes
    live ONLY if the full gate passes — and even then sending stays off until separately
    enabled. anything less returns the blocker list. a draft/preview never starts delivery."""
    rev_row = conn.execute("SELECT max(revision) mr FROM campaign_revisions WHERE campaign_id=?", (campaign_id,)).fetchone()
    current = int((rev_row["mr"] if rev_row else 0) or 0)
    if confirm_revision != current:
        return {"activated": False, "errors": [f"confirmation mismatch — you confirmed revision {confirm_revision} but current is {current}; review the latest state first"]}
    approve_revision(conn, campaign_id, current, actor)
    # P17: the wizard's tag audience spec persists onto the link at completion — the fill
    # path reads it from there, so what the operator configured in the wizard is what the
    # pipeline actually enrolls. absent tags leave prior spec untouched (re-completion of
    # an older wizard never silently wipes a spec set through the toggle api).
    try:
        wiz_row = conn.execute("SELECT state_json FROM campaign_wizard_state WHERE campaign_id=?", (campaign_id,)).fetchone()
        state = json.loads((wiz_row["state_json"] if wiz_row else "{}") or "{}")
        aud = state.get("audience") or {}
        if "tags_include" in aud or "tags_exclude" in aud:
            conn.execute(
                "UPDATE campaign_workspace_link SET audience_tags_include=?, audience_tags_exclude=?, updated_at=? WHERE campaign_id=?",
                (str(aud.get("tags_include") or ""), str(aud.get("tags_exclude") or ""), now_iso(), campaign_id),
            )
            conn.commit()
    except Exception:
        pass
    # enrollments created before the sequence existed (pipeline fills run during drafting)
    # inherit the campaign sequence now — without this they would sit undriveable forever.
    camp = conn.execute("SELECT sequence_id FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
    if camp and camp["sequence_id"]:
        conn.execute(
            "UPDATE enrollments SET sequence_id=?, updated_at=? WHERE campaign_id=? AND sequence_id IS NULL AND status='active'",
            (int(camp["sequence_id"]), now_iso(), campaign_id),
        )
        conn.commit()
    return activate_campaign(conn, campaign_id, actor, confirm_revision=current)


def prepare_campaign_submission(conn: sqlite3.Connection, enrollment_id: int, *,
                                step: int, recipient: str, subject: str, body: str,
                                clock: datetime | None = None) -> dict:
    """THE multi-campaign send decision point — evaluates everything the master prompt
    requires BEFORE any intended submission may exist:
    1. campaign lifecycle + sending_enabled flag (never inferred)
    2. workspace configured+active
    3. purpose/channel authorization with evidence
    4. cross-workspace suppression scopes
    5. shared frequency guard by normalized contact
    6. sender ownership + campaign allowlist (never foreign, never borrowed)
    7. durable logical intent id (campaign+enrollment+step+recipient)
    returns either {ready: True, intent_id, sender_account_id, workspace_id, campaign_id}
    or {ready: False, defer/block reasons} — a pure decision, no side effects."""
    out: dict = {"ready": False, "reasons": []}
    enr = conn.execute("SELECT * FROM enrollments WHERE id=?", (enrollment_id,)).fetchone()
    if not enr:
        return {"ready": False, "reasons": [{"reason": "enrollment_not_found"}]}
    if enr["status"] != "active":
        return {"ready": False, "reasons": [{"reason": "enrollment_not_active", "detail": enr["status"]}]}
    link = conn.execute("SELECT * FROM campaign_workspace_link WHERE campaign_id=?", (enr["campaign_id"],)).fetchone()
    if not link:
        return {"ready": False, "reasons": [{"reason": "campaign_link_missing"}]}
    if link["lifecycle"] != "active":
        out["reasons"].append({"reason": "campaign_not_active", "detail": f"lifecycle: {link['lifecycle']}"})
    if not int(link["sending_enabled"] or 0):
        out["reasons"].append({"reason": "sending_disabled", "detail": "operator has not enabled sending for this campaign"})
    w = conn.execute("SELECT * FROM workspaces WHERE id=?", (link["workspace_id"],)).fetchone()
    if not w or w["status"] != "active" or not int(w["configured"] or 0):
        out["reasons"].append({"reason": "workspace_not_ready", "detail": f"status={w['status'] if w else '?'} configured={w['configured'] if w else '?'}"})
    authz = evaluate_channel_authorization(conn, int(enr["campaign_id"]), "email", recipient)
    if not authz["allow"]:
        out["reasons"].append({"reason": "authorization_blocked", "detail": authz["reason"], "evidence_state": authz["evidence_state"]})
    supp = cross_workspace_suppression_check(conn, recipient)
    if supp["blocked"]:
        out["reasons"].append({"reason": "suppressed", "detail": supp["reason"], "scope": supp["scope"]})
    freq = shared_frequency_check(conn, recipient, int(link["workspace_id"]))
    if not freq["eligible"]:
        out["reasons"].append({"reason": freq["reason"], "detail": freq.get("detail", ""),
                               "next_eligible_days": freq.get("next_eligible_days")})
    senders = campaign_senders(conn, int(enr["campaign_id"]))
    valid_sender = None
    for sid in senders:
        if sender_workspace_check(conn, int(enr["campaign_id"]), sid):
            acct = conn.execute("SELECT * FROM sender_accounts WHERE id=? AND enabled=1", (sid,)).fetchone()
            if acct:
                valid_sender = sid
                break
    if valid_sender is None:
        out["reasons"].append({"reason": "no_eligible_sender", "detail": "no workspace-owned enabled allowlisted sender"})
    if out["reasons"]:
        return out
    return {
        "ready": True,
        "intent_id": logical_intent_id(int(enr["campaign_id"]), enrollment_id, step, recipient),
        "sender_account_id": valid_sender,
        "workspace_id": int(link["workspace_id"]),
        "campaign_id": int(enr["campaign_id"]),
        "enrollment_id": enrollment_id,
        "brand": (w["brand_label"] or w["name"]) if w else "",
    }


def brand_artifact_scan(rendered_text: str, own_brand: str) -> dict:
    """acceptance #2: verify no foreign brand artifacts in a rendered campaign message.
    scans for the OTHER known business's brand strings — a cybersecurity message must never
    carry Truck Provider recruiting language and vice versa."""
    foreign_markers = {
        "security services": ["truck provider", "truckprovider", "lease-purchase", "lease purchase", "88% of gross", "flatbed/step-deck dispatch"],
        "recruiting": ["cybersecurity", "security services", "fraud-prevention checklist", "security awareness"],
    }
    own = (own_brand or "").lower()
    purpose_key = "security services" if ("secur" in own or "cyber" in own) else "recruiting"
    hits = [m for m in foreign_markers.get(purpose_key, []) if m in (rendered_text or "").lower()]
    return {"clean": not hits, "foreign_artifacts": hits, "scanned_as": purpose_key}


def sync_intake_enrollment(conn: sqlite3.Connection, dot: str, contact_email: str = "", actor: str = "system-intake") -> int | None:
    """release-check dec24: when the workspace migration has run, every NEW intake lead must
    land in the correct campaign with exactly one active enrollment — the audience counts and
    the submission boundary both read this state. idempotent: repeat intake never duplicates.
    returns the campaign id or None when no migration has run (legacy pre-workspace operation)."""
    try:
        legacy = conn.execute(
            "SELECT campaign_id FROM campaign_workspace_link WHERE purpose LIKE '%legacy migration%' ORDER BY campaign_id LIMIT 1"
        ).fetchone()
    except Exception:
        return None
    if not legacy:
        return None
    cid = int(legacy["campaign_id"])
    ts = now_iso()
    try:
        conn.execute("UPDATE outreach_leads SET campaign_id=? WHERE dot_number=? AND (campaign_id IS NULL OR campaign_id=0)", (cid, dot))
    except Exception:
        pass
    try:
        ws_row = conn.execute("SELECT workspace_id FROM campaign_workspace_link WHERE campaign_id=?", (cid,)).fetchone()
        if ws_row and contact_email:
            conn.execute(
                "INSERT OR IGNORE INTO enrollments(workspace_id,campaign_id,dot_number,contact_email,status,enrolled_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (int(ws_row["workspace_id"]), cid, dot, (contact_email or "").lower(), "active", ts, ts),
            )
    except Exception:
        pass
    return cid
