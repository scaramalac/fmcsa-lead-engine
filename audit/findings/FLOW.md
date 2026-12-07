# MODULE FLOW — Workflow / automation correctness

| Sub-check | Status | Evidence |
|---|---|---|
| Reply stops sequence exactly once | PASS | item-5 closeout + alias tests: human reply (incl. alias via thread headers) cancels pending steps; OOO/auto-submitted does not |
| Sequence edit-while-running | PASS | steps materialized per-recipient in send_queue — template edits don't rewrite in-flight copies (round 3) |
| Unsubscribe mid-flight race | PASS | suppression re-checked inside send_email at handoff (`test_suppression_rechecked_at_send_time` + item 2) |
| Zombie/stuck campaigns | PASS | stale-claim requeue test; worker-stall alerting (fixed false-positive logic Dec 6) |
| Integration token lifecycle | PASS partial | Postmaster token encrypted; revocation handling = re-link via UI; no multi-tenant token sharing possible |
| A/B assignment stability | N/A | no A/B feature exists |
| Timezone/DST send windows | PASS | CT-aware window logic verified round 4-5; pacing spread Dec 6 |
| Duplicate-send crash window | DOCUMENTED | seconds-wide inherent at-least-once window; stale requeue 30min; honest residual |
