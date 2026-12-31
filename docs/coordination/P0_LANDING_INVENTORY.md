# P0 Landing Redesign — Inventory & Implementation Map (2026-12-30)

Per spec section 2. Commit reviewed: master @ post-#340.

## Existing functionality (verified)

- `/score` single-purpose page: domain input → consent → server-validated Turnstile →
  six-policy assessment (DMARC/SPF/DNSSEC/MTA-STS/TLS-RPT/CAA) → score + evidence +
  browser-built quick PDF + server-built ReportLab pro PDF (token-bound, short-lived)
- `/book` booking flow: prequalification video gate (server-verified playback coverage),
  slot selection UI — **submission intentionally disabled (503)** pending Calendly
  credentials + operator review
- Strict CSP (no inline anything), exact-host enforcement, origin validation, rate
  limiting, pseudonymous receipts, no marketing subscription from assessments
- Workspace admin: PDF report settings panel, assessment analytics counters

## Missing functionality (spec gap analysis)

| gap | spec section | lane |
|---|---|---|
| Premium single-page structure A-M | 5 | DONE in PR #341 (pending Stan review) |
| Financial impact calculator | 5D | DONE in PR #341 |
| 3 hero variants + experimentation framework | 5B/9 | lane P0-EXP |
| Video management + playback + qualification media | 5C/5I | lane P0-VIDEO — BLOCKED on Stan's assets |
| Calendly scheduling integration (submission 503) | 6 | lane P0-BOOK — implementable now vs test double; live activation BLOCKED on credentials |
| Funnel event tracking + attribution + dashboard | 7/9 | lane P0-ANALYTICS |
| CRM/HaloPSA optional foundation | 7 | lane P0-CRM (feature-flagged off) |
| Partner commission/revenue reporting model | 8 | lane P0-CRM (inactive until agreement) |
| Testimonial management admin | 5H | lane P0-CMS — fallback mode active meanwhile |
| Content management (draft/preview/publish/versions) | 12 | lane P0-CMS |
| Conversion research report (15+ examples) | 3 | lane P0-RESEARCH — fleet |
| Hero copy variants B/C polish + claim verification | 5B/5E | lane P0-COPY — fleet |
| Performance: CWV/Lighthouse measurement + optimization | 10 | lane P0-PERF |
| Cross-browser/viewport screenshot matrix + journey recording | 14 | lane P0-QA — testing agent |
| Security regression verification | 11 | lane P0-QA — fleet probe |

## Technical debt / friction noted

- booking.py submission disabled by design; provider abstraction exists but no concrete
  Calendly client
- No event/analytics schema for funnel steps beyond assessment counters
- No content-records system — copy is in static HTML (CMS is a new subsystem)
- Video assets, headshot, testimonials, Calendly credentials, Turnstile production keys,
  landing domain — all external dependencies on Stan

## Broken customer journeys

- Booking completion dead-ends at 503 (by design, but a real funnel break) — highest
  priority after the redesign lands
- Recruiting landing (landing/index.html) untouched and must stay untouched

## Security/privacy constraints (unchanged, regression-pinned)

- No assessment data in URLs/logs/pixels; anonymous vs identified separation;
  explicit share consent; no auto-subscription; CSP narrow updates only (media-src
  'self' needed ONLY when video assets actually ship)
