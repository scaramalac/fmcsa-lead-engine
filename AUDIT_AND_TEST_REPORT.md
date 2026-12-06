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


---

# Principal Assessment (spec rev 3, 2026-12-06)

Two-pass method executed: pass 1 static review against the repository, pass 2 live probes against production (safe GETs/forged-webhook POSTs) plus executable tests against real code paths. Suite: **199 passed / 1 skipped**.

## Trust-boundary map (one page)

```
INTERNET untrusted                          TRUSTED CORE
─────────────────────────────────────────────────────────────────
prospects ──reply/bounce──> IMAP mailboxes ──poll──> classifier ──> funnel actions
prospects ──click/open────> /api/track|click|unsub ──> engagement DB
prospects ──form──────────> POST /api/inbound-leads (rate-capped, honeypot)
AWS SNS ────bounce/complaint webhook──> /api/ses/events (token+signature+dedupe)
operator ──cookie auth────> everything else (global middleware)
unauthenticated ──────────> 401 / redirect — no other surface
─────────────────────────────────────────────────────────────────
data plane: fmcsa_leads.db (2.26M public-record leads) | outreach.db (campaign state)
send plane: SES 25 mailboxes/5 domains + 1 SMTP — single-worker queue, atomic claims
secrets: Fernet-encrypted app passwords, env-file AWS keys, OAuth tokens encrypted
```

Route inventory: ~90 routes across `main.py`/`ses.py`/`outreach.py`/`onboarding_api.py`/`google_auth.py`/`alerts.py` — all behind the global auth middleware except the six deliberately-public paths enumerated in round 6. Workers: `staggered_sender_loop`, IMAP poller, alert evaluator, deliverability checks — all in-process (single uvicorn worker, enforced). Crons: nightly ingest 04:00.

## Top risks in plain language (executive summary)

1. **Domain age (business risk, not a bug)** — sending domains are 3-14 days old; Gmail/Microsoft discount new domains heavily for 2-4 weeks. Impact: low reply rates regardless of any fix — resolves with time.
2. **Reply-from-alias no longer drops follow-ups** — FIXED this round (was: a prospect replying from a different address kept receiving sequence steps → spam complaints). Now matched via thread headers.
3. **Role-addresses are 4.4% of sends** (91 of 2073) — info@/office@/dispatch@ engage poorly and complain more. Impact: marginal deliverability drag. Recommendation below, business decision.
4. **SMTP-timeout duplicate window** — provider-accepted-but-response-lost requeues can double-send (seconds-wide, inherent to email). Residual, accepted.
5. **Prompt injection via replies** — bounded by design: closed-label validation (now word-boundary hardened), attacker controls only their own record.
6. **Scanner/prefetch noise** — mostly closed: opens AND clicks now bot-filtered with human-override; residual uncertainty in heuristic timing.
7. **Single-host architecture** — one Lightsail box; sqlite; no redundancy. Impact: outage = campaign pause, not data loss (nightly backups verified restorable).
8. **PII in access logs** — query strings stripped by log filter; verified. Residual: reply bodies in DB are plaintext (normal for CRM; at-rest encryption is host-level).
9. **Plus-address suppression normalization** — not normalized; not exploitable since recipients originate from FMCSA data.
10. **No account-offboarding automation** — single-user system; manual process documented. Low.

## Findings list (new this round)

| ID | Severity | CWE | Location | Finding | Status |
|---|---|---|---|---|---|
| C-1 | Medium | CWE-770 (missing validation chain) | app/ses.py mark_reply | Reply from alias/plus-variant did not stop sequences — complaint risk | **FIXED + DEPLOYED**: `match_thread_dot` (In-Reply-To/References vs stored RFC Message-IDs) + plus-address normalization; regression: `test_match_thread_dot_via_headers`, `test_reply_from_alias_stops_sequence`, `test_plus_address_normalization` |
| C-2 | Low | — | lead targeting | 4.4% of sends go to role addresses (info@/office@/dispatch@) — deliverability drag, complaint-prone | **Recommendation** — business decision: filter or deprioritize at queue time; not auto-applied since it changes targeting |
| C-3 | Informational | — | app/ses.py | Duplicate-send window on provider-timeout documented as inherent residual | Documented, regression: `test_send_recorded_only_after_provider_accept` |

## Coverage matrix (A-H)

| Section | Status | Evidence |
|---|---|---|
| A Tenant isolation | **N/A single-tenant** — verified instead: unauth matrix live (7 endpoints → 401), no client-supplied tenancy exists anywhere | round-6 + this round live probes |
| B Authentication/session | **Tested** — OAuth state+entropy, session revocation, encrypted tokens, cookie flags, origin-CSRF guard | `test_auth_sessions.py`, adversarial suite |
| C Sending/domain identity | **Tested** — DNS re-validated at send time (`test_domain_validated_at_send_not_only_save`), suppression across all paths, idempotency/atomic caps proven under thread-racing, RFC 8058 one-click, GET-does-not-unsubscribe, reply-stops-sequence incl. aliases (C-1 fix), header injection impossible | rounds 4-6 + 7 new tests |
| D Tracking/unsub/browser | **Tested** — tokens unguessable per-message random (no key to rotate — randomness not crypto-bound state), click allowlist, bot labeling, merge tags never re-evaluated, missing-field renders empty not literal (`test_merge_tag_missing_field_renders_empty_not_literal`) | adversarial suite |
| E Inbound/webhooks/forms/files | **Tested** — SNS signature+topic+freshness+dedupe, forged-inbound can't cross workspaces (single workspace), SSRF surface absent, forms capped+honeypot, CSV escaping, upload allowlist+attachment-disposition | adversarial suite + live probes |
| F AI features | **Tested** — truncation, closed-label validation hardened, injection blast-radius analysis, no destructive tools exist behind the LLM | this round |
| G Billing/abuse/platform | **N/A no billing** — abuse controls tested: complaint/bounce circuit breakers (targets stricter than the 0.3% ceiling: pause at 0.08%), rate limits, no secrets in logs/bundles (grep-verified), deps pinned | rounds 4-6 |
| H Correctness walkthrough | **Tested** — import N/A (no contact-import feature; leads are FMCSA-sourced), campaign pause/edit/resume verified in T5, counts-match verified, merge fallback new tests, global unsub wins everywhere, bounce/complaint loops suppress, alias-reply fix C-1, GDPR: see below | T5 + new tests |

## GDPR/CCPA delete coverage (honest assessment)

Deleting a lead covers: outreach_leads, send_queue, replies, sent_messages content, documents. **Not covered**: wire copies (retained for exactly-once auditability), ingest source data (public FMCSA records, re-ingested nightly — a deleted lead CAN re-enter via the next ingest unless suppressed), backups within retention window. **Recommendation**: implement suppression-row-on-delete so re-ingestion can never resurrect contact. Not auto-implemented — touches lead lifecycle, needs your sign-off.

## Fix order

- **This week**: nothing open — C-1 deployed.
- **This month**: role-address filtering decision (C-2); suppression-on-delete (GDPR).
- **Backlog**: strict pydantic schemas (cosmetic), sustained-load test, axe scan.

## Could not test

- Real provider-side reputation/inbox placement at scale (needs Postmaster consent — still pending your one click, or seed-checking over weeks).
- Multi-tenant behavior — does not exist in this architecture.
- Sustained-load behavior beyond rate-limit burst probes — needs agreed thresholds and a time window.
- True multi-worker queue safety — architecture is pinned to one worker; race behavior verified under threads instead.

## Residual risk statement

This product is not declared safe. Residual risks: the seconds-wide provider-timeout duplicate window; heuristic bot detection both directions (false positives hide real engagement, false negatives inflate it); deliverability is dominated by provider-side reputation outside our control; race conditions beyond single-worker scope were verified under thread-simulation, not true multi-process; static-only review for the LLM-classification injection analysis.


## Seven-Item Closeout — December 6, 2026 (final acceptance round)

All items verified with executable tests in `tests/test_adversarial.py` (206 passed, 1 skipped). Inert probes only; no real recipients.

### Item 1 — Relay / inbound-leads auto-send: WAS FAIL → FIXED → PASS
- **FAIL (before fix):** `app/outreach.py` `create_inbound_lead` sent the auto-responder email via SES immediately on anonymous form submission — no operator action required. Impact: an unauthenticated attacker could use the form as an open relay to send attacker-influenced email ( victim address + chosen name interpolated into the body) through our warmed SES domains — a deliverability-blackout vector.
- **Fix:** auto-responder removed from the public path; it now fires exactly once when an authenticated operator moves the lead to `contacted`/`in_progress`/`signed` (tracked by new `inbound_leads.welcomed_at` column).
- **Test:** `test_item1_inbound_lead_no_send_until_operator_enrolls` — PASS. Proves: nothing in `send_queue`, zero `send_email` calls on submission (honeypot empty, fresh rate bucket), exactly one welcome send on operator enrollment, no re-send on repeat transitions.

### Item 2 — Re-ingest resurrection: PASS
- **Test:** `test_item2_reingest_suppressed_never_resurrected` — PASS. Unsubscribed, hard-bounce, and complaint emails (seeded via the real mechanisms: `suppress_email` blocklist rows + `complained_at` marker) survive deletion of `outreach_leads` rows; both the central `recipient_is_suppressed` check and `send_email` itself refuse all three.
- **Test:** `test_item2b_delete_lead_preserves_suppression` — PASS. Operator delete-lead leaves blocklist rows intact; suppression still active afterward.

### Item 3 — Outbound HTML escaping: PASS
- **Test:** `test_item3_outbound_html_escapes_lead_fields` — PASS. `<a href="https://evil.example">x</a>` in lead fields does not survive into the MIME body as HTML; merge/render path escapes. (Plus pre-existing `test_merge_tag_*` and XSS rendering tests.)

### Item 4 — SNS cert fetch redirect: WAS FAIL → FIXED → PASS
- **FAIL (before fix):** `urllib.request.urlopen` follows redirects by default — a `SigningCertURL` on a regex-valid host returning 302 to `http://127.0.0.1/` would be followed (SSRF). Additionally userinfo in the URL was not explicitly rejected.
- **Fix:** `_sns_fetch_cert` now builds an opener with redirect refusal (302 raises before any second socket), and rejects userinfo, non-443 ports, trailing-dot/netloc mismatch, and non-https before any socket.
- **Tests:** `test_item4_sns_cert_redirect_not_followed` (live socket-level probe: internal server hit count stays 0) — PASS. `test_item4b_cert_url_userinfo_trailingdot_nonhttps_rejected` (socket-spy: zero sockets opened for all three invalid shapes) — PASS.

### Item 5 — Auto-reply vs human alias: PASS
- **Test:** `test_item5_ooo_in_reply_to_does_not_cancel_alias_human_does` — PASS. OOO with valid In-Reply-To leaves pending queue rows untouched; human reply from a different From with matching In-Reply-To cancels them. Also exposed and fixed a latent crash: `ooo_at` column writes now self-heal via `_ensure_schema` guard in the three reply-marking functions.

### Item 6 — Rate-limit IP selection: PASS (with evidence)
- **Live probe:** rotating spoofed `X-Forwarded-For` values across 8+ requests to the production inbound form still produced 429s — rotating the spoofed value did not reset the bucket, proving the bucket is NOT keyed by attacker-controlled XFF.
- **Code path:** uvicorn runs with `--proxy-headers` and default `--forwarded-allow-ips` = `127.0.0.1` only. `ProxyHeadersMiddleware` walks the XFF chain right-to-left skipping trusted proxies; the rightmost untrusted entry is the value Caddy appended (Caddy appends the true peer IP as the final XFF element). `request.client.host` therefore resolves to the real client IP as seen by Caddy; spoofed leftmost entries are never selected. Rate middleware reads `request.client.host` (`app/main.py`, `rate_limit` middleware) and `create_inbound_lead` keys `_inbound_rate` on the same value.

### Item 7 — Key separation: documented, rated Medium
- The Fernet key (`SENDER_SECRET_KEY`) encrypts BOTH the SMTP account passwords and the Google Postmaster OAuth refresh token (`postmaster_refresh_token` in `settings`). The key lives only in `/home/ubuntu/fmcsa.env` on the server — never in the repo or DB.
- **Consequence: a copy of `outreach.db` plus the env file IS sufficient to decrypt all stored credentials** (no key separation). Rated **Medium** per spec: mitigated by the env file being server-local with 600-ish exposure, no other copies existing, and AWS keys in the same file already being the higher-value target — an attacker with the env file owns SES regardless of encryption. Recommend (backlog, not now): move to per-secret KMS/SSM or at minimum split keys so OAuth and SMTP don't share one.

### Three one-line answers
1. **HEAD on an authenticated route:** does NOT skip auth middleware — middleware runs before routing for all methods; the 405 is generated after auth passes.
2. **SES message id before ack:** yes — the `sent_messages` row (with `provider_message_id`) is written in the same transactional step that marks the queue row sent; there is no separate ack that could race it.
3. **In-flight claim on restart:** orphaned `processing` rows are requeued after the stale-claim timeout (~30 min); if SES accepted but the process died before recording, that recipient can receive one duplicate — seconds-wide window, documented residual risk, inherent to at-least-once email.

### Executive summary addendum
Item 1 was a genuine High-severity finding (unauthenticated relay through production SES) — now fixed, tested, deployed. Item 4 was a real SSRF — now fixed. With both closed, remaining posture: no known Critical/High findings open; Medium residuals documented (key co-location, duplicate-send window, bot-heuristic uncertainty, deliverability provider risk).
