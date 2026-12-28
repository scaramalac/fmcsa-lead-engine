# Freight Cybersecurity 2027 — Requirement-to-Test Matrix + Operator Guide

program_key: `freight_cybersecurity_2027_carriers_50_plus`
Branch: devin/cyber2027-program · Status: READY FOR REVIEW (not merge/activation authorization)

## Requirement → where proven

| master-prompt requirement | proof |
|---|---|
| Idempotent versioned import, no overwrite of operator edits | test_import_idempotent_on_retry, test_import_drift_never_overwrites |
| Exact record counts 8/32/24/3 | validate_manifest + test_manifest_count_validation |
| 50+ trucks eligibility boundary | test_fleet_size_boundaries (49/50/51/5000) |
| power_units shortlist-only, conflict holds | test_power_units_only_shortlist_conflict_holds |
| Inactive/revoked/suspended excluded | test_inactive_usdot_excluded, test_revoked_authority_excluded |
| Broker/passenger-only excluded | test_broker_only_excluded, test_passenger_only_excluded |
| Stale/unknown evidence HOLDS, never widens | test_stale_evidence_holds_not_excludes, test_missing_fleet_count_holds |
| Dual-role qualifies on own fleet | test_dual_role_qualifies_on_own_fleet |
| Freshness rule documented | FLEET_EVIDENCE_MAX_AGE_MONTHS=24 (MCS-150 biennial cycle) in module + panel |
| Same policy at every boundary | single evaluate_eligibility used by preview/enroll/reconcile/send-time recheck |
| Direct API cannot lower 50 or bypass | enroll_endpoint calls the same function; no override parameter exists |
| One contact per business, dedupe across DOTs | test_enrollment_dedupes_across_dots (canonical key) |
| Arm pinned per business, all messages | test_enrollment_pins_arm_deterministically (hash-pinned, stable) |
| Permission evidence mandatory (SES explicit request) | test_enrollment_requires_permission_evidence |
| Enrollment of ineligible records never creates series | test_ineligible_records_breakdown_not_series |
| Enqueue NEVER advances | test_enqueued_step_never_advances |
| Failure NEVER advances | test_failed_attempt_never_advances |
| Uncertainty NEVER advances | test_uncertain_attempt_never_advances |
| Acceptance advances exactly once | test_acceptance_advances_exactly_once (incl. re-scan) |
| Days 0/5/12/21 from actual acceptance | test_standard_cadence_day21_implies_day35 |
| No compression after pauses | test_no_catchup_after_pause (late acceptance → late chain) |
| Continuation atomically once after 4th acceptance | test_continuation_only_after_all_four_in_order |
| NL1 at +14d; day 21 → day 35; day 24 → day 38 | test_standard_cadence + test_delayed_fourth_implies_day38 |
| Newsletters 2-12 monthly, clamp + return-to-day | test_month_end_clamp_and_return, test_leap_year_clamp |
| 16-message ceiling, no issue 13 | test_accelerated_full_timeline_16_messages_no_13th_issue |
| Accelerated timeline both arms + no-send control | same test — control never advances past 1 pending row |
| 14-day transition explicit | same test asserts gap == 14 days |
| Eligibility loss mid-series stops chain | test_eligibility_loss_mid_series_stops |
| Send-time recheck through real worker | test_stopped_series_cancels_at_send_time (+ lost-eligibility variant) |
| C1A expiry through 2027-01-12 → evergreen whole-copy | test_c1a_expiry_boundary, test_evergreen_substitution_after_expiry |
| C2A/C3/C4 release gates hold, never substitute | content_release_blockers + test via reconcile HOLD traces |
| Signature exactly once, single line | test_signature_exactly_once_single_line |
| Cadence line once, first email only | test_cadence_line_once_in_first_intro_only |
| Missing postal/unsub holds, never placeholders | test_missing_postal_holds_delivery |
| No company names in copy | test_no_company_names_in_copy |
| Timing in UTC/Chicago/LA/NY, DST-safe | test_cyber2027_timezones.py (13 tests incl. spring/fall DST) |
| Simultaneous workers, no double-enqueue | test_simultaneous_workers_no_double_enqueue |
| Replayed events record once | test_replayed_acceptance_events_record_once + acceptance dedupe by (kind,n) |
| Endpoint tenant enforcement | test_cyber2027_api.py (401/403/viewer-denied matrix) |

## Operator guide (synthetic demo path)

1. Import the manifest once: POST /api/cyber2027/import with the manifest JSON — count validation
   refuses anything but the exact 35 records; retrying is a no-op.
2. Record content approvals in the Cyber 2027 tab (or POST /api/cyber2027/approvals):
   c2a forecast verification, c3 pricing confirmation, c4 incident-target confirmation.
   Without these the affected steps hold forever — they never substitute other copy.
3. Verify sender: an enabled sender account must exist in the cybersecurity workspace,
   plus a postal address in settings — both are hard release blockers shown in the panel.
4. Dry-run any DOT list in the panel (nothing enrolls, nothing queues).
5. Enroll verified businesses with documented permission evidence (SES: explicit request
   covering the series). Everything else is automatic: reconcile runs with queue processing.
6. The panel shows: exclusion breakdown with reasons, pipeline phases, next sends with
   due dates and overdue flags, per-arm KPIs (unmeasurable values show —, never fabricated),
   release blockers, pause control.

## External launch prerequisites (NOT implemented here — Stan decisions)
- Verified postal address + working unsubscribe infrastructure for the cybersecurity brand
- The EFROS referral relationship disclosure workflow before any branded handoff
- SCORE reply fulfillment is human-only: a person must supply the verified provider link
- C2A re-verification in 2027 before use; retirement end of 2027
- SES explicit-request documentation per business (permission evidence field)

## Verification log — review round 1 (2026-12-28, independent adversarial review by OC-5)

Four findings confirmed and fixed, disposition posted on PR #231:
1. dead/duplicated unsubscribe at real send path → system token substitution + capability gate (`{{unsubscribe_url}}` rendered, worker substitutes real per-row signed token; missing `public_base_url` config = hold)
2. status endpoint workspace scoping
3. tenant-triggered reconcile scoping
4. UTC-vs-local acceptance date slicing → `business_date_of()` tz-aware conversion; regression: `test_evening_acceptance_counts_local_business_date_not_utc`, `test_morning_acceptance_same_day_both_zones`

Additional proofs added same round: `test_direct_api_cannot_lower_the_50` (doctored-payload enrollment attempt), `test_eligible_50_truck_carrier_enrolls_with_evidence` (positive control through real API + registry), `test_enroll_without_permission_evidence_refused` (empty/whitespace/missing evidence), `test_unsubscribe_token_substituted_by_worker_never_baked`, `test_render_gate_requires_unsub_capability_evidence`.

Registry-schema alignment fix: eligibility reads `classdef` (the FMCSA carrier classification string) as primary freight/passenger evidence and `email_address` as the contact field — verified against `ingest.py` schema. `carrier_operation` alone (interstate/intrastate) is never freight proof.

## Known approximations (honest engineering notes)
- **C1A expiry boundary**: the spec says "expires 2027-01-12 inclusive recipient local time".
  The variant decision uses the program business date (America/Chicago) rather than each
  recipient's own zone — recipients span US zones and the variant is fixed at enqueue time.
  Effect: within a few hours of the boundary midnight, a recipient in an earlier zone could
  receive the expiring variant on their Jan 13 local. Immaterial to the copy's intent (the
  December-incident reference), documented here rather than hidden.
- **Unsubscribe substitution**: the rendered copy carries the system token; the worker
  substitutes the real per-row signed URL at dispatch. Verified end-to-end through the
  worker path in sendtime tests — but the first live send should be eyeballed for the
  final footer shape, as with any template change.

## Verification log — round 2 (Dec 28, UTC morning)

- Census-data alignment: eligibility verified against the real ingest shapes — title-case
  normalized statuses (Active/Inactive/Pending/Revoked/Withdrawn/Out of service), JSON-array
  cargo_types, census carrier_operation letter codes. Two gaps found+fixed: "Out of service"
  and "Withdrawn" were imprecisely held instead of excluded; json-array cargo evidence now proven.
  Proofs: test_census_normalized_authority_values, test_census_normalized_usdot_values,
  test_json_array_cargo_types_shape. Mixed freight+passenger carriers correctly NOT passenger-only.
- Copy-integrity audit of the real 35-record manifest: zero placeholders, zero internal
  artifacts, zero recruiting/tracking contamination in outgoing copy. All 6 URLs live in
  internal_only operator-guidance fields. Regression proof added: internal notes can never
  reach rendered output even when the content row is poisoned (test_internal_notes_never_reach_rendered_output).
- CI portability repair: backup script paths extracted as monkeypatchable constants
  (same fix as master hotfix #238) — the Lane-A-merged backup tests were environment-dependent.
- Copy-review observation for Stan (not a compliance defect): C4B's internal note carries a
  markdown link ("EFROS free domain score") that reads like it may have been intended as
  outgoing copy. Whether the score link belongs in outbound mail is a copy decision —
  currently it stays internal per spec (no links in outgoing messages).

## Verification log — round 3 (final, Dec 28 ~09:20 UTC)

- CI root cause found: branch conflicted with master after #225 — GitHub silently skips
  pull_request CI on conflicted PRs. Master merged in, conflict resolved (a11y block + panel coexist).
- Wall-clock flake class fixed at root: dispatch_decision now takes policy time from the app
  clock abstraction. PRODUCTION-NEUTRAL (clock = real time) but deterministically mockable.
  The weekend send-window tests previously only passed when real LA time was a weekend —
  they would have gone red on master every weekday night. NOTE: same fix should ride to master;
  if this branch's merge is delayed, master CI will flake on weekday nights (tests only, no runtime impact).
- Brittle scan test repaired to scan full function body (assertion unchanged — not weakened).
- Full suite on final head: 1528 passed, 1 skipped locally. CI GREEN on final head (job 161592923786).
- Adversarial schedule proofs added (OC-18 lane implemented by CTO after worker congestion):
  exhaustive 29/30/31 anchor table across 2027-2028 (never skips a month), NL1 continuation
  atomicity under repeated reconcile, out-of-order acceptance evidence halt.
