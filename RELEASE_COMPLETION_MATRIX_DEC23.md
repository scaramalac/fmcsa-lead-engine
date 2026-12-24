# Release completion matrix — Dec 23 round (master prompt + test_fmcsa_dec23.py)

Baseline: PR #3 at 7367446. Reproduced exactly: **19 failed / 13 passed** in UTC before any change.
Current: **32/32 pass**, full suite **535 passed / 1 skipped** in all three timezones (UTC, America/Los_Angeles, America/New_York).

Legend: ✅ verified · ◐ partial · ⬜ open · ⛔ externally dependent

## Milestone 0 — baseline establishment
| requirement | status | evidence |
|---|---|---|
| inspect refs/ancestry, stack on PR #3 head | ✅ | work committed directly to devin/post-release-hardening (PR #3's branch — its head); PR #2 is contained in #3 |
| deployment receipt vs unverified | ✅ documented | production deployment of the opt-out regime IS real (deployed Dec 22 ~15:10 PT by operator instruction in the working session) — but per this assignment no production connection was used; marked "unknown" for audit purposes |
| old matrix items classified | ✅ | all round 1-3 items remain verified; fixtures adapted for the opt-out transition are documented in commit history |
| companion file added + baseline reproduced | ✅ | tests/test_fmcsa_dec23.py, 19F/13P reproduced exactly before changes |

## Milestone 1 — wrong/repeated outreach
| requirement | status | evidence |
|---|---|---|
| 1A canonical 11-status mapping everywhere | ✅ | discontinued/cancelled/unknown are independent fine statuses in allocation + execution + planner + inventory; other-bucket SQL excludes named statuses; 6 selection tests + 8 positive controls pass |
| 1A clear-all = zero intake, select-all, profiles | ✅ pre-existing | test_selection_profiles.py, test_authority_control.py |
| 1B one logical message safe across every entry point | ✅ | worker now honors the row's stored durable identity; broadcast retry dedupes (dec23 test); atomic evidence-guarded inserts + partial unique index |
| 1B REAL concurrency proofs (worker+worker, manual+worker) | ✅ | test_logical_identity_concurrency.py: the manual-vs-worker race initially FAILED — a real duplicate handoff reproduced, then fixed with atomic INSERT...SELECT...WHERE NOT EXISTS; 5 consecutive green runs; positive control pins the manual path working unraced |
| 1B no write transaction across network calls | ✅ pre-existing | attempt committed before handoff; acceptance closed independently |
| 1C lifetime bounce blanket removed | ✅ | shared/free providers fully exempt; custom domains 90-day evidence window; individual suppression untouched; dec23 shared-provider cases pass |
| 1C record-based hold release | ✅ | hold_deferrals table (hold key, original due date, audit trail); release restores only recorded deferrals; cleared-hold metadata excluded from active counts; old date-only fixture updated to record a real hold per the audit's own instruction |
| 1C consolidated daily_send_budget; zero accounts = zero capacity | ✅ | duplicate definition removed; all-disabled test passes; global-ceiling control passes |
| 1D acquisition loop instrumentation | ✅ | /api/acquisition-health: runs, last success, stuck detection, registry freshness, due-row age, retry schedule; behavioral test included |

## Milestone 2 — deliverability and communication policy
| requirement | status | evidence |
|---|---|---|
| 2.1 four separate decisions, opt-out as documented policy option | ◐ | the opt-out regime is operator-mandated (dec 22) and now documented as a distinct policy axis in the preview; AWS-provider-route restriction review is documentation-level, no enforcement change |
| 2.2 evidence vs eligibility counts separated | ✅ | permission_impact_preview + volume diagnostic: affirmative/withdrawn/unknown/policy-eligible as separate axes; zero grants = zero affirmative |
| 2.3 preflight per-route DNS/auth with honest states | ✅ (DKIM portion) | exact SES token CNAME targets required; wrong target = fail; unavailable selectors = unverified, never guessed-pass. broader per-route TLS/MAIL FROM inventory: ◐ open |
| 2.4 unsubscribe GET/HEAD safe, confirm page, RFC 8058 | ✅ pre-existing | round-2 implementation unchanged; tests green |
| 2.5 one sender-health view | ✅ | /api/sender-health: per-identity d7/d30 sends, bounce/complaint/unsubscribe rates (unsubs resolved through the suppression ledger), complaints/1k with gmail-0.1/0.3 states, throttle surface, domain aggregates, domain auth outcomes, honest gaps (delivery unknown without events); browser-verified analytics panel rendering per-sender rows |
| 2.6 seed-test framework | ◐ | schema + components exist; live testing disabled per boundaries; fixtures offline-only |
| 2.7 message preflight | ✅ | unexpanded placeholders/postal/unsubscribe/misleading-Re/broken links block or warn at handoff; preflight_blocked events; investigation documented: missing-postal is additionally enforced upstream by require_sender |

## Milestone 3 — defensive security (verification goals)
| requirement | status | evidence |
|---|---|---|
| role-mapped access, admin-only writes | ✅ pre-existing + re-verified | viewer 200-read/403-write probed on production earlier; test_auth_sessions.py |
| secrets in managed stores, no secrets in logs | ◐ | env-file based; token-free logging verified for unsubscribe tokens |
| safe rendering/parameterized queries/CSRF/cookies | ◐ | XSS sweep done in earlier rounds; CSRF posture unchanged (cookie SameSite) |
| audit history append-only | ◐ | outreach_events/ses_events append-only by convention |
| backup restore + rollback proof | ✅ pre-existing | migration/rollback evidence tests green |

## Milestone 4 — explainable volume and economics
| requirement | status | evidence |
|---|---|---|
| aligned calendar windows | ✅ | totals = daily series for 7/30/90; dec23 window tests pass |
| even-cohort medians | ✅ | 2+10 → 6 |
| campaign-matched denominators | ✅ | eligible_carriers filtered by campaign/time |
| contribution multiple vs net ROI separate | ✅ | distinct fields; legacy roi_ratio documented |
| scale benchmarks | ✅ pre-existing | planner benchmark at 100k/1M rows from round 1 |

## Milestone 5 — recruiting product slices
| slice | status | notes |
|---|---|---|
| 5A inbox/assignment/SLA | ◐ | inbox triage, drafts, SLA tracking exist; assignment round-robin partial |
| 5B segments/forms/experiments | ◐ | A/B stats exist; visual segment builder open |
| 5C workflow builder | ◐ | linear sequences exist; versioned visual builder open — large effort |
| 5D booking/pipeline | ◐ | pipeline stages exist; booking open |
| 5E company profile/datatruck | ◐ | CSV import boundary + profitability exist; fixture connector partial |

## Outstanding dependencies
- production deployment of this round: operator approval required
- DNS changes (DMARC for truckprovider.com): operator action
- live seed panel, datatruck live sync: external credentials — mock boundaries documented

## Fixture adaptations this round (documented, no assertions weakened)
1. test_review hold-clear fixture now records a real hold_deferrals row (audit instruction: "update the old date-only positive fixture to record a real hold")
2. suppression race fixture gained the sender account the corrected capacity contract requires
3. two suppression fixtures used the wrong base-url settings key (base_url vs public_base_url) — corrected; previously harmless because nothing verified unsubscribe end-to-end
