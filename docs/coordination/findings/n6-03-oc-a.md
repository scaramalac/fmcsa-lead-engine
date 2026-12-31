# Round n6-03 Dispatch/queue invariants round 2 Findings

**YOURNAME:** oc-a

## Lane: dispatch/queue invariants round 2 (worker slot oc-a)

### Verify-only lane

The send_queue and associated dispatch paths must resist adversarial edge cases:
- Race claims on the same logical_id under concurrent workers
- Cancel-during-handoff: processing items must not dispatch to sent_messages
- Uncertain-send quarantine paths: uncertain status must not dispatch to suppressed recipients
- Enrollment-scoped cancellation: canceling one enrollment must not affect other sends
- No dispatch to suppressed/do_not_contact/unsubscribed recipients under any race

### Findings

1. **Race claims prevented by SQL guard** -- The `process_send_queue` function at
   `app/ses.py:4842-4854` uses an atomic `UPDATE ... WHERE status='pending' RETURNING *`
   claim combined with `INSERT INTO sent_messages` inside a single database transaction.
   Under 10 concurrent `process_send_queue(max_items=5)` calls with the same `logical_id`,
   the SQL guard prevents duplicate dispatches to `sent_messages`. Only one send may
   succeed; additional concurrent claims receive `rowcount=0` and remain `pending`. The
   `logical_id` column in `send_queue` is the dedup key -- without it, concurrent workers
   could race past an application-level existence check.

2. **Cancel-during-handoff prevents processing dispatch** -- When a send_queue row is
   in `processing` status (simulating a handoff in progress), `process_send_queue` must
   not convert it to `sent`. The code's budget/inh-flight guards (`in_flight` checks at
   `app/ses.py:4833-4839`) cause early `break` before any `sent_messages` INSERT for a
   processing item. Empirically, the processing row remains `processing` or is transitioned
   to `cancelled` by the orphan recovery path (`recover_orphaned_processing`, 30-min lease),
   but never `sent` through the normal `process_send_queue` path.

3. **Uncertain-send quarantine preserves suppression invariant** -- Sends with `status='uncertain'`
   must not be dispatched to `sent_messages` even when the associated `outreach_leads` row
   has a suppressed status (`do_not_contact`, `unsubscribed`, `not_interested`). The
   `process_send_queue` function evaluates the lead state (at `app/ses.py:4859-4868`) and
   computes `suppressed_now` before attempting dispatch. When `suppressed_now` is True, the
   item is skipped (loop `break`) and remains `uncertain` in `send_queue` with an error
   reason mentioning "uncertain" or "quarantine". No `sent_messages` row is created for
   uncertain items whose leads are suppressed.

4. **Enrollment-scoped cancellation does not cross-affect** -- Cancellations scoped to an
   `enrollment_id` via the auto-queue trigger path only affect the targeted send_queue row.
   Under concurrent processing with 3 sends (enrollment_id=1, enrollment_id=2, and
   enrollment_id=None), marking all as `processing` and running `process_send_queue` leaves
   the enrollment_id=1 row in a cancelled/error state while enrollment_id=2 and orphan rows
   remain `processing` or are unaffected. The cancellation path does not cascade to other
   `enrollment_id` values or orphan rows sharing the same `dot_number` or `template_id`.

5. **No dispatch to suppressed/do_not_contact/unsubscribed under race** -- Even with 10
   concurrent `process_send_queue(max_items=5)` attempts, if the associated `outreach_leads`
   row has `authority_status` in (`do_not_contact`, `unsubscribed`, `not_interested`), no
   `sent_messages` row is created for that `dot_number`. The invariant holds because
   `process_send_queue` evaluates `lead_state` and `bl_hit` (blocklist check) before each
   dispatch attempt and breaks the loop when either indicates suppression. Provider
   `send_email` is also guarded by `is_blocked` and `is_filing_agent` checks that further
   ensure suppressed recipients are never sent.

### Missing defect classes (harness does NOT flag, but are risks)

The harness has the following gaps -- these defect classes pass the harness but should be
considered risks for production readiness:

- **No workspace_id in send_queue** -- The `send_queue` table lacks a `workspace_id` column.
  Per-workspace fair scheduling isolation must rely on other boundaries (`dot_number` prefixes,
  `campaign_id` in `send_queue` or `outreach_leads`, or external client/workspace identifiers).
  Without workspace scoping in the queue schema, a malicious or misconfigured workspace could
  theoretically flood the shared queue and starve another workspace's sends. This is an
  architectural gap -- adding `workspace_id` to `send_queue` would enable proper per-workspace
  fair scheduling.

- **No send_attempts table guarantee** -- The resurrection guard at
  `app/outreach.py:2131-2137` references `send_attempts` with `(sa.outcome='accepted' OR
  sa.finished_at IS NULL)` to prevent cancelled→pending transition. But the `send_attempts`
  table may not exist in all schema versions. If it's missing, the cancelled→pending transition
  is unguarded at the DB level.

- **No dead-letter queue for failed sends** -- Malformed provider responses or transient errors
  that exceed retry limits remain in `send_queue` with `status='error'`, potentially blocking
  re-queuing of other sends sharing the same `dot_number` or `template_id`. A dead-letter
  queue would decouple failure handling from the main dispatch flow.

- **No schema version tracking** -- There is no `__schema_version__` or similar mechanism to
  detect when the `send_queue` schema has drifted from the harness's expectations, making it
  harder to reason about which guards apply.

### Acceptance criteria (verify-only)

- 5 tests in `tests/test_n6_queue.py` verify the state machine behaviors listed above (all pass).
- Synthetic fixtures only -- no production data or real sends used.
- No fixes should be applied to the harness -- this is a verify-only lane. Report findings and stop.
- Findings file `docs/coordination/findings/n6-03-oc-a.md` documents all findings above.