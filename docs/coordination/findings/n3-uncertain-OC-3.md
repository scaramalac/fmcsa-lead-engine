# n3-03 Uncertain-Send Quarantine Probe (OC-3)

- Lane card: `docs/coordination/lanes/n3-03.md` (`origin/master`)
- Branch: `oc/n3-uncertain` @ `413ececb29bd963fab906671ba342c33e7a6b2be`
- Scope: verify-only, no fix, no PR. Synthetic fixtures only (no production data).
- Tests: `tests/test_n3_uncertain.py`

## What transitions a send into `uncertain`

Code paths (`app/ses.py`):

1. **Worker died mid-handoff / orphan recovery** (`recover_orphaned_processing`, ~L3536-L3563): a `send_queue` row stuck in `processing` past 30-min lease is quarantined as `uncertain` when it has an unfinished `send_attempts` row (`finished_at IS NULL`). Error appended: `[uncertain: worker died mid-handoff — quarantined for reconciliation]`; outreach_event `uncertain_handoff` recorded. If there is NO unfinished attempt, it is requeued to `pending` instead (safe — no handoff evidence).

2. **Pre-handoff duplicate evidence guard** (worker, ~L4923-L4937): if `submission_already_evidenced(queue_id)` is true (any attempt with `outcome='accepted' OR finished_at IS NULL`), row is set `uncertain` with `[uncertain_handoff] prior submission evidence exists...`, event `uncertain_handoff` logged, no handoff.

3. **Logical-identity evidence guard** (worker, ~L4954-L4968): if an accepted-or-open attempt exists for the same `logical_id`, row set `uncertain` (`logical-identity evidence — handoff refused`).

4. **Atomic identity refusal** (`DuplicateSubmissionRefused` from `execute_authorized_submission`, ~L4982-L4990): row set `uncertain` (`atomic identity refusal`).

5. **Provider accepted but local persistence incomplete** (`HandoffCompletedError`, worker catch ~L5108-L5123): acceptance evidence exists (`_post_handoff` or other evidence / uncertain-text classification) -> row set `uncertain` with `[uncertain_handoff] acceptance evidence exists but local persistence incomplete...`, event logged; **never retried**. The open attempt is left open as durable evidence.

6. **Uncertain-handoff error class (timeout/reset after possible provider acceptance)** (~L5143-L5158): `classify_send_error` returns `uncertain_handoff` (`_is_timeoutish` / connection-reset cases, ~L3905-L3915) -> row quarantined as `uncertain` with `[uncertain_handoff] ...`, event logged, `continue` (no retry).

Also `execute_authorized_submission()` (~L3865-L3933): opens attempt row before network call (BEGIN IMMEDIATE reservation); on provider acceptance but acceptance-persist failure retries commit 4x then raises `HandoffCompletedError` (so caller quarantines). On network exception it re-raises; caller classifies. Logical-id atomic arbiter: unique partial index `send_attempts_one_open_per_logical ON send_attempts(logical_id) WHERE logical_id != '' AND outcome IS NULL` (~L3642-L3660) makes concurrent duplicate open attempts impossible (IntegrityError -> `DuplicateSubmissionRefused`).

## Evidence preserved

- `send_attempts` row: opened before network handoff (`started_at`, `correlation_id`, `logical_id`, `sender_account_id`, queue/recipient). On uncertain paths the current attempt is intentionally left unfinished/open (`finished_at IS NULL`, `outcome` undecided/empty) as durable evidence (worker excludes current open attempt only when deciding "other" evidence, but keeps it open for uncertain classification; orphan recovery keys on unfinished attempt).
- `send_queue`: status `uncertain`, `error` contains `[uncertain_handoff]` / quarantine reason, `updated_at` set.
- `outreach_events`: `event_type='uncertain_handoff'` with notes (mid-handoff death / duplicate refusal / acceptance-evidence-incomplete / timeout-reset-possible-acceptance).
- Logical identity (`logical_id` on queue/attempt) ties dedupe/quarantine to the intended message step, not row id.

## Exactly-once / double-send on recovery

- **Orphan recovery**: unfinished attempt => quarantined `uncertain` (not requeued). No automatic resend. Requeued only when there is no unfinished attempt.
- **`submission_already_evidenced()`** (~used before handoff): returns true when any attempt for queue row has `outcome='accepted' OR finished_at IS NULL` => worker marks uncertain/refuses handoff.
- **Logical-id guard**: pre-handoff SELECT for same `logical_id` accepted-or-open => uncertain; plus DB unique partial index on open logical_id prevents concurrent second open attempt.
- **Enqueue/claim guards**: cyber2027/outreach enqueue paths exclude statuses including `uncertain`/`sent`/`pending`/`processing` when checking existing logical_id, preventing duplicate queueing.
- Net: an uncertain send is **not auto-double-sent** by recovery/worker. Recovery quarantines; re-submission is blocked by attempt evidence + logical-id evidence/index. A true second provider handoff would require manual/operator action that clears/reconciles evidence (no such auto path observed).

## App restart mid-send

- If restart happens after attempt row inserted but before provider outcome/close is durably resolved: attempt remains unfinished (`finished_at NULL`). On next orphan recovery pass (>30 min stale `processing`), row becomes `uncertain` with uncertain_handoff event; attempt preserved. This is the "crashed mid-handoff — outcome uncertain" case.
- If restart happens before attempt evidence was created / no unfinished attempt: orphan recovery requeues to `pending` (safe retry).

## Reconciliation

`app/reconcile.py` `reconcile_window()` (read-only):
- Reports `uncertain_handoff_unresolved` for each `send_queue` row with `status='uncertain'` (evidence includes queue id/recipient/error; proposed correction: "check provider events for the recipient+time; if acceptance confirmed, record it and advance the lead; otherwise safe to requeue manually").
- Reports `attempt_never_closed` for `send_attempts` with `finished_at IS NULL`.
- Reports duplicate submissions / logical identity duplicates / accepted-vs-no-sent_message gaps etc.
- Explicitly read-only (`note`: no auto-replay). It surfaces evidence; it does not resolve.

`workspace_api` exposes uncertain rows for operator visibility (`status='uncertain'` query).

## Provider-confirmed-but-unrecorded sends

Handled as uncertain quarantine (not blind retry): `HandoffCompletedError` / acceptance-evidence paths mark `uncertain` and keep/record evidence; reconciliation instructs operator to confirm provider acceptance then record/advance, else manual requeue. This avoids double-send but requires operator reconciliation. There is no automatic provider-event matching/replay in this code path (reconcile is reporting-only).

## Assessment of "6 production uncertain sends"

Cannot inspect production data (and must not). From code/read-only logic: `uncertain` is a safety-quarantine state for ambiguous handoffs (timeout/reset after possible acceptance, crash mid-handoff with unfinished attempt, acceptance persisted at provider but local persistence incomplete, duplicate-evidence/identity refusal). It is **not normal steady-state success traffic**; each represents an ambiguous or evidence-conflicting case that must not be auto-retried. A small count (6) is consistent with occasional timeout/crash/persistence-race edge cases rather than a mass retry loop, but confirming "systematic vs isolated" requires operator review of the 6 rows' timestamps/errors/provider-event correlation via the reconciliation report. The mechanism is fail-closed by design.

## Tests run

`AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n3_uncertain.py --no-header -p no:warnings`
=> `6 passed in 5.45s`

Covers (synthetic): orphan recovery quarantines unfinished-attempt row as uncertain + preserves open attempt + records event; orphan recovery requeues when no unfinished attempt; `submission_already_evidenced` blocks on open/accepted attempt but not pre-submission-error; logical-identity accepted evidence blocks reuse; reconciliation window surfaces `uncertain_handoff_unresolved` and `attempt_never_closed`.
