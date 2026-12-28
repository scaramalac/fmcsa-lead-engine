# Approval batch — decisions requiring Stan's explicit sign-off

Updated continuously by the CTO. Nothing here executes without approval.

## 1. Production deploy (master → portal.truck-provider.com)

**What ships:** ~60 commits since deployed 96b8779. Operator-visible:
- SLA first-response badges + 'SLA overdue' filter in the inbox (browser-verified)
- Mobile email preview in the template editor — 320/390/768px simulation, inert unsubscribe,
  missing-personalization warnings (browser-verified, two rounds)
- Audience tag picker in campaign studio (clickable include/exclude pills, browser-verified)
- Templates editor + campaign action rows collapse correctly on phones (browser-verified)
- Enrollment control correctness: pause cancels only the target enrollment's rows,
  resume re-stages the cancelled step instead of skipping it (regression-tested independently)
- Preview tag-blindness fix, DNS evidence honesty, spintax/casing fixes
- +90 regression tests (suite 781 → 870+)

**Migration content:** one additive column `send_queue.enrollment_id` — rehearsed on a
production-data copy: applies cleanly, all rows intact, zero dependency changes, rollback =
db backup + git reset + restart (documented procedure).

**Risk:** low-moderate — large diff but heavily regression-tested; sending-path changes in
the window are additive scoping/identity hardening, not policy changes.

## 2. LATENT DEFECT fix — sending_policy timezone normalization (found by OC-2)

`sending_policy(when)` evaluates weekday/holiday on the passed datetime's own calendar
without converting to America/Los_Angeles first. A caller passing an aware UTC datetime
gets weekend/holiday evaluated on the UTC day — wrong whenever UTC and LA fall on different
calendar days (every evening/morning edge). Currently latent: production callers pass
`when=None` (wall clock correctly converted). The fix is a 3-line normalization but it IS
sending logic — approval required before implementation. Characterization tests documenting
current behavior + the exact divergence land independently (QWEN-021).

## 3. Standing reminders

- Cybersecurity domain + mailboxes provisioning (Stan's action)
- Postmaster OAuth re-consent (Stan's action)

## 4. URGENT — CONFIRMED cross-tenant leak in analytics (found by OC-1, proof in PR #119)

`/api/ses/analytics` per_step / totals / per_day aggregates do NOT apply workspace scoping:
workspace 1's funnel numbers include workspace 2's sends (proved: seeded 3 ws1 + 7 ws2,
ws1 view returns 10). per_template IS correctly scoped — the leak is specific to those
three surfaces. Live impact today: moderate — both current workspaces are your own
operations, so no external tenant sees foreign data yet, but the multi-tenant SaaS
promise is broken on this surface. Fix is small (apply the existing workspace_scope
helper to three queries) but touches the tenant-isolation surface = your explicit
approval required. A ready-to-merge fix branch will be prepared so approval-to-fix is
minutes. Regression proof: tests/test_funnel_analytics.py::test_multi_workspace_scoping_no_cross_tenant_leakage
(currently xfail-marked strict pending the fix — assertion itself never weakened).


## Item 5 — PROVEN INVARIANT VIOLATION: orphaned queue rows dispatch (sending logic — approval required)
OC-7 proved with a synthetic repro: a pending `send_queue` row whose enrollment was hard-deleted **still dispatches to the provider** — `process_send_queue` never verifies enrollment existence/liveness before `execute_authorized_submission`. Decided contract: at dispatch time, if `enrollment_id` is present and the enrollment is missing or not `active`, the row is cancelled, never sent. OC-7's xfail(strict) regression test documenting the desired behavior lands in QWEN-024; the fix itself is sending logic and requires your explicit approval. Today no production path hard-deletes enrollments (close is a terminal status update), so exposure is latent not live — but the invariant belongs in the dispatch layer regardless.

## Item 6 — SLA inbox followup findings (post-merge review of merged PR #106, no approval needed — informational)
OC-5's independent review found: (a) follow-up replies never reopen SLA windows — first-response SLA is computed per sender globally, so repeat contacts stay 'met' forever; (b) N+1 query shape — ~1 query per inbox contact, needs index + aggregation work before large inboxes; (c) legacy replies with NULL account_email are invisible to workspace-1 SLA scoping (inconsistent with workspace_scope's NULL-inclusive legacy handling). All three are queued as followup work; none affect correctness of the merged single-reply cases.


## Item 4 update — scoping fix strengthened twice since first staging
OC-5's adversarial review proved the first version partial; the branch now (a) strips every unverifiably-scoped surface for non-legacy workspaces (whitelist expansion pattern — safe state is the default), and (b) migrates per_domain_type/per_variant/per_week/per_state/per_hour/step1_sent onto proper scoping. Remaining stripped surfaces (funnel, queue counts, placement, per_identity, per_domain) return for non-legacy only after their deeper migrations. OC-1's strict leak tests pass 4/4 against the branch. When you approve item 4, merge order: #122 first, then #119 goes green and merges.


## Current state — everything staged for one-word approvals (2026-12-26 3:45pm PST)
All three gated code items are now draft PRs, rebased onto current master, full-suite green, independently verified:
- **Item 2 (timezone)**: PR #133 — characterization tests inverted to assert corrected semantics; naive=business-local semantic confirmed against the test corpus
- **Item 4 (tenant scoping)**: PR #122 — strengthened twice after OC-5's adversarial review; whitelist + migrated surfaces; merge order #122 → then #119 turns green → merge #119
- **Item 5 (orphan dispatch)**: PR #129 — xfail discipline forced its own removal as designed
A single "approve all" or item-by-item approvals execute in minutes.


_Merge rehearsal 4:30pm PST: #122 + #119 combined on master = 946 passed, 1 skipped, 1 xfailed — the coordinated sequence is proven end-to-end._


## Item 5 followup note (post-merge work, not a blocker)
OC-5's independent verification of #129 confirmed: guard correct, dispatch path singular, no bypasses — and found one improvement for after merge: positive-reply routing sets enrollment status='positive' WITHOUT cancelling that enrollment's staged queue rows at state-change time. #129's dispatch-time guard makes this safe (rows cancel at dispatch), but cancellation should also happen at state-change. Logged as followup — does not affect the approval decision.
