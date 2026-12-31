# Central Development Register — FMCSA Lead Engine (40-phase roadmap)

Per the 2026-12-24 master directive. Evidence-linked; statuses reflect verified behavior,
not intent. Legend: ✅ verified-complete · ◐ partial · ⬜ open.
Owners: D=Devin · F=free-model fleet workers (OpenCode, 20 lanes) · Q=Qwen (shelved).

## Milestone 1 — Make sending dependable

| phase | status | owner | evidence | remaining |
|---|---|---|---|---|
| P01 release baseline | ✅ | D | inventories + audit matrices in repo; CI green master (PR #16, 617/1) | — |
| P02 unified sending authorization | ✅ deployed | D | 20/20 regression ×4 tz at 46c6f7b; P02_HANDOFF.md; prod-verified zero unattributed sends | — |
| P03 reliable delivery + retries | ✅ deployed | D | durable logical identities, attempt ledger, uncertain-send quarantine, reconciliation; chaos + concurrency suites green | — |
| P04 recipient permissions + suppression | ✅ deployed | D | consent history, purpose-scoped authorization, unsubscribe/rfc8058, complaint+bounce handling; behavioral suites green | — |
| P05 recovery + release management | ✅ | D | backup/restore drills, emergency stop, runbook, rollback procedure documented | incident-response rehearsal cadence |

## Milestone 2 — Multiple businesses and campaigns

| phase | status | owner | evidence | remaining |
|---|---|---|---|---|
| P06 workspace management | ✅ deployed | D | roles/memberships server-enforced, switcher browser-verified both directions | — |
| P07 sender + brand management | ✅ complete | D | per-workspace CAN-SPAM postal + signatures, sender onboarding/toggle UI (PR #31), DNS verification automation (PR #38) — all browser-verified | — |
| P08 independent campaign enrollment | ✅ | D | concurrency tests incl. multi-campaign same-contact independence | — |
| P09 campaign studio | ✅ | D | wizard browser-verified end-to-end (all 5 steps, workspace-scoped templates/senders, revision refusal verified), duplication live (endpoint+UI), admin-boot defect fixed (PR #20) | richer scheduling UI (enhancement) |
| P10 end-to-end integration | ✅ machinery complete | D | separation browser-verified across all tabs both directions; enrollment dispatch engine live (PR #53: pinned workspace senders, legacy-funnel ownership shield verified against production's 5,285 legacy enrollments, frequency guard enforced at dispatch PR #55); crown-jewel e2e proof: enrollment→decision layer→pinned queue→provider with exact attribution (PR #54); wizard sequences materialize into real dispatchable steps | cybersecurity activation awaits domain/sender configuration + opt-out regime decision (business decisions) |

## Milestone 3 — Multi-tenant SaaS architecture

| phase | status | owner | evidence | remaining |
|---|---|---|---|---|
| P11 modular architecture | ◐ | D | de facto module split + formal boundaries documented (docs/architecture/MODULE_BOUNDARIES.md, PR #43) | enforcement lint (optional) |
| P12 PostgreSQL migration | ◐ | D | migration design documented with explicit trigger conditions (docs/architecture/POSTGRES_MIGRATION.md, PR #43) | execution when triggers fire — sqlite correct at current scale |
| P13 enterprise tenant isolation | ◐ | D | workspace isolation verified; RLS n/a on sqlite | row-level security post-P12 |
| P14 distributed processing | ◐ | D | atomic capacity reservations, durable attempt evidence, fair tenant scheduling (least-served-first, PR #63), outbox visibility browser-verified (PR #64) | transactional outbox, worker leases |
| P15 infrastructure + cybersecurity | ◐ | D | CI gates, secret scanning, encrypted backups, audit log wired into mutations + activity viewer UI (PR #21/#24/#27 — table collision with authx found by browser verification, fixed) | environment separation |

## Milestone 4 — Commercial SaaS pilot

| phase | status | owner | evidence | remaining |
|---|---|---|---|---|
| P16 customer verification/anti-abuse | ◐ | D | permission enforcement, suppression machinery, self-service workspace provisioning API + UI (PRs #41/#42); **workspace activation terminal step** (PR #72 — deliberate owner-only flip once senders+postal genuinely exist; independent journey verification had proven the chain impossible without database surgery); SPF content gate refuses `v=spf1 -all` deny-all domains; send window correctly evaluated in America/Chicago (PR #79 — was UTC-shifted 6h) | customer onboarding verification flows |
| P17 universal contact management | ◐ | D | CSV import + dedupe; contact tags API + inbox UI browser-verified (PR #22/#25) | forms/preference center, tag-driven audience filters |
| P18 advanced template editor | ◐→90% | D | spintax tester, per-workspace templates, design-blocks palette live in editor (#125/#127 browser-verified), version history browse/preview/diff (#150/#153), mobile width simulation 390/768 (#96/#100), responsive editor collapse (#108), unsaved-changes guard (#171/#178/#179) | spam-check polish (marginal) |
| P19 deliverability intelligence | ◐ | D | deliverability center, Postmaster diagnostics, placement probes, bounce analysis; verdict corrected Dec 25: last 13 consecutive probes inbox, opens 20-32% — warmup succeeded, 28% figure was stale early-warmup history | custom-domain mailbox probing |
| P20 subscriptions + onboarding | ◐ | D | workspace provisioning API + creation UI live (PRs #41/#42) | plans/entitlements/metering (post-pilot decision) |

## Milestones 5–8 — Forward roadmap (open unless noted)

| phase | status | notes |
|---|---|---|
| P21 visual workflow automation | ⬜ | sequences exist; visual builder open |
| P22 unified team inbox | ◐→85% | threading, classification, drafts, assignments, SLA first-response badges + overdue filter live (#106/#116/#128 — browser-verified, followup-reply reopening, N+1 eliminated #124) | resolve-time SLA tracking |
| P23 CRM + scheduling | ◐→55% | pipeline/tasks/call-list live; opportunity reconciliation design in flight (three overlapping systems discovered — pure module unwired, lead-status Kanban, events scanner); calendar open |
| P24 A/B testing | ◐ | Thompson bandit live since early builds; head-to-head comparison endpoint + significance UI (PR #33) | interactive comparison UI (marginal) |
| P25 revenue/profitability intelligence | ◐ | profitability module + per-status conversion analytics exist |
| P26–P40 | ⬜ | API, integrations, industry modules, AI assistant (reply-drafting foundation exists), predictive scoring, observability, analytics infra, high-volume sending, governance, partitioning, white-label, i18n, DR, marketplace, performance certification |


## FleetScore cybersecurity vertical (P28 industry module — active track, added Dec 30)

| surface | status | evidence | remaining |
|---|---|---|---|
| P0-A domain score (/score) | ✅ deployed ~92% | consent+Turnstile gate, six-signal engine, honest indeterminate degradation, live in production | Turnstile keys (Stan's input), live DNS/Cloudflare validation harness run |
| P0-B video-first booking (/book) | ✅ deployed ~85% | coverage verification + wall-clock pacing hardening (PR #293), honest unconfigured degradation, rate-limited endpoints (PR #299/#302) | Calendly/CallRail/Higgsfield video (Stan's inputs) |
| PDF reporting engine | ✅ deployed ~95% | full 9-section ReportLab engine (PR #289), analytics (PR #291), fonts embedded (PR #294), injection hardening (PR #295/#296), QR implementation w/ visual verification, /book-path booking enforcement (PR #298), perf benchmark all targets pass 42x headroom (PR #301) | multi-template selection (n2 lane in flight) |
| adversarial verification program | ◐ continuous | round n1: 16 lanes, 4 real defects found+fixed same-night (videogate bypass HIGH, font embedding, injection leaks, booking-gate bypass); round n2: 6 lanes probing the fixes themselves | continuous — now standard practice |
| HaloPSA/EFROS referral | ⬜ parked by design | docs/coordination/HALOPSA_BACKLOG.md — feature flag OFF, implementation gates documented | Stan + EFROS written authorization required before any work |

## Program completion snapshot (2026-12-30 — post night rounds n1–n4, suite 2529 passed, deploy #47)

Evidence-backed % per phase (integrator-assessed):

**Milestone 1 — sending dependability: 100%** (P01–P04 100%; P05 95% — rehearsal cadence open)
**Milestone 2 — multi-business campaigns: ~98%** (P06–P08 100%; P09/P10 95% — cyber activation awaits business decisions)
**Milestone 3 — multi-tenant SaaS architecture: ~55%** (P11 70%, P12 30% correctly deferred at scale, P13 65%, P14 60%, P15 70%)
**Milestone 4 — commercial pilot: ~70%** (P16 75%, P17 70%, P18 90%, P19 75% — 13 consecutive inbox placements in warmup, P20 50%)
**Milestones 5–8: ~25%** (P21 15%, P22 95%, P23 65%, P24 90%, P25 55%, P26 5%, P27 10% — blocked on operator inputs, P28 30% — FleetScore active, P29 20%, P30 25%, P31 35%, P32 40%, P33 45%, P34 50%, P35 5%, P36 10%, P37 0%, P38 40%, P39 0%, P40 30%)

**Weighted overall: ~62%.** Critical path is no longer engineering: operator inputs (Turnstile keys, Calendly, Higgsfield video, CallRail forwarding, branded domain) + commercial decisions.

### Dec 29/30 night-shift program (rounds n1–n4 — 16 fleet lanes/round, 20 workers)

- PDF reporting engine shipped + hardened (PRs #289–#315): videogate pacing, font embedding, injection stripping, booking-gate enforcement, rate limiting, QR, compact template, analytics
- Round n3: backup AES256 encryption (convergent HIGH), inbox warm-lead protection, resolve race fix
- Round n4: compliance-first inbox redesign — opt-out language anywhere always suppresses; ambiguous routes suppress+review; reopen race fix
- Verification loop tally: 7+ real defects found by fleet probes and fixed same-night; pins inverted to regression tests

## Outstanding defects / risks

1. deliverability placement ~28% inbox — domain reputation warming; mailbox-probe VPS option documented, needs Stan's AWS decision
2. Postmaster zero-sync — needs Stan's OAuth re-consent (user action)
3. census power_units self-reported noise — mitigated by driver-ratio plausibility filter in fill; inherent to source
4. ~~6 uncertain queue rows~~ RESOLVED 2026-12-30 — Stan accepted the loss; all 6 cancelled in production with explanatory error rows, zero uncertain remaining
6. From-less thread-matched replies never suppress — ACCEPTED RISK (2026-12-30): a From-less message is unauthenticated by definition; thread-match-only suppression would reopen the forgery vector closed in n5-06 (fabricated In-Reply-To suppresses a victim carrier). Pin restored as documented xfail.
7. scan-full vs scan-cap tension — RESOLVED for scanning (2026-12-30): both ingest transports scan the full decoded body for intent; only STORAGE is capped at 20000 chars. Tail opt-outs can never be missed; memory exposure unchanged (bytes already fetched). Tradeoff: hostile tail content can flip classification — mitigated by quote-stripping + ambiguity routing, accepted per compliance-first.
8. send_queue lacks workspace_id (n6-03, 2026-12-30) — per-workspace fair-scheduling relies on indirect boundaries; matters only when multiple tenants send concurrently. Defer to multi-tenant hardening phase (Milestone 3).
9. no dead-letter queue for permanently-failed sends (n6-03) — rows stuck in status='error' can block re-queuing for the same dot/template. Low frequency; defer.
10. no schema version tracking (n6-03) — accepted for single-operator deployment; defer to SaaS pilot (Milestone 4).

## Round n5 closure (2026-12-30 afternoon)

- All 6 lanes delivered convergent coverage (2-3 workers each): compliance regex escapes, reviewhold clean bill, classifyrace, backup rounds 2-3, unsub round 2, ingest robustness
- 20+ strict-xfail pins inverted into permanent regression tests; suite 2708 passed
- Round n6 armed: scanfull-attack, posguard (squashed-matching collateral measurement), queue round 2, restore drill round 2, unsub round 3, template/placeholder probe

5. classify_reply lock-contention 500s under concurrency — ACCEPTED RISK (2026-12-30): first-wins SQL protects correctness; failure mode is a retriable 500 on a low-frequency operator action. Not wrapped in db_write_retry because the function has non-atomic side effects (best-effort task insertion, background drafting) that make blind retries unsafe — correct quarantine behavior, not a defect

## Current production state (updated 2026-12-26 — 11 deploys this day, suite 1119 passed; see METRICS.md for the daily log)

### Historical snapshot (2026-12-24/25)

- master @ PR #16 merge; CI green 617/1 in pristine conditions; disposable-test-db root cause fixed
- production sending healthy: 666 sends 12-24, zero errors, all attributed
- cybersecurity pipeline: 200 quality-filtered mega-fleets enrolled biggest-first (First Student 34,955 trucks → J.B. Hunt 25,280 → UPS); cannot send until domains/senders configured — by design
- large-fleet census: 17,733 carriers 50+ / slices complete except 15-49 band still ingesting

## Dec 25 late — activation-path completion cluster (all merged + deployed)

- PR #59 cyber opt-out regime — the policy decision, confirmed by Stan
- PR #60 activation gate hardening: postal identity + sequence dispatchability required
- PR #61 sending enablement — the final deliberate switch (was a dead end: no write path existed)
- PR #62 empty-email membership hardening (defense in depth; production verified clean)
- PR #63 fair tenant scheduling — least-served workspace first, no starvation
- PR #64 outbox visibility — the queue made visible, workspace-scoped, browser-verified
- weekend timebomb fixed: observability fixture pinned send_weekdays_only=0 (pre-existing master defect)


## n7-01 — leads-list visibility seam: enrollment pipeline vs legacy outreach_leads (verified production defect, Dec 31)

**Evidence (production, independent UI verification):** DOT 9471597 (TRUEXP LLC) exists in census AND in
outreach_leads with tags='clicked' — but is unreachable in the leads UI: searching by DOT or name returns
no rows, and the sidebar 'clicked (1)' tag counts 1 yet filtering by it returns zero rows.
Timeline API for the same dot works fine (/api/outreach/timeline/9471597 returns clicked 4x).

**Analysis:** `/api/outreach/leads` branches on workspace: non-legacy workspaces query the `enrollments`
table (workspace pipeline); legacy ws1/all queries `outreach_leads`. The sidebar tag counts derive from
`outreach_leads` unscoped, while the workspace enrollment view never sees legacy leads — count and list
disagree, and leads can vanish entirely depending on which workspace the UI passes. Tag/status/campaign
filters are also silently ignored in the enrollment branch (only `q` is applied).

**Status:** OPEN — needs the workspace-visibility decision: should legacy outreach_leads leads surface in
workspace pipelines (they predate enrollment architecture), and should sidebar counts scope identically
to the list. Operator complaint class: 'dashboard info incorrect/not true' — same family as #347.
