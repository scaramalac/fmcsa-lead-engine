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
