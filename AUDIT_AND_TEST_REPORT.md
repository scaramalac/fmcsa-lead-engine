# Audit and Test Report — FMCSA Lead Engine

Date: 2026-12-06 · Scope: full adversarial audit spec (Phases 0-8) executed against the real codebase, real router, real database engines. Staging + read-only production probes. No real recipient ever contacted.

## Executive Summary

- **170 automated tests passing** (1 skipped), including **32 new adversarial tests** written for this audit (`tests/test_adversarial.py`), all executed — none marked pass without execution.
- **1 new vulnerability-class finding confirmed and fixed this round**: bot/scanner clicks were counted as human engagement (click tracking had no bot filtering while open tracking did), inflating lead scores by up to +30 and polluting the warm-lead hotlist. Fixed, deployed, migration verified live.
- **No critical or high findings.** The attack surface this class of SaaS usually fails on (template injection, open redirects, webhook forgery, header injection, cross-user access) is verified closed with executable evidence.
- Architecture note: this is a **single-tenant, single-user** system. The multi-tenancy/BOLA/RBAC phases of the spec are mostly not applicable; the external-attacker surface they imply (unauthenticated access, prospect-attacks-operator via inbound email) was tested instead and is documented below.

## Architecture & Attack Surface Map (Phase 0)

- FastAPI + SQLite (two databases: `fmcsa_leads.db` 1.3GB lead universe, `outreach.db` campaign state), uvicorn under systemd on a single Lightsail host.
- Auth: Google OAuth → signed cookie (`fmcsa_google`) → **global middleware** (`public_access_guard`) protecting every route except an explicit public allowlist (`/health`, `/api/ses/events` webhook, `/api/track/open/*`, `/api/click/*`, `/api/unsub/*`, `/auth/*`, POST `/api/inbound-leads`). Sessions server-side with `revoked`/`expires_at`.
- Sending: SES (25 mailboxes across 5 domains) + 1 SMTP account; single-threaded queue worker inside the web process; atomic `UPDATE ... WHERE status='pending' RETURNING` claim; central suppression re-check at send time.
- Templates: custom `{{merge}}` substitution (single-pass `re.sub` — no eval engine) + spintax `{a|b}` random selection.
- Public endpoints: tracking pixel, click redirect, unsubscribe (GET confirm + POST one-click RFC 8058), SES/SNS webhook (token + SNS signature + dedupe), inbound lead form.
- Integrations: AWS SES/SQS/SNS, Google OAuth, Google Postmaster API, Anthropic (reply classification), SNS SMS alerts.

## Findings Table

| ID | Severity | Category | Status | Evidence |
|---|---|---|---|---|
| A-1 | **Medium** | Bot filtering gap — click tracking counted scanner clicks as human, inflating lead scores (+30) and analytics | **FIXED + DEPLOYED** this round: `bot_click` column, UA + <90s timing rules, scoring/warm-leads/analytics all exclude bot clicks, human click permanently clears flag | `tests/test_adversarial.py::test_track_click_has_bot_filtering`, `test_scoring_excludes_bot_clicks` |
| A-2 | Low | SMTP-timeout retry duplication: if SES accepts a message but the response is lost, the requeued send can duplicate. Inherent to email; industry-accepted. Window is seconds; no schema fix eliminates it | Documented — residual risk, accepted | code review of `process_send_queue` send/record ordering |
| A-3 | Info | Negative `delay_days` on a funnel step schedules in the past = sends immediately (same as 0). No crash/loop | Accepted — documented behavior | `app/outreach.py` step scheduling |
| A-4 | Info | Plus-addressing (`user+tag@`) not normalized in suppression matching. Not exploitable in practice: recipients come from FMCSA data, we never send to plus-tagged variants | Accepted | `recipient_is_suppressed` review |

## Verified-closed attack surface (all executed, with evidence)

| Spec item | Result | Evidence |
|---|---|---|
| SSTI in templates/subjects | **PASS** — single-pass substitution, probes render literally, never evaluated | `test_ssti_in_template_body_renders_literally` |
| Double evaluation via lead fields | **PASS** — `{{company_officer}}` inside a company name is NOT re-expanded | `test_double_evaluation_via_lead_fields` (+ nested probe) |
| Stored XSS in reply viewer | **PASS** — all reply/thread rendering goes through `esc()` HTML escaping into `<pre>`/text contexts | source review `static/app.js` (thread rendering), prior round-2 live probe |
| CRLF/header injection | **PASS** — Python email lib rejects newline headers with ValueError; verified end-to-end through `send_email` | `test_crlf_subject_rejected_by_email_lib`, `test_send_email_rejects_crlf_subject` |
| Tracking token forgery/enumeration | **PASS** — `secrets.token_urlsafe(18)`, forged token matches nothing; live probe `/api/track/open/forgedtoken123.gif` no-ops | `test_track_open_forged_token_noop` + live curl evidence |
| Open redirect on click tracking | **PASS** — host allowlist + https-only + base64 binding; live probe with `https://evil.com` redirected to safe default | `test_click_redirect_integration` (5 evil variants) + live curl |
| Unsubscribe abuse | **PASS** — GET shows confirm form (scanner prefetch can't auto-unsub), POST performs; forged token no-ops; token binds exactly one recipient | `unsubscribe_get/post` review + round-5 matrix |
| Webhook forgery/replay | **PASS** — token gate + SNS signature verification + `sns_dedupe` replay protection; live forged posts → 401 | live curl evidence + `test_ses_webhook_requires_token_and_signature`, `test_sns_signature_verification_rejects_forged` |
| Unauthenticated access | **PASS** — global middleware; live probes: 7 sensitive endpoints incl. exports, settings, audit log, sender-accounts POST → all 401 | live curl evidence this round |
| Mass assignment | **PASS** — all 108 payload accesses use explicit field picks/allowlists; no splat sinks exist (round 6) | round-6 grep-verified audit |
| CSV formula injection | **PASS** — `= + - @ \t \r` prefixes escaped with leading quote in exports | `test_csv_export_escapes_formula_prefixes` + round-6 behavioral |
| FTS/search injection | **PASS** — FTS5 query builder strips all non-alphanumerics; syntax injection impossible | `test_fts_query_text_sanitizes` |
| OAuth state/CSRF | **PASS** — random 24-byte state, cookie-bound, verified on both login and Postmaster callbacks | `test_oauth_state_is_random_and_bound` |
| Password encryption at rest | **PASS** — Fernet-encrypted (`fernet:gAAAA...` verified in production db), never serialized by API | live db evidence + `test_passwords_encrypted_at_rest_in_api` |
| Session lifecycle | **PASS** — server-side sessions with revocation + expiry; middleware re-validates every request | `app/google_auth.py` review + round-2 tests |
| Double-send / worker races | **PASS** — atomic claim proven exactly-once under genuine 3-thread racing; cap race fixed in round 5 (exactly 10/10 after fix) | round-5 T2 concurrency evidence |
| Suppression race at send time | **PASS** — central fail-closed re-check after claim, before dispatch | round-5 T1 matrix (8 opt-out paths × all send paths) |
| Reply stops funnel | **PASS** — inbound reply cancels all pending queue rows for the lead | `app/ses.py` line 1589 + round-5 behavioral |
| RFC 8058 one-click unsubscribe | **PASS** — `List-Unsubscribe` + `List-Unsubscribe-Post` headers + POST endpoint | `test_list_unsubscribe_headers_present` |
| Bounce/complaint circuit breakers | **PASS** — rolling 7d breakers (3% bounce / 0.08% complaint), per-domain + per-status auto-pause | round-4/5 evidence |
| Warmup/engagement isolation | **PASS** — warmup counters isolated from analytics; engagement tags derive only from human-filtered events | scoring queries reviewed |
| Inbound form abuse | **PASS** — field length caps, honeypot, global body-size guard, rate limits verified round 6 | `test_inbound_lead_field_length_caps`, `test_inbound_honeypot_exists` |
| SSRF | **PASS** — no user-controlled outbound URL fetching exists anywhere in the codebase (all integrations hit fixed endpoints) | round-6 full-codebase review |
| ReDoS / SQLi | **PASS** — no user-input regex evaluation; all SQL parameterized | rounds 2/6 |
| Workflow loops | **N/A by design** — funnels are linear step/delay sequences with no trigger engine; cycles are structurally impossible; reply/bounce/negative detection halts sequences | design review |

## Test Coverage Matrix (spec phase → evidence)

| Phase | Coverage |
|---|---|
| 1 Auth/RBAC/OAuth | N/A single-tenant + verified: unauth matrix (live), OAuth state, session lifecycle, password encryption |
| 2 SSTI/XSS/CRLF | `test_adversarial.py` — 8 tests, all pass |
| 3 Tracking/crypto/redirects | `test_adversarial.py` — 7 tests + 4 live production probes |
| 4 Sending engine/races/deliverability | Round-5 T1/T2 concurrency proofs + `test_adversarial.py` normalization/compliance tests |
| 5 Automation engine | Design N/A (no trigger loops possible) + reply-stops-funnel behavioral proof |
| 6 Webhooks/SSRF/CSV/injection | `test_adversarial.py` — 8 tests + live webhook forgery probes |
| 7 Forms/quotas/abuse | Field caps/honeypot tests + round-6 rate-limit verification + daily-cap race proof |
| 8 Suite execution | 170 passed, 1 skipped |

## Remediation roadmap

- **P0**: nothing open.
- **P1**: nothing open.
- **P2 hardening (optional)**: strict pydantic schemas on mutating endpoints (verified non-exploitable — cosmetic); plus-address normalization in suppression; sustained-load test with agreed thresholds; full axe accessibility scan.

## Regression plan

`python3 -m pytest tests/` — 170 tests run in ~3s. Run before every deploy; the adversarial suite is permanent and executes in CI-equivalent locally. Bot-click filtering has dedicated regression tests that fail if the filtering is ever removed.


## Follow-up verification (8 stack-specific edge cases, 2026-12-06)

21 additional regression tests in `tests/test_adversarial.py` — suite now 191 passed / 1 skipped.

| # | Item | Verdict |
|---|---|---|
| 1 | SNS webhook SSRF/signature | **PASS** — `SigningCertURL` host validated with exact regex `^sns\.[a-z0-9-]+\.amazonaws\.com$` + https BEFORE any HTTP fetch; exact `TopicArn` match; 1h freshness; fail-closed on any exception. Regression: `test_sns_cert_url_validated_before_fetch`, `test_sns_host_regex_rejects_evil_variants`, `test_sns_topic_arn_checked` |
| 2 | Anthropic classifier | **PASS + 1 hardening deployed** — input truncated to 1500 chars (token-bomb safe); injection analysis: a prospect controls only their own lead record and can write positive text without injection, so downstream effects are inherently bounded (label semantics only, at most one SMS). Hardening found: label validation was loose `startswith` — `positivegarbage` would validate. Now word-boundary anchored regex; `positivepositive`/`ooox` reject. Deployed. |
| 3 | Bot-click `<90s` heuristic | **Documented trade-off** — a genuine fast mobile click within 90s of send is misflagged as bot, but direction is conservative (undercounts engagement, never inflates) and any later human interaction permanently clears the flag. Scanner `HEAD` prefetch cannot register clicks at all: GET routes return 405 to HEAD (verified with executable test). |
| 4 | Click redirect allowlist | **PASS** — `@`-userinfo tricks, `evil-truck-provider.com` prefix spoof, `.evil.com` suffix, backslash variants, whitespace/control-char prefixes all forced to safe default. 5 new regression tests. |
| 5 | Reply-viewer XSS | **PASS** — automated tests verify `esc()` covers every reply field insertion in thread/inbox rendering; attachments forced to `Content-Disposition: attachment` (no inline SVG/HTML execution). |
| 6 | Middleware/file exposure | **PASS** — live probes against production: `/./`, `//`, trailing-slash and `../` variants of protected paths all returned 401/redirect-to-login, never content. No static mount exposes `data/`, `.env`, or either SQLite file. |
| 7 | SQLite/worker safety | **PASS + 1 hardening deployed** — WAL + `busy_timeout=15000` on outreach db (pre-existing); `busy_timeout` added to leads-db connections (deployed); heavy FTS queries run in sync `def` routes (threadpool), never in `async def` (event loop); systemd unit has no `--workers` flag — exactly 1 uvicorn process verified live. |
| 8 | Inbound SMS abuse + skip | **PASS** — inbound form: 5 submissions/hour/IP cap + honeypot + dedupe (repeat submissions UPDATE the existing row and return BEFORE `send_notification`, so re-posts never re-alert). The `1 skipped` test is `test_regressions.py` template-compliance check requiring the production DB — runs on the server, skips locally by design (environment-dependent, not a failure). |
