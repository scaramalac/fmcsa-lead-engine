# Module boundaries (P11)

This document defines the ownership and dependency rules for the codebase. It is
descriptive of the current state and prescriptive for new code: when you add
functionality, put it in the module that owns that concern.

## The two databases (hard boundary)

| database | file | character | owner modules |
|---|---|---|---|
| registry | `data/fmcsa_leads.db` | read-mostly market data: FMCSA census, carrier records, ingestion output | `ingest.py`, `app/main.py` (read paths) |
| operational | `data/outreach.db` | read-write transactional: campaigns, enrollments, sends, replies, templates, workspaces, audit | everything else |

Rules:
- Operational code never writes to the registry database. Registry data is
  refreshed by ingestion jobs only.
- The registry is attached read-only into operational connections where joins are
  needed (`ensure_fmcsa_attached`). Never copy registry rows into operational
  tables as a substitute for a join — the registry is the source of truth.
- Both databases are sqlite today; see `POSTGRES_MIGRATION.md` for the evolution path.

## Module map

| module | owns | must not own |
|---|---|---|
| `app/ses.py` | the single authorized submission path: send_email, suppression enforcement, sender accounts, capacity reservation, settings, tracking, verification probes, mailbox verification | UI copy, workspace membership rules |
| `app/outreach.py` | CRM: outreach leads, events, statuses, templates + versions, sequences, queue summary, notifications | sending mechanics (it enqueues; `ses.py` dispatches) |
| `app/workspace_api.py` | workspace lifecycle, branding, readiness, senders, audit log reads, tags, assignments, provisioning, A/B endpoints | send dispatch |
| `app/workspaces.py` | workspace/membership model, role hierarchy, bootstrap of base workspaces | HTTP endpoints |
| `app/authx.py` | authentication, sessions, the `audit_log` table name (auth events) | workspace audit (that is `workspace_audit_log`, owned by `app/audit.py`) |
| `app/audit.py` | append-only workspace audit (`workspace_audit_log`) | auth events |
| `app/tags.py` / `app/assignments.py` | contact tags, thread assignments | anything else |
| `app/main.py` | registry-facing read APIs, lead search, app wiring | operational writes |
| `app/clock.py` | all business-time math (America/Chicago, IANA-aware) | — |
| `app/dnsverify.py` | DNS readiness checks (SPF/DKIM/DMARC) | sending |
| `ingest.py` + `scripts/` | offline data pipelines | runtime request paths |

## Dependency rules

1. **One submission path.** All sending — workers, manual, scheduled, broadcast,
   follow-ups, retries — routes through the authorized submission mechanism in
   `ses.py`. There is no legitimate second path. If you think you need one, stop.
2. **Layering:** HTTP endpoints → workspace/permission check → domain logic →
   `connect()`/`rows()` helpers. Domain logic must be importable and testable
   without a Request object wherever practical.
3. **Workspace scoping is not optional.** Every query touching sends, replies,
   templates, enrollments or analytics must be workspace-scoped. The scoping
   parameter threads from the request; legacy/unscoped rows belong to the
   truck-provider workspace by attribution rules in `workspaces.py`.
4. **Clock discipline.** Business-day math uses `app/clock.py` / zoneinfo.
   `datetime('now')` SQL defaults are forbidden in new schema (enforced by
   `tests/test_single_clock.py`); timestamps are written explicitly in UTC ISO.
5. **Settings** flow through `get_setting`/`ses_settings`; secrets (app passwords)
   are Fernet-encrypted at rest (`enc_password`) and never returned by any API.
6. **Migrations are additive and idempotent.** Schema setup functions
   (`ensure_*_schema`) run at startup and must be safe to re-run. Data repairs
   go in `scripts/` with a backup first, never silent in-request mutation.

## Adding a new module — checklist

- single clear concern, named for it
- `ensure_<thing>_schema` if it owns tables; idempotent
- workspace-scoped from day one if it touches tenant data
- tests in `tests/test_<thing>.py` using the disposable-db fixture pattern
- registered here
