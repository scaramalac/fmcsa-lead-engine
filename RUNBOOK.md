# FMCSA Lead Engine — Operator Runbook (release-verification)

Operating procedures required by the release-verification spec. Every procedure is written
against the unified dispatch gate and the durable attempt ledger; nothing here requires
touching production data manually.

## 1. Global pause (emergency stop)

**What it does:** blocks ALL outbound email — first touches and follow-ups — at the single
unified dispatch gate. Queue rows are *deferred, not deleted*: nothing is lost, everything
resumes where it left off.

- **Engage:** Settings → "Paused" switch on, save. Takes effect within one worker cycle (~minutes).
- **Disengage:** switch off, save. Deferred rows become due again automatically.
- **Verify:** Analytics → sending flat at zero; no rows change status to cancelled.
- **Proof:** `tests/test_review.py` cases 1–4 (manual and worker paths both blocked).

## 2. Intake-only pause (per authority status)

**What it does:** stops NEW enrollment for that status. Running sequences finish untouched —
the Dec 22 operating decision, locked by `tests/test_authority_control.py`.

- **Engage/disengage:** Settings → authority control center checkboxes → save.
- **Never do:** manually flip status-hold settings in the database — use the UI so the
  change is auditable.

## 3. Authority selection & allocation

- Targeting matrix shows per-status: untouched inventory, days-remaining, enrolled pipeline,
  conversion evidence, restriction source.
- Shares (`aq_share_*`) are allocation *requests*; effective shares normalize across enabled
  statuses. Preview consequences with the what-if simulator before saving — the simulator is
  the same planner object as production enrollment, so numbers are exact, not approximate.
- Redistributed/unspent budget is always visible in the simulator footer.

## 4. Holds

- **First-touch hold** (`hold_first_touches`): blocks new outreach only; follow-ups continue.
- **Follow-up hold** (`hold_followups`): blocks sequence continuation; first touches continue.
- **Reputation holds** (`status_hold_*`): set automatically by the bounce/complaint monitor.
  *Only the operator clears them* — automation never restarts itself. Clear on the dashboard
  after reviewing the cause.
- All holds are defer-not-cancel: when cleared, work resumes intact.
- **Proof:** `tests/test_operator_controls.py` — 4 behavioral tests.

## 5. Enrollment retries

- A failed enrollment run does NOT consume the day (`auto_queue_last_date` only written on
  success; spec case 20). The next worker cycle retries automatically.
- A registry-read failure raises — it can never silently produce NO_ELIGIBLE (planner probe).
- Invalid-sequence leads emit a reviewable `campaign_sequence_invalid` event and are skipped,
  never poison the queue.

## 6. Uncertain sends (never auto-replay)

**Definition:** the provider handoff timed out or broke mid-flight; acceptance is unknown.
Replaying automatically could duplicate a delivered email.

- Surfaced in: `/api/reconciliation` (kind `uncertain_handoff_unresolved`), and queue status
  `uncertain` with `[uncertain_handoff]` error prefix.
- **Operator procedure:** for each item, check the provider console (SES/sender account) for
  the correlation ID or recipient+time. If the message was accepted, mark the queue row
  `sent` and record the provider message id in `sent_messages`. If it provably was not
  accepted, reset the row to `pending`. **There is deliberately no "retry all" button.**
- **Proof:** `tests/test_review.py` case 12 + `test_chaos.py` uncertain quarantine.

## 7. Historical reconciliation

- `/api/reconciliation` — read-only exception detection over a selectable window:
  acceptance-without-record, sent-without-provider-id, duplicate submissions, unresolved
  uncertain items, never-closed attempts, positive-replies-not-in-pipeline.
- Every exception carries: kind, source, expected, observed, evidence, age, **proposed
  correction**. Corrections are always operator-applied; the engine never rewrites history.
- **Invariant tested:** reconciliation runs cannot mutate any table
  (`test_reconciliation.py::test_read_only_invariant`).

## 8. Migrations & rollback

- Migrations are additive-only (CREATE IF NOT EXISTS / ALTER ADD COLUMN). Verified:
  repeated application is idempotent, opt-outs and operator holds survive upgrade AND
  rollback (`tests/test_migration_evidence.py`).
- A code rollback never requires a schema rollback: new tables are inert to old code.
- Before any production deploy: snapshot the SQLite file (document backup), apply, verify
  `/api/ops` health. Rollback = redeploy previous SHA + restore snapshot if truly needed
  (additive schema makes data restore almost never necessary).

## 9. What to check daily

1. Ops banner — worker heartbeat fresh, no critical alerts.
2. Reconciliation endpoint — zero exceptions is the steady-state goal.
3. Authority matrix — inventory horizons (any status < 30d left).
4. Positive replies inbox — speed-to-lead.

## Permission import operations

- **Import validation rejects**: missing contact/source/proof_ref/effective_ts, invalid addresses,
  non-affirmative status edits. Import can never bulk-edit statuses — it only records affirmative.
- **Withdrawal precedence**: a withdrawn contact blocks at import with
  `WITHDRAWN-requires-manual-review`. To restore after genuine re-consent, update the ledger row
  manually with the new proof — never through the bulk path.
- **Audit trail**: `outreach_events` `permission_imported` rows carry batch id, operator, source,
  proof reference per insert. Query: `SELECT * FROM outreach_events WHERE event_type='permission_imported'`.
