# n3-02 Unsubscribe Mechanism End-to-End Verification (OC-2)

**Scope:** `oc/n3-unsub` @ `413ecec`. Traced unsubscribe URL rendering, endpoint behavior (valid/forged/replay/"expired"), RFC8058 one-click, suppression propagation, in-flight queued send behavior, and cross-workspace effect. Verify-only; no fixes.

## Tests
`tests/test_n3_unsub.py` — 17 passed (synthetic).

## End-to-end trace (code)

- **URL build:** `unsubscribe_url()` -> `{base}/api/unsub/{token}` (`app/ses.py:1992-1994`).
- **Rendering:** `apply_compliance_footer()` replaces `{{unsubscribe_url}}` or appends `Unsubscribe: <url>` (`506-523`). `send_email()` also rewrites HTML to linked "Unsubscribe" and strips raw URL line (`1041-1064`), and sets `List-Unsubscribe` / `List-Unsubscribe-Post: List-Unsubscribe=One-Click` when URL present (`1075-1078`).
- **Queue send path:** worker builds token + `unsub_url` (`4884`) and replaces `{{unsubscribe_url}}` (`4895-4896`), then applies compliance footer (`4998`) and passes `unsub_url` to `send_email()` (`5038-5041`).
- **Suppression check point:** `dispatch_decision()` calls `is_blocked()` (`4231-4238`) before handoff; worker also checks `is_blocked()` at send-time (`4742+` path) and enforces `recipient_is_suppressed()` inside `send_email()` unless `enforce_suppression=False` (`993-1005`).
- **Unsubscribe handler:** GET `/api/unsub/{token}` (`8163-8185`) records visit only (`record_unsub_link_visit`) and renders confirm page; no mutation. POST (`8198-8214`) determines kind (`mailbox_provider` when One-Click) and calls `perform_unsubscribe()`.
- **Mutation:** `perform_unsubscribe()` / `_perform_unsubscribe_once()` (`7995-8071`) resolves sent_message by token, records idempotent `unsubscribe_events` row (unique by sent_message_id), calls `suppress_email()` (adds blocklist row, marks matching outreach leads do_not_contact), `permission_withdraw()`, cancels pending send_queue rows for recipient (`UPDATE ... status='cancelled' WHERE ... status='pending'`), records event, commits.

## Findings

### F1 — Unrendered `{{unsubscribe_url}}` can ship when base URL missing (High, CAN-SPAM risk)
- **Repro:** template contains `{{unsubscribe_url}}`; `apply_compliance_footer()` called with empty `unsubscribe_url` leaves placeholder; `message_preflight()` excludes `{{unsubscribe_url}}` from unexpanded-placeholder block and sees "unsub" text, so it does NOT block.
- **Evidence:** `test_unrendered_placeholder_when_unsub_url_empty_is_not_blocked_by_preflight` (placeholder remains; no block).
- **Impact:** broken/missing opt-out mechanism in rendered message while passing preflight; compliance violation.
- **Fix:** treat `{{unsubscribe_url}}` as unexpanded when no URL; or block when unsub URL missing/placeholder unresolved.

### F2 — Unsubscribe cancels only `pending` queue rows; `processing` in-flight rows remain (Medium)
- **Repro:** unsubscribe POST with existing `processing` queue row leaves it `processing`.
- **Evidence:** `test_unsub_post_valid_token_suppresses_and_cancels_pending`, `test_inflight_processing_row_not_cancelled_but_suppression_checks_exist`.
- **Mitigation present:** `is_blocked()` becomes true (blocklist) and `dispatch_decision`/`send_email` suppression checks would block new handoffs; but a row already past suppression checks and in provider-handoff window is not explicitly cancelled by status transition.
- **Fix:** cancel pending+processing where safe, or ensure worker rechecks suppression immediately before provider call and refuses processing rows for suppressed recipients.

### F3 — No unsubscribe token expiry (Low/Medium)
- **Repro:** token from a 2000-01-01 sent_messages row is accepted and suppresses recipient.
- **Evidence:** `test_unsub_no_token_expiry`.
- **Impact:** indefinite validity increases replay surface if links leak; may be acceptable for compliance but should be explicit.
- **Fix:** document as intended or enforce long-but-finite expiry with compliant fallback.

### F4 — Cross-workspace unsubscribe is global (by design?) (Policy/Medium)
- **Repro:** unsubscribe token for workspace-A-originated message suppresses same recipient's leads/queue globally (other DOT/workspace rows).
- **Evidence:** `test_cross_workspace_unsubscribe_is_global` shows blocklist row created, other lead set `do_not_contact`, other pending queue cancelled.
- **Impact:** prevents cross-workspace leakage/spam to same recipient (safer for CAN-SPAM) but may conflict with workspace isolation/product expectations.
- **Fix:** confirm product policy; if workspace-scoped required, scope blocklist/suppression keys by workspace.

## Passed / confirmed

- Valid GET renders confirm and records `unsub_link_visit`; GET does not mutate suppression (`test_unsub_get_valid_token_renders_confirm_and_records_visit`).
- Forged/invalid token GET/POST does not mutate (`test_unsub_get_invalid_token_no_mutation`, `test_unsub_post_forged_token_no_mutation`).
- Valid POST suppresses recipient, adds blocklist, cancels pending queue (`test_unsub_post_valid_token_suppresses_and_cancels_pending`).
- Replay/idempotent: second POST does not duplicate blocklist or unsubscribe_events (`test_unsub_post_replay_idempotent`).
- RFC8058 One-Click POST records `mailbox_provider` kind (`test_rfc8058_one_click_post_records_mailbox_provider_kind`).
- List-Unsubscribe + One-Click headers set in `send_email()` when URL present (source assertion).
- After unsubscribe, `dispatch_decision` denies and `is_blocked` true (`test_suppression_blocks_dispatch_decision_after_unsub`, `test_is_blocked_true_after_unsub`).

## Validation
`AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n3_unsub.py --no-header -p no:warnings` => 17 passed.
