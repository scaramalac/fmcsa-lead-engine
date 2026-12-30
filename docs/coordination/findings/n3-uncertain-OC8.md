# n3-03 Uncertain-Send Quarantine Probe (OC-8)

- Lane: `docs/coordination/lanes/n3-03.md` (`origin/master`)
- Base: `413ececb29bd963fab906671ba342c33e7a6b2be`
- Branch: `oc/n3-uncertain` (worktree `C:/agent-work/n3-03`)
- Mode: verify-only, no fixes, synthetic fixtures only (no production data touched).
- Tests: `tests/test_n3_uncertain.py` (7 passed)

## What transitions a send into `uncertain`

Evidence (code): `app/ses.py`.

1. **Worker crash / lease expiry with unfinished attempt** (`recover_orphaned_processing`, ~`ses.py:3523-3575`): rows in `send_queue.status='processing'` older than 30-min lease are inspected. If a `send_attempts` row exists with `finished_at IS NULL` (attempt ledger opened but not closed), queue row becomes `uncertain` with `[uncertain: worker died mid-handoff ...]` and an `outreach_events` row (`event_type='uncertain_handoff'`) is written. If no unfinished attempt exists, row is requeued to `pending` (safe pre-handoff interruption).
2. **Pre-handoff duplicate/evidence guard** (`process_send_queue`, ~`ses.py:4923-4990`): if `submission_already_evidenced(queue_id)` is true (accepted or unfinished attempt exists) before handoff, row is set `uncertain` with `[uncertain_handoff] prior submission evidence exists...` and event logged. Same for logical-identity evidence (`~4960-4968`) and atomic `DuplicateSubmissionRefused` (`~4982-4990`).
3. **Post-handoff / acceptance-persistence ambiguity** (`~5070-5156`): on send exception, code classifies error. `HandoffCompletedError` (provider accepted but local persistence failed) or `uncertain_handoff`-classified transport errors (timeout/timed out/connection reset/broken pipe/EOF/incomplete) or other evidence (`_post_handoff` or other attempt evidence or uncertain text) => queue row quarantined as `uncertain` with `[uncertain_handoff]...`, event logged, never retried. "Proven-safe" failures (no evidence, not uncertain class) close attempt as `pre_submission_error` and follow normal retry rules.
4. **Error classification** (`classify_send_error`, ~`ses.py:4069-4105`): timeout/reset/broken-pipe/EOF/incomplete => `('uncertain_handoff', False, 0)` (not retryable). 421/450/452 are classified as `provider_throttle` (retryable, 60m) by THROTTLE_ERROR_RE before temp bucket; connection refused/unreachable/DNS/temporary => `temporary` retryable.

## Evidence preserved

- `send_queue`: status `uncertain`, error prefixed `[uncertain_handoff]` / `[uncertain:...]` with reason; attempts/scheduled/ids preserved.
- `send_attempts`: durable attempt row opened before provider handoff (`correlation_id`, started_at, queue_id/logical_id/sender). Unfinished attempt (`finished_at IS NULL`, outcome empty) is the key crash-mid-handoff evidence; accepted attempts keep `provider_message_id`/outcome.
- `outreach_events`: `uncertain_handoff` event with notes.
- Logical identity (`logical_id`) links queue/attempt/sent evidence for dedupe/reconciliation.

## Operator action / resolution

- `GET /api/reconciliation` (`app/ses.py:6856-6865` -> `app/reconcile.reconcile_window`) is read-only evidence over a window. It reports `uncertain_handoff_unresolved` (uncertain queue rows) and `acceptance_without_sent_record` (accepted attempt exists, no matching `sent_messages` row), plus duplicates/mismatches. `note`: "read-only evidence - no automatic historical replay; corrections require operator review".
- Proposed corrections are advisory only (e.g. insert missing `sent_messages` row from attempt evidence - operator review required). No automatic mutation/replay.
- There is no code path found that auto-clears `uncertain` to sent/retry; resolution is operator-driven via reconciliation evidence.

## Double-send on recovery (exactly-once analysis)

- **Blocked by evidence checks before handoff:** `submission_already_evidenced` returns true if any accepted OR unfinished attempt exists for queue_id; caller quarantines as uncertain. Logical-identity evidence check also quarantines. `DuplicateSubmissionRefused` becomes uncertain.
- **Blocked by enqueue guards:** enqueue SQL requires `NOT EXISTS` pending/processing/uncertain queue row for same `logical_id` AND `NOT EXISTS` accepted-or-unfinished attempt for same `logical_id` (`ses.py:1765-1772`, `5498-5506`, `5676-5683`). Test confirms uncertain queue row blocks re-enqueue; unfinished attempt blocks re-enqueue even without queue row.
- **Crash mid-handoff:** unfinished attempt causes recovery to quarantine (not requeue). Re-enqueue also blocked by unfinished-attempt guard. This prevents double-send when provider may have accepted.
- **Risk boundary:** if provider accepted but no attempt evidence was durably recorded at all (should be rare given attempt opened before handoff), system cannot prove it; code is designed to persist attempt before handoff and classify timeout/reset as uncertain. Provider-confirmed-but-unrecorded-local is detectable by reconciliation when accepted attempt exists but `sent_messages` row missing.

## App restart mid-send

- Attempt row is created/persisted before network handoff (code comments around `~4938-4942`, `~3705-3735`). If process dies after attempt open but before outcome/close: lease expiry marks uncertain (not pending) because unfinished attempt exists.
- If dies before attempt opened / no unfinished attempt: recovery requeues to pending (safe).
- `HandoffCompletedError` path (provider accepted, local persistence failed) quarantines uncertain rather than retrying.

## Reconciliation: provider-confirmed-but-unrecorded

- `reconcile_window` surfaces accepted attempts lacking matching `sent_messages` as `acceptance_without_sent_record` with advisory correction "insert the missing sent_messages row from attempt evidence - operator review required, never automatic". It also surfaces `uncertain_handoff_unresolved`.
- This covers the "provider confirmed but not recorded" class when acceptance evidence exists in attempt ledger.

## Production "6 uncertain sends" assessment (logic-based, no prod data)

- The mechanism is intentionally conservative: any ambiguous post-handoff/timeout/crash-mid-handoff becomes uncertain to prevent duplicates. Therefore uncertain rows can be normal outcomes of transport ambiguity or worker interruption, not only bugs.
- Systematic-issue indicators would be: many uncertains clustering in time, same error class (e.g. repeated timeout/reset), missing sent_messages for accepted attempts, or unfinished attempts from repeated crashes. Normal-operation indicators would be isolated timeout/reset/worker-restart events with matching evidence and no duplicate accepted sends.
- Without production rows/logs (not accessed), cannot label the 6 as systematic vs normal; reconciliation endpoint (`/api/reconciliation`) is the correct read-only operator surface to classify them using evidence (uncertain_handoff_unresolved + acceptance_without_sent_record + duplicates).

## Validation

- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n3_uncertain.py --no-header -p no:warnings` -> `7 passed`.

## Status

Verify-only lane complete; no product code fixed. No PR created.
