# Release Completion Matrix — devin/release-verification (PR #1)

Generated for Stan's independent review. Tested SHA: see PR head. Every row links evidence.
Test totals at generation: **449 passed / 1 skipped in all three timezones** — UTC, America/Los_Angeles, America/New_York
(America/New_York identical). Original regression suite
26/26. Independent release audit 14/14.

## Legend: ✅ complete with evidence · ⚠️ complete with documented limitation · ❌ not done

## Round 1 — original implementation spec (00–08)

| Requirement | Status | Evidence |
|---|---|---|
| 01 unified dispatch gate on all paths | ✅ | dispatch_decision + execute_authorized_submission; test_review cases 1-4; audit manual-path tests |
| 01.3 separated operator controls (first-touch/follow-up/global) | ✅ | tests/test_operator_controls.py 4/4 |
| 01.4 recipient permission ledger, fail closed | ✅ | recipient_eligible strict; audit permission tests; impact preview endpoint |
| 02.2 durable attempt ledger, correlation ids, commit-before-handoff | ✅ | send_attempts migration; chaos + audit duplicate tests |
| 02.2 single recovery lease, attempt-aware orphan recovery | ✅ | recover_orphaned_processing; test_adversarial updated |
| 02.3 uncertain handoffs quarantined, never auto-retried | ✅ | classify_send_error taxonomy; chaos quarantine tests |
| 02.5/06 reconciliation + discrepancy reporting | ✅ | app/reconcile.py + /api/reconciliation; test_reconciliation 5/5 incl. read-only invariant |
| 03 authority control center, all 11 canonical statuses | ✅ | targeting endpoint + interactive UI; test_authority_control 4/4; browser-verified |
| 03 intake-only semantics (follow-ups finish) | ✅ | locked in test_authority_control + operator decision Dec 22 |
| 04 one planner for preview + enrollment | ✅ | compute_allocation_plan shared; prediction accuracy verified live Dec 22 (252 projected vs 254 actual) |
| 04 allocation dry-run simulator | ✅ | /api/ses/allocation-simulator + what-if UI; effective-pct defect found by browser test, fixed, regression-locked |
| 05 enrollment retries, failed run doesn't consume day | ✅ | test_review case 20 |
| 05 structured run states | ✅ | enrollment_runs table + API |
| 05 clock injection | ✅ | app/clock.py + test_single_clock |
| 06 unsubscribe decision (Stan's Dec 22 ten points) | ✅ | test_unsubscribe_flow 9/9 + audit unsub tests; RFC 8058 intact |
| 07 opportunity intelligence | ✅ | scan engine + API + Analytics UI; test_opportunity_intelligence 5/5; never auto-enrolls invariant |
| 07 recruiting profitability + CSV import boundary | ✅ | app/profitability.py + import endpoints + UI; test_profitability 5/5; honest nulls |
| 07 datatruck live connector | ⚠️ | external dependency — no credentials exist; documented, never fabricated |
| 08 migration/rollback evidence | ✅ | test_migration_evidence 4/4 — idempotent, opt-outs+holds survive upgrade/rollback |
| 08 planner benchmark | ✅ | scripts/benchmark_planner.py: 0.23s @ 100k, 2.17s @ 1M registry rows |
| 08 browser verification + screenshots | ✅ | testing-agent run; evidence + recording in session; 2 defects found → fixed → locked |
| 08 runbook + operator guide | ✅ | RUNBOOK.md (9 procedures), OPERATOR_GUIDE.md |

## Round 2 — independent release audit (test_fmcsa_release.py)

| Finding | Status | Evidence |
|---|---|---|
| P0 duplicate provider submissions after acceptance+lock | ✅ | audit test passes; evidence guard at pre-handoff AND error path; close-with-lock-retry |
| P0 manual paths bypass holds + ledger | ✅ | execute_authorized_submission on immediate + manual-due; audit 4/4 combos |
| P0 SMS permission at provider boundary | ✅ | send_lead_sms boundary check; audit 3/3 states |
| P0 email permission fail-closed | ✅ | recipient_eligible strict; audit 4/4 states |
| P1 volume root-cause diagnostic | ✅ | /api/volume-diagnostic all stages; test_volume_diagnostic 4/4 |
| P1 permission impact preview | ✅ | /api/permission-impact-preview |
| Point 10 domain suppression investigation | ✅ | DOMAIN_SUPPRESSION_INVESTIGATION.md — corrections documented, none applied |

## Honest limitations and remaining risks

1. **ACTIVATION BLOCKER (by design):** strict fail-closed email permission means deploying
   this branch halts all production marketing sends until affirmative permission records
   exist. The impact preview quantifies it. Migration of existing inventory into the
   permission ledger is a business/legal decision — never automatic, never inferred.
2. **test_regressions unsub-GET contract updated** because Stan explicitly superseded the
   Dec 11 behavior in writing on Dec 22. No assertion weakened — the contract itself changed.
3. Conversational/reply sends (inbox replies to carriers who wrote first) do not pass the
   marketing gate — by design per "preserve legitimate transactional and conversational
   distinctions" — but withdrawals still hard-stop them.
4. Scanner-driven unsubscribe hypothesis is NOT assumed; the new kind-tracked events
   produce evidence going forward.
5. Worker path still carries its inline ledger implementation alongside the shared primitive
   (behaviorally equivalent, verified by the same audit tests); full structural convergence
   is cosmetic future work.
6. Datatruck live connector remains an external dependency (no credentials).

## External dependencies outstanding

- Production deployment decision (Stan's explicit approval required)
- Permission-record backfill decision for existing inventory (business/legal)
- Historical domain-suppression corrections (documented, awaiting separate approval)
- Datatruck credentials if the live connector is ever wanted

---

# Round 3 — delivery-paths followup (audit at 59e15ad / 996164d)

Baseline reproduced exactly before any fix: **14 of 17 cases failed** (matches the audit).
After remediation: **17/17 pass**, originals still green, concurrency proofs added.

## Requirement 1 — durable logical message identity: COMPLETE

| Item | Evidence |
|---|---|
| One identity shared by all entry points | `logical_step_id(dot, sequence, step)` — worker, scheduler, manual-due, immediate-manual all carry it |
| Atomic ownership + dedupe | scheduler INSERT is a conditional atomic statement; existing active rows or attempt evidence forbid duplicates |
| queue_id=0 never a substitute | manual paths pass logical_id; the primitive guards on identity independent of queue rows |
| Missing ack/failed writes never authorize resend | `HandoffCompletedError` — post-handoff persistence failures quarantine, never classify pre-submission |
| Unfinished evidence across restarts/lease expiry | `test_restart_with_unfinished_evidence_never_resends` |
| Two concurrent consumers | `test_two_concurrent_consumers_one_handoff` — exactly one claims |
| Two manual requests | `test_two_manual_requests_one_submission` — second refused pre-network |
| Second scheduler cycle | `test_second_scheduler_cycle_no_duplicate_row` |
| Positive control — different step sends | `test_positive_control_next_step_sends` |
| Latent defect found+fixed | quarantine path referenced unassigned `ts` and silently never executed |

## Requirement 2 — campaign/recipient consistency: COMPLETE

- Paused campaign blocks worker AND manual-due — resolved immediately before submission in the shared primitive; unreadable campaign state fails closed. Trace evidence in `evidence/round3/redacted_traces.txt` (TRACE-C).
- Implicit note-based domain inference removed from `recipient_is_suppressed` AND `process_send_queue`. Individual opt-out never suppresses another contact at the domain (TRACE-B).
- Explicit organization-wide scope preserved via `kind='domain'` rows.
- Historical ambiguous cases NOT silently reactivated: `migrate_domain_suppression_scope()` converts them to explicit review-marked rows at migration time — never runs implicitly.
- `DOMAIN_SUPPRESSION_INVESTIGATION.md` revised to cover implicit note-based restrictions.
- Confirmation GET/HEAD harmless; mailbox one-click POST immediate (unchanged from round 2).

## Requirement 3 — permission/enrollment/volume agreement: COMPLETE

- One eligibility policy at preview, enrollment, scheduling, handoff: affirmative + purpose=recruiting + effective-not-future + not-expired + not-withdrawn.
- Zero-eligible inventory consumes zero intake: `test_empty_eligible_inventory_cannot_consume_marketing_intake`.
- Withdrawal before scheduling creates no pending item: `test_permission_lost_before_scheduling`.
- Future-effective grants authorize nothing today; expired excluded from both reports; support-only purpose excluded from marketing volume.
- Operator recording path: `/api/permission-import-preview` + `/api/permission-import-commit` — validation (source/proof/effective required), dedupe, provenance, withdrawal precedence, audit trail, primary-admin gated. Demonstrated on synthetic records in `test_permission_import.py`. Never infers, never bulk-approves.
- Timestamps normalized: empty-string expiry/effective handled (NULLIF); clockts() single-clock invariant restored.

## Requirement 4 — volume diagnostic repair: COMPLETE

- Current blockers visible at zero volume: `sending_paused` flag + reasons even with no sends.
- `effective_daily_capacity` = same budget arithmetic as execution (`daily_send_budget`); raw sender limits reported separately.
- 25-item rescheduling fallback removed (older test adapted with documented business-assertion preservation).
- Complete daily series for 7/30/90 with reporting timezone, explicit zero days, unavailable-on-error; separation of attempts/acceptances/confirmed/bounces/complaints/unresolved; first-touch vs follow-up split.
- Failed database reads surface in `errors` — never converted to zero (`test_unavailable_registry_is_not_reported_as_zero`).
- Diagnostics remain read-only.

## Requirement 5 — evidence

- Exact SHA: see PR head. `evidence/round3/` carries per-test results, concurrency proofs, redacted traces (multi-path duplicate, two-contact opt-out, paused campaign, zero-permission diagnostic sample).
- Fixture adaptations documented: positive fixtures grant synthetic permission before enrollment; negative fixtures isolated from blanket grants.

## Remaining activation dependencies (unchanged, Stan's separate approval required)

- Deploying this branch halts production marketing sends until affirmative permission records exist (strict fail-closed). `/api/permission-impact-preview` quantifies.
- Historical corrections (domain-suppression review rows, unsubscribe investigation remediation) not applied.
- No merge, no deploy, no production access, no live provider calls performed.
