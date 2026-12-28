# Release notes — deploy 2026-12-26 2:22pm PST

## Operator-facing (what you'll notice)

**Inbox**
- SLA first-response badges on every thread: green "met", red "overdue" (target 4h), amber "pending"
- "SLA overdue" filter chip — one click to everything that needs a response now
- Follow-up replies reopen the SLA window — a contact who writes back never looks "handled" when they're waiting again

**Template editor**
- Design-blocks palette: 5 insertable blocks (Header, CTA button, Divider, Footer/compliance, Bullet list) drop correct personalization tokens + the CAN-SPAM footer into the body at your cursor — no more hand-typing {{variables}}
- Mobile preview: see exactly how the email renders at phone width (390px) with worst-case long company names and missing-data warnings before you send
- Spintax tester, dark mode throughout

**Campaign studio**
- Audience tag picker: visual include/exclude tag selection instead of hand-typed lists
- Funnel step reordering (↑/↓) — no more delete-and-recreate to change step order *(in the NEXT deploy — merged 30min after cutoff)*
- Templates editor collapses properly on phones; campaign rows responsive

**Analytics**
- Bot-open filtering: automated security-scanner opens no longer inflate open rates or hot-lead notifications — human engagement only
- Per-step funnel view correctness (cross-tenant scoping staged in #122, pending approval)

## Platform/hardening (invisible but load-bearing)
- Enrollment-scoped queue cancellation: pause/close of one enrollment can never cancel another contact's mail
- Resume rewinds correctly — paused enrollments restart the step they were on instead of silently skipping it
- DNS evidence honesty + blacklist monitoring regression coverage
- Queue rows carry campaign identity; pinned senders never substitute
- 946-test suite (was ~600 a week ago); determinism fixed (Christmas-day incident); every UI change browser-verified pre-merge

## Corrected on analysis, not a defect
- Saturday's midday send pause = weekend policy working as configured (follow-ups off weekends)
