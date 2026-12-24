# Central Development Register — FMCSA Lead Engine

Consolidated phase register per the 2026-12-24 directive. Evidence-linked; statuses reflect
actual verified behavior, not intent. Legend: ✅ verified-complete · ◐ partial · ⬜ open.

## Release trains (completed rounds)

| round | scope | status | evidence |
|---|---|---|---|
| R1 release verification | P0 dispatch safety, unified planner | ✅ merged (PR #1) | 26/26 audit tests, full suite green ×3 tz |
| R2 opt-out regime | email opt-out per operator directive | ✅ merged (PR #2, contained in #3) | deploy-verified |
| R3 delivery paths | delivery-path audit remediation | ✅ merged (PR #1 follow-up) | independent tests green |
| R4 dispatch hardening | 32-test independent audit remediation | ✅ merged (PR #3) | 32/32 at 614f02df; matrix in repo |
| P02 release blockers | sender fallback removal, zero-limit semantics, IANA tz, unified submissions, atomic capacity | ✅ merged (PR #3 at 46c6f7b) | 20/20 regression tests ×4 tz, 567/1 full suite; P02_HANDOFF.md; deployed 2026-12-24 15:25 UTC, production-verified |

## Multi-campaign workspaces (round 5, PR #4 — in progress)

| item | requirement | status | evidence |
|---|---|---|---|
| B1 | workspace switcher + campaign management UI | ✅ | browser-verified, evidence/jr*.png |
| B1 | six-step creation wizard (backend) | ✅ | 25/25 workspace tests incl. foreign-sender refusal, revision confirmation |
| B1 | wizard preview rendering depth (frontend) | ◐ | prompt-based steps live; rich preview open |
| B2 | independent enrollments + durable intent ids | ✅ | tests incl. concurrency |
| B3 | sender workspace isolation, never-borrow | ✅ | tests |
| B3 | reply routing verified-signals-only | ✅ live-wired | route_inbound_event in IMAP pipeline at 41ee1a6; ambiguity quarantines |
| B3 | hardcoded brand fallback removal | ◐ | unsub pages done; other renderers open |
| B4 | authorization policy engine + frequency guard | ✅ | tests |
| B5 | migration dry-run/repeatable/rollback | ✅ | test_migration_drill.py 2/2 |
| acceptance | continuous video journey desktop+mobile | ⬜ | screenshots done; video open |

## Standing platform capabilities (verified in earlier rounds)

permission enforcement · suppression scopes · uncertain-send quarantine · duplicate
prevention (atomic identity) · capacity throttle + warmup · reputation guards ·
deliverability center · inbox/CRM + speed-to-lead · analytics per-step funnel ·
allocation simulator · authority targeting (11 statuses) · backup/restore drills ·
security sweep (auth, IDOR, XSS, injection) · DNSBL monitoring · thread-verified
reply detection · hot-reply notifications

## Outstanding defects
None known open. The 2 uncertain queue rows in production are correct quarantine of
pre-deploy evidence (safety system working as designed).

## Release readiness
- master @ 2017bee: production-live, verified.
- PR #4 (41ee1a6): merge-blocked on acceptance completion — est. end of day 2026-12-24.
- Production restrictions per directive: no further merge/deploy without explicit approval.
