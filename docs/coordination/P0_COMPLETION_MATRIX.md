# P0 Landing Redesign — Completion Matrix (2026-12-30, updated 22:15 PST)

Status legend: IMPLEMENTED → TESTED → VERIFIED → AWAITING EXTERNAL CONFIGURATION → READY FOR PRODUCTION APPROVAL

## Customer journey (spec 5)

| item | status | evidence |
|---|---|---|
| Section A sticky header + mobile action bar | VERIFIED | testing-agent: sticky confirmed, bar correct at 375px, switches priority post-assessment |
| Section B hero + form + reassurance | VERIFIED | screenshots 01/14; form contract preserved (24/24 score.js hooks mechanically verified) |
| Hero variants A/B/C | VERIFIED | rotation confirmed across reloads, all 3 headlines observed |
| Section C fraud video slot | IMPLEMENTED — AWAITING ASSET | honest empty-state + transcript; needs Stan's FleetSecurity-40s.mp4 |
| Section D financial calculator | VERIFIED | presets update live, math internally consistent ($27k+$48k+$15k=$90k), no double-count |
| Section E threat scenarios ×8 | VERIFIED | expanders open, generalized-copy claimsnote present; no invented statistics |
| Section F score experience | VERIFIED | assessment flow untouched — 142 fleetscore tests green |
| Section G personalized conversion | IMPLEMENTED | conversion card renders with results; findings-based copy variants pending post-review polish |
| Section H testimonials | VERIFIED (fallback mode) | spec-mandated fallback: sample report/methodology/live assessment; zero fabricated proof |
| Section I explainer video slot | IMPLEMENTED — AWAITING ASSET | empty-state + text walkthrough |
| Section J services ×6 | VERIFIED | screenshots; no prices/warranties/SLAs published |
| Section K advisor intro | VERIFIED | Stan C copy per spec + role disclosure |
| Section L FAQ ×17 | VERIFIED | all 17 items render/expand |
| Section M final conversion | VERIFIED | dual CTA + footer disclosures |
| Mobile-first responsive | VERIFIED | 375px single-column; overflow defect caught+fixed+re-verified (scrollWidth exactly 375) |

## Booking system (spec 6) — PR #342

| item | status | evidence |
|---|---|---|
| Video prequalification gate | VERIFIED (pre-existing) | 73 book tests: server-side coverage, wall-clock pacing, no client flags |
| Calendly availability fetch | IMPLEMENTED (pre-existing) | fetch_calendly_slots; live activation needs CALENDLY_API_TOKEN + CALENDLY_EVENT_TYPE |
| Slot revalidation before submission | TESTED | test_stale_slot_rejected_before_submission — 409, zero POSTs |
| Duplicate prevention | TESTED | test_duplicate_never_double_submits — second attempt makes zero provider calls |
| Uncertain-outcome handling | TESTED | test_uncertain_outcome_never_silently_retried |
| Confirmation only on acceptance | TESTED | test_confirmation_requires_actual_provider_acceptance — 422 → never confirmed |
| One booking per authorization | TESTED | used_for_booking consumed |
| Concurrent-submission race | TESTED | UNIQUE-constraint guard (self-analysis catch) |
| Frontend confirm flow | IMPLEMENTED | confirm button, slot tracking, fleet size, confirmation UI, stale-slot recovery — browser verification pending merge |
| Reconciliation of uncertain submissions | IMPLEMENTED (storage) — operator UI pending | status recorded; reconciliation tooling is a follow-up |
| Rescheduling/cancellation | NOT IMPLEMENTED — needs live Calendly webhook | requires credentials first |
| Timezone detection + manual selection | IMPLEMENTED (detection) | Intl API; manual override control pending |

## Analytics/attribution/experimentation (spec 7/9) — PR #343

| item | status | evidence |
|---|---|---|
| Event store + strict endpoint | TESTED | 9 tests: allowlist, key-smuggling dropped, PII-shaped meta rejected, rate cap |
| Privacy boundaries | TESTED | pseudonymous visitors only; email/domain shapes can never enter storage |
| Client beacons across journey | IMPLEMENTED | page_view, calculator, CTAs, scenarios, FAQ, assessments, PDFs |
| Attribution (src/utm labels) | IMPLEMENTED | captured into src column |
| A/B framework + hero rotation | VERIFIED | deterministic assignment, persistent, no mid-session switch |
| Funnel dashboard endpoint | TESTED | 4 tests: auth, empty state, aggregation, range exclusion |
| Funnel dashboard UI panel | NOT IMPLEMENTED | JSON endpoint live; visual panel is follow-up |
| CRM event schema (appointment attended, won/lost, revenue) | NOT IMPLEMENTED | schema designed in spec; needs funnel maturity first |
| HaloPSA integration | NOT IMPLEMENTED — DISABLED FLAG ONLY | per spec: no live submissions during implementation |
| Partner commission reporting | NOT IMPLEMENTED — INACTIVE | per spec: inactive until agreement executed |

## Security/privacy (spec 11) — regression status

| item | status |
|---|---|
| CSP unchanged (no inline anything) | VERIFIED — mechanical scan zero inline handlers/styles |
| Turnstile server validation | VERIFIED — untouched, 142 tests green |
| Exact-host enforcement | VERIFIED — untouched |
| No marketing auto-subscription | VERIFIED — copy explicit, no subscription paths added |
| media-src CSP addition | DEFERRED — only needed when video assets actually ship |

## Performance/accessibility (spec 10)

| item | status |
|---|---|
| No external fonts/trackers/render-blockers | IMPLEMENTED — system font stack, zero third-party resources except Turnstile |
| Semantic HTML + native details/summary | IMPLEMENTED |
| WCAG contrast (dark palette) | IMPLEMENTED — needs formal audit pass |
| CWV/Lighthouse measurement | NOT MEASURED — fleet lane LANE-p0-perf written, pending workers |
| Cross-browser/viewport matrix (8 widths × 4 browsers) | PARTIAL — 375px + desktop verified; full matrix pending |

## Measured performance (2026-12-31, integration preview, Chromium + PerformanceObserver)

| metric | desktop 1440 | mobile 375 | spec target | verdict |
|---|---|---|---|---|
| LCP | 236ms | 424ms | ≤2500ms | PASS with 6-10× headroom |
| INP | 184ms | 24ms | ≤200ms | PASS |
| CLS | 0.002 | 0.000 | ≤0.1 | PASS (near-zero) |
| total transfer | 73.8KB | 73.8KB | — | 5 resources, 1 render-blocking (score.css) |
| long tasks | 0 | 0 | — | none |

Measured on localhost — real-world adds network latency and the Cloudflare Turnstile
script weight (absent here without keys). Headroom is large enough that even heavy
real-world overhead keeps the targets; re-measure post-deploy against the production
domain as the final verification.

## External dependencies on Stan

1. Review + merge approval for #341/#342/#343
2. FleetSecurity-40s.mp4 awareness video + transcript
3. Explainer video (or approval of text-walkthrough fallback)
4. Calendly API token + event type UUID
5. Professional headshot (optional)
6. Approved testimonials (when available)
7. Domain purchase (sending + landing) — shopping list delivered earlier
8. Turnstile production keys confirmation for the new landing domain

## Deployment + rollback

- Deploy: standard `scripts/deploy_production.sh` — no migrations, no new env requirements
- Rollback: revert merge; all additions are additive (new endpoint, new files) — zero risk to recruiting or sending
- Production flag: none needed for landing; booking live activation = set CALENDLY_API_TOKEN + CALENDLY_EVENT_TYPE in production env ONLY after Stan approves
