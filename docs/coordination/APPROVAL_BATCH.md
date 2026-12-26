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
