# n5-05 Unsubscribe/Compliance Round-2 Probe (OC-16 / oc-c)

## Scope
- Lane: `docs/coordination/lanes/n5-05-unsub2-oc-c.md`
- Base: `2f728f4` (master HEAD at fetch)
- Branch: `oc/n5-05-unsub2-oc-16`
- Files changed (lane only): `tests/test_n5_unsub.py`, `docs/coordination/findings/n5-05-oc-c.md`
- No app code fixes.

## Validation
```text
$ AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n5_unsub.py --no-header -p no:warnings
......xx                                                                 [100%]
6 passed, 2 xfailed in 6.87s
```

## Findings

### 1) CONFIRMED: Positive manual reply classification reactivates an unsubscribed/suppressed lead
- Evidence: `test_positive_reply_after_unsubscribe_must_not_reactivate_suppressed_lead` (strict xfail).
- Repro: unsubscribe a valid token (suppression + permission withdrawal recorded) then classify a reply from same DOT/sender as `positive` via `/api/ses/replies/classify`.
- Observed: lead becomes `status='positive'`, gets enrolled/scheduled (`sequence_id`/`next_follow_up` set) despite existing blocklist suppression and withdrawn permission.
- Risk: compliance violation (contacting opted-out recipient), cross-state inconsistency (suppression says no, lead state says positive/enrolled). `dispatch_decision`/`recipient_is_suppressed` still block actual send in some paths, but state is wrong and dangerous.

### 2) CONFIRMED: `enroll_in_sequence()` does not refuse suppressed/withdrawn recipients
- Evidence: `test_enroll_in_sequence_must_not_enroll_suppressed_recipient` (strict xfail).
- Repro: mark lead do_not_contact + blocklist email, call `enroll_in_sequence(...)`.
- Observed: lead is moved to follow-up and scheduled (`sequence_id` set, `next_follow_up` set).
- Risk: re-enrollment attempts against suppressed leads create dirty state; future code paths that trust lead status/schedule can mis-handle.

### 3) OK: RFC 8058 one-click POST suppresses and blocks future sends
- `List-Unsubscribe=One-Click` POST records `unsubscribe_events.kind='mailbox_provider'`, inserts email blocklist row, withdraws permission, cancels pending queue rows.
- `is_blocked`, `recipient_is_suppressed`, `recipient_eligible`, and `dispatch_decision(campaign_id=None)` all deny after unsub.

### 4) OK: GET is non-mutating; POST is mutation path
- Valid-token GET renders confirmation and records visit only; no blocklist/queue mutation.

### 5) OK: Forged/unknown tokens do not mutate suppression state
- Random/nearby/empty tokens return invalid/404 path with no blocklist or unsubscribe_events changes.

### 6) OK: Replay is idempotent
- Repeated RFC8058 POSTs produce one blocklist row and one unsubscribe_event (UNIQUE sent_message_id) and keep queue cancelled.

### 7) OK: Cross-tenant token scope / global suppression behavior
- Token for tenant A suppresses only A's recipient email globally; different recipient B unaffected.
- Pending rows for same suppressed email in another campaign/workspace are cancelled by unsubscribe.

### 8) NOTE: Global blocklist vs workspace precedence (observed)
- For unknown/missing campaign linkage (`campaign_id` not linked), `dispatch_decision` fails closed as `workspace_unknown` before recipient suppression rule is reported. With `campaign_id=None` (legacy/global context) it reports `recipient_suppressed`.
- Suppression/blocklist is still global (`is_blocked`/`recipient_is_suppressed` true regardless of workspace).

## Not fixed
- No app code changes; only strict tests + findings.
