# Webhook/SQS Payload Security Probe — Round n6-09 (worker oc-a)

**Base:** current master HEAD  
**Branch:** oc/n6-09-webhook-oc-a  

## Probes executed

All synthetic-fixtures-only tests exercise the real `/api/ses/events` endpoint end-to-end via the FastAPI test client. Each test sends a crafted SES webhook payload and verifies the system does not crash or corrupt suppression state.

### 1. Forged payloads
- `test_forged_payload_missing_type_rejected_honestly` — payload without `Type` field rejected gracefully (no 500).
- `test_forged_payload_wrong_event_type_handled` — unrecognized `notificationType` processed with defaults, no crash.

### 2. Missing fields
- `test_missing_bounce_bounced_recipients_handled` — Bounce without `bouncedRecipients` yields empty recipients list, no crash.
- `test_missing_complaint_recipients_handled` — Complaint without `complainedRecipients` yields empty list, no crash.

### 3. Type confusion
- `test_type_confusion_bounce_type_string_vs_symbol` — `bounceType` of `None` handled via `.get()` defaults.
- `test_type_confusion_permanent_flag_wrong_type` — unknown `bounceType` value does not crash; `permanent` defaults to `False`.

### 4. Giant payloads
- `test_giant_payload_no_crash` — ~50KB payload processed without 500; accepted or honest rejection.

### 5. Replayed events / deduplication
- `test_replayed_bounce_idempotent_dedupe` — replaying the same bounce is idempotent via `sns_dedupe`; second delivery marked `deduplicated=True`, `suppressed=0`.

### 6. Suppression-event handling
- `test_bounce_suppression_persists` — Bounce suppresses recipient, adds blocklist entry, cancels send_queue row, stamps `bounced_at`/`bounce_detail` on `sent_messages`.
- `test_complaint_suppression_persists` — Complaint suppresses recipient, adds blocklist entry with "Complaint" reason, updates `recipient_permissions` to `withdrawn` with complaint reason, cancels send_queue row.

### 7. Unsubscribe-event handling
- `test_unsubscribe_event_processed_without_crash` — Unsubscribe SES event processed without crash; no-op suppression behavior when not configured.
- `test_unsubscribe_with_recipient_suppression` — Unsubscribe for known recipient records consistent state, no corruption.

### 8. Unknown recipient in bounce/complaint
- `test_bounce_unknown_recipient_no_crash` — Bounce for recipient with no matching `sent_messages`/`outreach_leads` row: no crash, `suppressed=0`, blocklist entry still recorded.
- `test_complaint_unknown_recipient_no_crash` — Same for complaint.

### 9. Edge payloads
- `test_empty_message_payload` — Empty `Message` field handled without crash.
- `test_subscription_confirmation_still_works` — `SubscriptionConfirmation` type returns `subscribe_url`, normal operation preserved.

## Confirmed vulnerabilities / strict-xfall pins

No confirmed vulnerabilities were found. All 16 tests pass honestly, exercising the real system code end-to-end. No strict-xfail pins are required for this lane; the existing test suite integrity is maintained.

> **Note:** If future work uncovers edge cases where the webhook handler raises unhandled exceptions (e.g., unexpected payload structures not covered here), a strict-xfail pin should be added to the corresponding test and inverted once the fix lands.

## Real pytest output

```
16 passed, 124 warnings in 53.66s
```

## References

- Lane card: `docs/coordination/lanes/n6-09-webhook-oc-a.md`
- Webhook handler: `app/ses.py:receive_ses_events`, `app/ses.py:process_ses_payload`
- Existing webhook tests: `tests/test_webhook_behavioral.py`, `tests/test_webhook_reliability.py`