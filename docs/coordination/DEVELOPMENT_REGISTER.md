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

## Multi-campaign workspaces (round 5, PR #4 — merged and live 2026-12-24)

| item | requirement | status | evidence |
|---|---|---|---|
| B1 | workspace switcher + campaign management UI | ✅ | browser-verified, evidence/jr*.png |
| B1 | six-step creation wizard (backend) | ✅ | 25/25 workspace tests incl. foreign-sender refusal, revision confirmation |
| B1 | wizard preview rendering depth (frontend) | ✅ | journey-verified incl. completion-route fix |
| B2 | independent enrollments + durable intent ids | ✅ | tests incl. concurrency |
| B3 | sender workspace isolation, never-borrow | ✅ | tests |
| B3 | reply routing verified-signals-only | ✅ live-wired | route_inbound_event in IMAP pipeline at 41ee1a6; ambiguity quarantines |
| B3 | hardcoded brand fallback removal | ✅ | deployed with PR #4 |
| B4 | authorization policy engine + frequency guard | ✅ | tests |
| B5 | migration dry-run/repeatable/rollback | ✅ | test_migration_drill.py 2/2 |
| acceptance | continuous video journey desktop+mobile | ✅ | synthetic-instance journey recorded at 4df599c→f09349c |

## Standing platform capabilities (verified in earlier rounds)

permission enforcement · suppression scopes · uncertain-send quarantine · duplicate
prevention (atomic identity) · capacity throttle + warmup · reputation guards ·
deliverability center · inbox/CRM + speed-to-lead · analytics per-step funnel ·
allocation simulator · authority targeting (11 statuses) · backup/restore drills ·
security sweep (auth, IDOR, XSS, injection) · DNSBL monitoring · thread-verified
reply detection · hot-reply notifications

## Workspace separation + large-fleet pipeline (2026-12-24, PRs #5-#14 — all merged and live)

| item | requirement | status | evidence |
|---|---|---|---|
| lifecycle enforcement | pause/archive/draft actually stop sending | ✅ | PR #6, 13/13 independent audit tests |
| migration fixes | registry attach, inactive to paused, intake sync | ✅ | PR #6 |
| data separation | dashboard/analytics/inbox/templates/senders per workspace | ✅ | PRs #7-#9, browser-verified both directions, zero console errors |
| domain health scoping | per-workspace | ✅ | PR #11 |
| enrollment email repair | 8,369 production rows backfilled from registry | ✅ | executed 2026-12-24 with backup, exactly reconciled |
| audience fill | biggest-first enrollment, capacity-sized, suppression-aware | ✅ | PRs #10/#12/#14, endpoint tests incl. idempotency |
| large-fleet census | 15+ truck carriers ingestion | ◐ in progress | digit-width ranged download grinding through Socrata per-IP throttling |
| 15+/50+ cards | market sizing cards in cybersecurity context | ✅ | live |

## Outstanding defects
None known open. The 2 uncertain queue rows in production are correct quarantine of
pre-deploy evidence (safety system working as designed).

## Release readiness
- master @ PR #14 merge: production-live, verified; 666 sends today, zero errors.
- Production restrictions per directive: no further merge/deploy without explicit approval.
- Cybersecurity workspace cannot send until domains/senders configured — by design.
