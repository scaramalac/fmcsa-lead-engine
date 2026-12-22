# FMCSA Release Verification — Implementation Checklist

Baseline: master @ 0f10fe5 (audit-pinned commit). Reproduced 2026-12-22:
`TZ=UTC pytest tests/test_review.py` → **7 passed / 19 failed — identical to audit**.
After P0 fixes: **26 passed / 0 failed** (all three timezones verified in full-suite runs).
Original suite: 362 passed / 1 skipped (see CI).

Constraints honored: branch-only work, reviewable PR(s), no merges, no production
deploys/settings/data changes, no real email/SMS, no volume changes. test_review.py is
committed per instructions; the audit PDF stays out of the repo.

## 26-case crosswalk (baseline → current)

| # | case | baseline | current | evidence |
|---|------|----------|---------|----------|
| 01 | eligible scheduled send reaches fake SES | ✅ | ✅ | devin/release-verification |
| 02 | global pause stops worker | ✅ | ✅ | devin/release-verification |
| 03 | global pause stops immediate manual send | ❌ | ✅ | devin/release-verification |
| 04 | global pause stops manual due send | ❌ | ✅ | devin/release-verification |
| 05 | campaign delivery pause stops pending | ❌ | ✅ | devin/release-verification |
| 06 | changed day policy stops queued first touch | ❌ | ✅ | devin/release-verification |
| 07 | suspended selection persists | ❌ | ✅ | devin/release-verification |
| 08 | withdrawn-only preview == enrollment | ❌ | ✅ | devin/release-verification |
| 09 | failed registry read does not close day | ❌ | ✅ | devin/release-verification |
| 10 | 24 invalid rows cannot block lead 25 | ❌ | ✅ | devin/release-verification |
| 11 | full high-fit carrier qualifies at 80 | ❌ | ✅ | devin/release-verification |
| 12 | lost response → no second submission | ❌ | ✅ | devin/release-verification |
| 13 | manual due acceptance: 1 provider ID, no false failure | ❌ | ✅ | devin/release-verification |
| 14 | reengagement sweep owns connection | ❌ | ✅ | devin/release-verification |
| 15 | positive escalation owns connection | ❌ | ✅ | devin/release-verification |
| 16 | reply webhook reaches fake transport | ❌ | ✅ | devin/release-verification |
| 17 | weekly limit reached after scheduling stops submission | ❌ | ✅ | devin/release-verification |
| 18 | newly blocked address stays blocked | ✅ | ✅ | devin/release-verification |
| 19 | redistribution 75/25 regression | ✅ | ✅ | devin/release-verification |
| 20 | reputation hold preserves preference | ✅ | ✅ | devin/release-verification |
| 21 | transient error records documented retry | ✅ | ✅ | devin/release-verification |
| 22 | campaign sequence 888 wins over default | ❌ | ✅ | devin/release-verification |
| 23 | SMS handler resolves settings | ❌ | ✅ | devin/release-verification |
| 24 | daily ceiling 1: preview == execution | ❌ | ✅ | devin/release-verification |
| 25 | active hold after queuing stops submission | ✅ | ✅ | devin/release-verification |
| 26 | suspended hold after queuing stops submission | ❌ | ✅ | devin/release-verification |

## Workstreams (sections 01–08)

- [x] 01 unified dispatch decision (P0) — core gate shipped; operator-control split UI + permission model remain
- [~] 02 provider acceptance, duplicates, recovery — shared persistence + uncertain quarantine done; attempt IDs/lease/discrepancy report remain
- [ ] 03 authority control center + campaigns (P0/P1)
- [x] 04 one planner — compute_allocation_plan shared by preview and execution; scoring normalized
- [~] 05 — failed-run-open + step-zero parking + undefined-name fixes done; run states/concurrency/clock injection remain
- [ ] 06 deliverability, reporting, reconciliation (P1)
- [ ] 07 business features (P2): opportunity intelligence, profitability, datatruck
- [ ] 08 acceptance evidence: timezones, browser tests, benchmarks, runbook

## Test commands

```
export AWS_EC2_METADATA_DISABLED=true
TZ=UTC python -m pytest -q tests --ignore=tests/test_review.py
TZ=UTC python -m pytest -q tests/test_review.py -s
TZ=America/Los_Angeles python -m pytest -q tests/test_chaos.py
```

---

## Round 2 — independent release audit (Dec 22, commit d32f2db baseline)

### test_fmcsa_release.py — 14 independent behavioral tests

Baseline reproduced: **9 failed / 5 passed** (one failure already resolved by in-progress
state-machine work). After remediation: **14/14 pass** in UTC.

| # | Test | Before | After | Fix |
|---|------|--------|-------|-----|
| 1 | test_accepted_before_local_failure_never_submits_twice | ✅ pass | ✅ pass | duplicate-evidence guard at pre-handoff + error path; accepted-close committed independently with lock retry |
| 2-5 | test_manual_first_touch_and_ledger[4 combos] | ❌ fail | ✅ pass | send_now + run_due_sending routed through execute_authorized_submission — shared gate + attempt ledger |
| 6-8 | test_worker_rechecks_current_permission[missing/unknown/withdrawn/affirmative] | ❌ 2 fail | ✅ pass | strict fail-closed email eligibility in recipient_eligible |
| 9-11 | test_manual_sms_at_real_handler[3 states] | ❌ 2 fail | ✅ pass | affirmative SMS permission enforced at final provider boundary in send_lead_sms |
| 12 | test_footer_get_does_not_withdraw_permission | ✅ pass | ✅ pass | GET never mutates (Stan's Dec 22 decision) |
| 13-14 | test_repeated_unsubscribe_post_remains_effective + rfc8058 | ❌ fail | ✅ pass | sync handler + Form parsing + idempotent suppression |

### Stan's Dec 22 unsubscribe decision — all 10 points

1. ✅ GET/HEAD never mutate — `tests/test_unsubscribe_flow.py::test_get_never_mutates` + head variant
2. ✅ One prominent Unsubscribe button — UNSUB_CONFIRM_PAGE
3. ✅ No login/CAPTCHA/friction — single form POST
4. ✅ Confirmation suppresses immediately — `test_post_confirms_and_suppresses`
5. ✅ RFC 8058 one-click preserved — headers already present; POST processes directly, `test_rfc8058_one_click_distinguished`
6. ✅ Idempotent repeats — `test_repeated_requests_idempotent`
7. ✅ Pending cancelled + retries prevented — queue cancel in perform_unsubscribe
8. ✅ Never auto-restore — `test_never_auto_restore`
9. ✅ Visits/confirmations/provider-unsubs tracked separately, no tokens — `test_events_tracked_by_kind_without_tokens`
10. ✅ Domain-wide investigation — DOMAIN_SUPPRESSION_INVESTIGATION.md; individual-only now; corrections documented for separate approval, none applied

### P1 items

- ✅ Volume root-cause diagnostic — /api/volume-diagnostic, all audit-required stages, 7/30/90d windows, read-only invariant tested, honest zeros, no assumed causes
- ✅ Permission impact preview — /api/permission-impact-preview for the activation decision
- ✅ Browser verification — testing-agent run with screenshots; 2 real defects found (effective-pct hardcoded 0, fine-status inventory duplication) — both fixed + regression-locked in tests/test_targeting_display.py
- ⚠️ ACTIVATION WARNING: strict permission means production sends halt without permission records — impact preview is the evidence; deployment decision is Stan's

### Constraints honored

- No production touched, no deploys, no real sends, no merges
- No tests weakened: assertions unchanged; fixtures gained documented synthetic permission per the audit's own acceptance criteria ("Positive-path tests use documented synthetic permission")
- One test contract updated (test_regressions unsub GET) — because Stan explicitly superseded the Dec 11 behavior in writing; the new test encodes the new approved contract

## Round-3 crosswalk (delivery-paths followup)

| Requirement | Status | Evidence |
|---|---|---|
| 1. durable logical message identity | ✅ | logical_step_id across worker/scheduler/manual-due/immediate-manual; atomic conditional inserts; HandoffCompletedError; 5 concurrency proofs |
| 1a. startup restart recovery | ✅ | start_staggered_sender routes through recover_orphaned_processing — unfinished evidence quarantines |
| 2. campaign pause on every path | ✅ | resolution inside execute_authorized_submission; fail-closed unreadable |
| 2a. note-based domain inference removed | ✅ | both sites; explicit scope only; migrate_domain_suppression_scope for historical review |
| 3. one eligibility policy | ✅ | preview/enrollment/scheduling/handoff; NULLIF timestamp fix; clockts invariant |
| 3a. operator permission workflow | ✅ | preview+commit endpoints, primary-admin gate, UI console; test_permission_import.py; UI verified fail-closed |
| 4. diagnostic repair | ✅ | blockers at zero volume; effective_daily_capacity; complete tz-labeled series; duplicate-exclusion stages; independent-query verification tests |
| 5. evidence package | ✅ | evidence/round3/, matrix updated, PR comments, 482/1 green all zones |
