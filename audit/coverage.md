# Coverage Matrix — master audit (framework mapping)

Status legend: PASS (executed, evidence) / FAIL / N/A (component does not exist) / NOT TESTED / THEORETICAL

Module statuses below map the six completed audit rounds + seven-item closeout onto the §7 module framework. Exact per-test-ID rows pending the truncated §7 test definitions — every module will be expanded to per-ID rows when the full library arrives.

| Module | Preliminary status | Evidence pointer |
|---|---|---|
| TEN (tenancy) | N/A — single-tenant architecture, verified by inventory; external-attacker equivalents PASS (7 endpoints probed unauthenticated → 401, round 6) | AUDIT_AND_TEST_REPORT.md round 6 |
| SEND (sending identity) | Partially covered: domain re-validation at send time PASS; header injection PASS; suppression at send time PASS; idempotency/stale-claim PASS; warmup caps PASS | test_adversarial.py (multiple) |
| AUTH (authn/session) | Covered rounds 2-6: session lifecycle PASS, cookie flags PASS, OAuth state PASS, no-MFA N/A (single-user, documented) | AUDIT_AND_TEST_REPORT.md |
| INJ (injection) | PASS: SQL injection (round 2), template double-evaluation PASS, XSS rendering PASS, CSV formula PASS | test_adversarial.py |
| SSRF | PASS after closeout: SNS cert no-redirect + userinfo/trailing-dot rejection (item 4); click redirect allowlist PASS | item4 tests |
| TRK (tracking) | PASS: token unguessability, bot-open/bot-click filtering, HEAD 405, scanner UAs | rounds 5-6 + closeout |
| API | PASS: mass assignment impossible by construction (108 read sites audited), unknown-field tolerance documented | round 6 |
| FLOW (workflow correctness) | PASS: alias reply cancels sequence, OOO does not, merge-tag fallbacks, suppression persistence | item2/item5 tests |
| DATA | Partially covered: WAL/busy_timeout PASS, FTS perf PASS, backup restore tested round 3 | round 3 report |
| BILL | N/A — no billing exists | — |
| ABUSE | PASS: inbound form rate-limits + honeypot + enrollment gate (item 1 fix) | item1 test |
| INFRA | Partially covered: systemd single worker verified, backups round 3, secret scan of full git history PASS (this round) | this round |
| AI | PASS: classifier injection bounded by design, word-boundary label validation hardened, token-bomb truncation verified round 6-followup | round 6-followup |
| UI | PASS: stored-XSS rendering tests, aria labels, attachment download forcing | rounds 5-6 |
| PERF | Partially: search FTS 37x improvement verified; sustained load test never run (needs window) | round 6 |
| COMP | Partially: CAN-SPAM postal+opt-out in every template (round 2 fix), one-click unsubscribe present; RFC 8058 GET-vs-POST verified | round 2 |
| EDGE | Partially covered through adversarial suite (68 tests) | test_adversarial.py |

## Automated sweeps (this round, 2026-12-06)
- Full git-history secret scan (all 241 commits, key/secret/token/password patterns): CLEAN — no live secrets in history.
- Dependency CVE scan: done round 6 (pip-audit), no high/critical in runtime deps.
- Prior rounds: SAST-equivalent manual review of all 108 payload-read sites, all SQL construction sites parameterized.
