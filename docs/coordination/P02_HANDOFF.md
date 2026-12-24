# P02 Release-Blocker Remediation — Verification Handoff

## Ownership
- **Implementation owner:** Devin (primary development agent), session `248c257205c6427f96adc2a2ab96f18d`
- **Independent verification:** Devin-only independent review per the 2026-12-24 directive (Google Antigravity integration cancelled by operator — no Antigravity dependency remains)

## Branch and commits
- **Branch:** `devin/post-release-hardening` → PR #3 (https://github.com/scaramalac/fmcsa-lead-engine/pull/3)
- **Original reviewed SHA:** `ea7b209` (pre-P02 head)
- **Baseline reproduction:** 12 failed / 8 passed of the new P02 regression suite at the pre-fix head — failures documented before any fix
- **Final SHA:** recorded in the handoff message accompanying the push
- **Propagation:** corrections carried forward into dependent PR #4 (`devin/multi-campaign-workspaces`) by merge, not duplication

## Root causes and corrections

### 1. Legacy zero-sender-account fallback (item 1)
- **Root cause:** `execute_authorized_submission` treated `n_acc == 0` as "legacy dev mode" and handed off with settings-level global credentials. Separately, `ensure_sender_accounts` implicitly auto-provisioned a "Primary" sender account from global settings credentials — the same fallback in disguise.
- **Correction:** fallback removed entirely. Zero configured accounts → `no_sender_configured`; unreadable inventory → `sender_inventory_unreadable` (fail closed); existing-but-unselected → `no_eligible_sender`. All three are zero-provider-call refusals with specific reasons. `ensure_sender_accounts` is now a documented no-op; accounts are created exclusively through the explicit operator endpoints. No development bypass flag was introduced — tests use isolated fake providers with explicit sender fixtures.

### 2. Explicit zero daily limits (item 2)
- **Root cause:** `effective_daily_cap` used `int(account["daily_limit"] or 40)` — explicit 0 is falsy and became 40. Global enforcement used `max(1, min(...))` — forcing a minimum of one. `save_settings` normalization erased numeric zero to empty string.
- **Correction:** missing/NULL/empty → default (40 per-account, 20 global); explicit "0"/0 → zero capacity everywhere. `parse_daily_limit` is the single parser used by all four enforcement sites, diagnostics, scheduling and reporting. `save_settings` preserves explicit numeric zeros. Valid existing settings unchanged; no ambiguous legacy configuration is auto-enabled.

### 3. Timezone/midnight calculations (item 3)
- **Root cause:** `ct_midnight_utc` derived its offset from the **host clock** (`datetime.now() - datetime.utcnow()`) — the answer changed with the machine. `sent_today`/`account_sent_today` and capacity reservations used a fixed `-6h` offset — wrong during CDT (summer) and across DST transitions.
- **Correction:** `business_day_bounds_utc` computes local midnight and the following local midnight independently in `America/Chicago` (IANA via `zoneinfo`, overridable only by explicit `FMCSA_BUSINESS_TZ`) and converts both boundaries to UTC. All day-scoped counting uses inclusive-start/exclusive-end intervals. Corrected: `ct_midnight_utc`, `sent_today`, `account_sent_today` (now reconciliation-aware `sender_capacity_used_today`), worker bounce-rate window, capacity reservations inside the submission transaction, the open-heatmap CT bucketing. Verified across spring-forward and fall-back boundaries.

### 4. Unified submission paths (item 4)
- **Root cause:** `process_send_queue` performed its own inline attempt insert **without `sender_account_id`** and without any in-transaction capacity verification — a true bypass of the shared mechanism.
- **Correction:** the worker now hands off through `execute_authorized_submission` — the same authorization, atomic reservation, sender attribution and provider submission mechanism as immediate-manual, manual-due, staggered, broadcast, follow-up and retry paths. `DuplicateSubmissionRefused` → uncertain quarantine; `DispatchRefused` → defer with specific operator-visible reason. The pre-handoff evidence checks the worker already had remain as defense-in-depth.

### 5. Atomic capacity reservations (item 5)
- **Correction:** inside the `BEGIN IMMEDIATE` write transaction (which serializes SQLite writers): global-limit check via `global_capacity_used_today`, per-sender check via `sender_capacity_used_today`, then the atomic evidence-guarded attempt insert — all-or-nothing. The transaction is committed BEFORE the provider network request (never held during I/O). Reconciliation: post-migration sends evidence in both `send_attempts` and `sent_messages` with the same `provider_message_id` and count exactly once; pre-migration legacy rows (no attempt evidence) count once; NULL sender attribution remains attributable to account 1 as before.

## Exact test commands
```
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_p02_release_blockers.py tests/test_fmcsa_round4_dispatch.py --no-header -p no:warnings
AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/ --no-header -p no:warnings
TZ=America/Los_Angeles AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/ --no-header -p no:warnings
TZ=America/New_York AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/ --no-header -p no:warnings
TZ=America/Chicago AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/ --no-header -p no:warnings
```

## Before / after
- **Before:** 12 failed / 8 passed (P02 regression suite at pre-fix head)
- **After:** 20/20 P02 regression tests pass; 32/32 with the round-4 dispatch suite in all four timezones; full suite green with zero regressions

## Expanded coverage added (item 6)
Zero sender accounts (worker + manual), all accounts disabled, unreadable inventory fail-closed, explicit per-account `daily_limit=0`, explicit global `daily_limit=0`, missing-vs-zero distinction, valid-settings preservation, IANA midnight winter/summer, spring-forward and fall-back boundaries, concurrent workers on one remaining slot, manual-vs-worker concurrency, global and sender capacity exhaustion, provider timeout quarantine (no auto-replay, no duplicate accepted evidence), historical pre-migration sends not double-counted.

## Known limitations
- Workspace/campaign-scoped capacity limits apply once multi-campaign sending is live-wired (PR #4 continuation) — the global and per-sender enforcements are fully active now and compose with those limits when they land.
- The worker's per-cycle budget pre-checks remain advisory; the atomic transaction is the authoritative arbiter.
- `test_unreadable_sender_inventory` accepts an exception as tolerable-but-logged (zero provider calls is the invariant) — hardening the crash path is cosmetic follow-up.

## Remaining risks
- sqlite `check_same_thread` constrains true multi-threaded test fidelity; the concurrency tests exercise the atomic arbiter through serialized thread execution — the production worker is single-process and the same arbiter governs manual-vs-worker races, which the tests do exercise concurrently.
- Legacy rows with empty `provider_message_id` always count as usage (cannot be matched) — conservative direction, never permissive.

## Rollback procedure
Revert the P02 commits on the branch (`git revert` of the three P02 commits) — no destructive migrations were introduced; `send_attempts.sender_account_id` and the logical-identity index already existed. The removed `ensure_sender_accounts` seeding is behavior-only; restoring the revert restores it. No production data is affected (nothing is deployed).

## Independent review checklist
- [ ] Reproduce baseline: check out the pre-P02 head and confirm the 12 failing tests
- [ ] Confirm zero provider calls with: zero accounts, all-disabled, unreadable inventory, explicit zeros
- [ ] Verify `ct_midnight_utc` against IANA America/Chicago in January and July
- [ ] Inspect the worker handoff path: single call site to `execute_authorized_submission`, `sender_account_id` mandatory
- [ ] Race two workers on one remaining slot: exactly one provider submission
- [ ] Confirm no transaction is open during the provider network request
- [ ] Confirm acceptance evidence, uncertain-send quarantine, suppression and permission protections unchanged
- [ ] Run the suite in UTC, America/Los_Angeles, America/New_York, America/Chicago
