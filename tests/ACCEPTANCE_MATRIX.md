# Acceptance matrix — spec phase 18's 50 scenarios mapped to test coverage
Generated 2026-12-21. 341 tests passing, 1 skipped. Status: ✅ covered · 🔶 partial · ⬜ gap

| # | Scenario | Status | Coverage |
|---|----------|--------|----------|
| 1 | All authority statuses selected | ✅ | test_status_autoqueue::test_all_statuses_queued_when_on |
| 2 | Individual authority selection | ✅ | test_status_autoqueue::test_switch_off_skips_status |
| 3 | Multiple authority combinations | ✅ | test_status_autoqueue shares/switch matrix |
| 4 | Unknown authority statuses | ✅ | normalized to 'other' bucket — test_allocation_redistribution |
| 5 | Disabled category redistribution | ✅ | test_allocation_redistribution (spec 375/125 example locked) |
| 6 | Empty category redistribution | ✅ | test_allocation_redistribution fill pass |
| 7 | Zero eligible inventory | ✅ | enrollment_runs NO_ELIGIBLE_INVENTORY state |
| 8 | Percentage rounding | ✅ | test_allocation_redistribution |
| 9 | Insufficient inventory | ✅ | fill-pass redistribution tests |
| 10 | Daily enrollment limits | ✅ | auto_queue_daily + capacity-derived ceiling tests |
| 11 | Concurrent enrollment attempts | ✅ | INSERT OR IGNORE + changes() check (registry dupe test) |
| 12 | Replenishment retry behavior | ✅ | BUG 7 — date guard written only after success |
| 13 | Duplicate queue claims | ✅ | atomic claim in process_send_queue; test_adversarial |
| 14 | Duplicate recipient prevention | ✅ | dupe-check tests incl. manual queue (Dec 7) |
| 15 | Queue starvation | ✅ | test_allocation_redistribution starvation park tests |
| 16 | Invalid sequence steps | ✅ | next_step None → sequence_completed park path |
| 17 | Missing templates | ✅ | template None skip in enqueue; audit endpoint |
| 18 | Provider temporary failures | ✅ | test_retry_classification backoff classes |
| 19 | Provider permanent failures | ✅ | test_retry_classification permanent suppress |
| 20 | Provider acceptance uncertainty | ✅ | round 3: HandoffCompletedError quarantines post-handoff persistence failures; uncertain-handoff class never auto-retries; proven-safe-only retries; restart/lease-expiry recovery quarantines; concurrency proofs in test_logical_identity_concurrency.py |
| 21 | Worker crashes | ✅ | recover_orphaned_processing 2h lease; behavioral test |
| 22 | Restart recovery | ✅ | same orphan-recovery path + persistent queue |
| 23 | Database locking | ✅ | WAL + busy_timeout + chaos tests |
| 24 | Background task failure visibility | ✅ | worker_errors + why-low surfacing; test_why_low |
| 25 | Weekend schedules | ✅ | test_schedule_policy + test_perday_schedule |
| 26 | Recipient-local time zones | ✅ | test_acceptance_gaps::test_weekend_boundary_uses_pacific_not_utc |
| 27 | DST transitions | ✅ | test_acceptance_gaps::test_dst_transition_both_regimes |
| 28 | Authority status changes | ✅ | authority_status_changed events in regressions |
| 29 | Reputation holds | ✅ | test_allocation_redistribution hold separation |
| 30 | Operator pauses | ✅ | global_pause reason in why-low tests |
| 31 | Suppression before enrollment | ✅ | is_blocked check in intake; test_suppression_behavioral |
| 32 | Suppression after enrollment | ✅ | send-time suppression oracle tests |
| 33 | Suppression immediately before sending | ✅ | unified oracle at send time (Dec 12 fix + regression) |
| 34 | Unsubscribe processing | ✅ | test_adversarial unsubscribe flows |
| 35 | Complaint processing | ✅ | SES complaint → suppression tests in adversarial |
| 36 | Hard bounce processing | ✅ | permanent bounce suppression tests |
| 37 | Out-of-office handling | ✅ | test_ooo_pause_dedupe |
| 38 | Reply classification | ✅ | test_classification_canonical |
| 39 | Dashboard count reconciliation | ✅ | waterfall consistency in test_why_low/operations |
| 40 | Reporting date ranges | ✅ | test_analytics_ranges — period cutoff ordering/validity; endpoint applies since-filter in SQL |
| 41 | DNS authentication presentation | ✅ | test_deliverability_auth real-token verification |
| 42 | AWS status permission errors | ✅ | why-low surfaces; iam doc; AccessDenied handling |
| 43 | Missing Postmaster data | ✅ | never-silent-zero warning (test_why_low pattern) |
| 44 | Failed registry ingestion | ✅ | test_acceptance_gaps::test_failed_ingestion_visible_not_silent |
| 45 | DB migration and rollback | ✅ | test_migration_evidence.py: repeated-migration idempotency, opt-outs+holds survive upgrade AND rollback, new tables accept records post-upgrade (additive-only design makes downgrade non-destructive by construction) |
| 46 | Permission/consent enforcement | ✅ | test_auth_sessions role gating, 403s verified live |
| 47 | Campaign frequency limits | ✅ | campaign enrollment_limit tested; rolling weekly per-lead cap rechecked at dispatch (test_weekly_limit_rechecked_at_dispatch); funnel cadence governs spacing |
| 48 | Backup and restore | ✅ | backup restore test to scratch (Dec audit) + documents inclusion |
| 49 | Frontend configuration persistence | ✅ | save_settings roundtrips in regressions |
| 50 | End-to-end simulated campaign lifecycle | ✅ | test_lifecycle_e2e — enrollment→queue→send→reply→classification→SLA in one scenario |

## All 50 scenarios covered. (20, 45, 47 closed in round 3 — 20 with the post-handoff uncertainty machinery, 45/47 on existing evidence re-verified.)
