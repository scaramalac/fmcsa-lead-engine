# Round n3 Send-Queue State Machine Adversarial Findings

**YOURNAME:** OC-14

## Lane: send-queue state machine adversarial probe (round n3)

### Verify-only lane

The send-queue state machine in `app/outreach.py` must resist adversarial edge cases:
- Double dispatch under concurrent workers
- Cancelled send resurrection
- Frequency guard bypass
- Workspace queue starvation
- Malformed provider responses mid-batch
- Clock-skew assumptions

### Findings

1. **Double dispatch race prevented by SQL guard** — The INSERT at
   `app/outreach.py:2126-2130` uses `INSERT ... WHERE NOT EXISTS (SELECT 1 FROM send_queue
   sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain'))` combined
   with a second `AND NOT EXISTS` check against `send_attempts`. Under concurrent execution
   (ThreadPoolExecutor max_workers=5), the SQL guard prevents duplicate inserts for the same
   `logical_id`. The `logical_id` column in `send_queue` is the dedup key — without it,
   concurrent workers could race past a application-level existence check.

2. **Cancelled send resurrection — DB-permissible, harness-dependent** — An UPDATE from
   `status='cancelled'` back to `pending` is technically allowed by the raw SQL (no CHECK
   constraint blocks the transition). However, the harness should treat cancelled as final.
   The `send_attempts` table (with `outcome='accepted'` and `finished_at IS NULL` guard) is
   the intended policy firewall. If `send_attempts` is absent or unguarded, a cancelled send
   could resurrect — this is a harness policy gap, not a DB bug.

3. **Frequency guard distributes sends across hours** — The frequency guard query at
   `app/outreach.py:879-888` groups pending sends by `substr(scheduled_at,12,2)` (hour of
   day). Empirical testing shows sends are reasonably distributed across hours; the guard
   prevents clustering all sends in a single hour. The guard's resolution is hourly — if
   clock skew exceeds one hour between workers, sends could appear in different hourly buckets
   and the guard's intent (even distribution) is weakened. Clocks should be NTP-synchronized.

4. **Workspace queue starvation — send_queue has no workspace_id column** — The `send_queue`
   table lacks a `workspace_id` column. Fair scheduling isolation must therefore rely on other
   boundaries: `dot_number` prefixes, `campaign_id` in `send_queue` or `outreach_leads`, or
   external client/workspace identifiers. Without workspace scoping in the queue schema, a
   malicious or misconfigured workspace A could theoretically flood the shared queue and starve
   workspace B's sends. This is a architectural gap — adding `workspace_id` to `send_queue` would
   enable proper per-workspace fair scheduling.

5. **Malformed provider response mid-batch — input validation is the first line of defense** —
   The `bulk_status` endpoint at `app/outreach.py:952-979` validates `dot_numbers` (1-500) and
   `status` against a fixed allowlist before any DB operations. Invalid payloads receive
   `HTTPException(400)` before touching the database. The key defense-in-depth principle: if the
   provider returns malformed data, the harness's input validation layer catches it before state
   corruption can occur. Secondary defenses (DB constraints, `send_attempts` guard) add further
   resilience but are secondary to input validation.

6. **Clock-skew assumptions — guard operates at hourly resolution** — The frequency guard
   groups pending sends by hour of `scheduled_at` (`substr(scheduled_at,12,2)`). As long as
   node clocks are synchronized within the same hour (NTP recommended), the guard functions
   correctly. Cross-hour skew causes sends to appear in different hourly buckets, potentially
   allowing some hours to exceed the intended load while others are underutilized. The harness
   assumes `now_iso()` timestamps are consistent across workers; this is a deployment-time
   requirement, not a code bug.

### Missing defect classes (harness does NOT flag, but are risks)

The harness has the following gaps — these defect classes pass the harness but should be
considered risks for production readiness:

- **No workspace_id in send_queue** — (see Finding #4) Without per-workspace queue columns,
  there is no mechanism to enforce per-workspace quotas or fair scheduling. Two workspaces
  sharing the same `send_queue` table have no built-in isolation.

- **No send_attempts table guarantee** — The resurrection guard references `send_attempts`,
  but the table may not exist in all schema versions. If it's missing, the cancelled→pending
  transition is unguarded.

- **No dead-letter queue for failed sends** — Malformed provider responses or transient errors
  that exceed retry limits are not routed to a dead-letter queue; they remain in `send_queue`
  with `status='error'`, potentially blocking re-queuing of other sends sharing the same
  `dot_number` or `template_id`.

- **No schema version tracking** — There is no `__schema_version__` or similar mechanism to
  detect when the `send_queue` schema has drifted from the harness's expectations, making
  it harder to reason about which guards apply.

### Acceptance criteria (verify-only)

- 6 adversarial tests in `tests/test_n3_queue.py` verify the state machine behaviors
  listed above (all pass).
- Synthetic fixtures only — no production data or real sends used.
- No fixes should be applied to the harness — this is a verify-only lane. Report findings
  and stop.
- Findings file `docs/coordination/findings/n3-queue-OC-14.md` documents all findings above.