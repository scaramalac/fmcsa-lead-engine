# PostgreSQL migration design (P12)

Status: **design only — do not start migration work**. sqlite is the correct
choice at current scale (2 workspaces, ~900 sends/day, single-node deploy).
This document exists so that when the triggers fire, the migration is a
planned execution rather than an emergency.

## Trigger conditions (any two)

- sustained sending volume > 5,000/day across workspaces
- concurrent worker count > 4 with observed `database is locked` retries
  in logs (today: essentially zero — WAL + busy_timeout hold fine)
- tenant count > 10 active workspaces
- need for multi-node deploys (horizontal scaling) — sqlite pins us to one node

## What changes

### Database topology

Today two files: `fmcsa_leads.db` (registry, read-mostly) and `outreach.db`
(operational). In PostgreSQL these become **two schemas in one cluster**
(`registry` and `ops`) or two databases — decided at migration time. The
cross-database ATTACH pattern (`ensure_fmcsa_attached`) becomes simple
cross-schema joins, which actually simplifies code.

### sqlite idioms that must be rewritten (inventory)

| idiom | count approximation | postgres replacement |
|---|---|---|
| `INSERT OR IGNORE` | dozens (tags, memberships, enrollments) | `INSERT ... ON CONFLICT DO NOTHING` |
| `ON CONFLICT(...) DO UPDATE` | several (assignments, settings) | same syntax — postgres supports it, mostly compatible |
| `conn.lastrowid` | many | `INSERT ... RETURNING id` |
| `datetime('now')` in SQL | eliminated in schema; may remain in queries | `now()` — but prefer app-side explicit UTC (clock discipline) |
| `?` paramstyle | everywhere | psycopg uses `%s` — biggest mechanical change |
| `sqlite3.Row` tuple+dict access | everywhere | psycopg rows are tuples; use `psycopg.rows.dict_row` or RealDictCursor |
| `ATTACH` for registry joins | `ensure_fmcsa_attached` | schema-qualified join, delete the mechanism |
| `PRAGMA journal_mode=WAL`, `busy_timeout` | connect-time | not applicable — delete |
| type affinity (`INTEGER` storing bools as 0/1) | pervasive | real BOOLEAN columns in new schema; migration must cast |

### Connectivity layer

Introduce a thin `app/db.py` abstraction BEFORE migrating: `connect()`,
`rows()`, `execute()` wrappers with a paramstyle adapter, so call sites don't
all change at once. This is the riskiest part of the migration and must land
as its own PR with zero behavioral change (sqlite still underneath), fully
covered by the existing suite.

### Migration execution plan (when triggered)

1. **Phase 0 — abstraction PR**: `app/db.py` wrapper, suite green on sqlite.
2. **Phase 1 — schema translation**: SQL DDL for postgres, generated from the
   `ensure_*_schema` functions. Boolean/int casting rules documented per table.
3. **Phase 2 — dual-run validation**: test suite runs against BOTH sqlite and
   postgres in CI (pytest fixture parameterized by `DATABASE_URL`). Fix every
   divergence. This is where the real work is — expect 1-2 weeks.
4. **Phase 3 — data migration script**: dump/verify/load with row-count and
   checksum validation per table. Encrypted secrets (Fernet) are
   database-format-independent and move as-is.
5. **Phase 4 — production cutover**: maintenance window, final incremental
   sync, config flip, rollback plan = keep sqlite files untouched for 30 days.
6. **Phase 5 — cleanup**: remove sqlite codepaths only after 30 days stable.

## What does NOT change

- Clock discipline, workspace scoping rules, the single submission path,
  audit append-only semantics — all architectural invariants survive.
- The registry ingestion pipeline is already batch-oriented and barely
  cares about the store.

## Risks

- **Silent semantic drift** (sqlite type affinity hiding bugs that postgres
  strictness exposes) — mitigated by Phase 2 dual-run.
- **Paramstyle conversion typos** — mitigated by the db.py adapter centralizing it.
- **Downtime** — mitigated by incremental sync; expect < 30 min cutover window.
