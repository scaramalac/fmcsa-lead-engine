# MODULE SEND — Sending identity, authentication and pipeline safety

| ID | Status | Evidence |
|---|---|---|
| SEND-01 | PASS | Domain validated at send time not only save (`test_domain_validated_at_send_not_only_save`); sender accounts fixed to 25 owned-domain SES identities; no user-controlled From domain path exists |
| SEND-02 | PASS | Live DNS verified Dec 6: SPF `include:amazonses.com` all 5 domains, DMARC `p=quarantine` all 5, DKIM signing confirmed by real-send header audits (round 4). RFC 9989 DMARC: product has no DMARC checker/generator — N/A. No report-ingestion parser — N/A |
| SEND-03 | PASS (1 fix) | `test_send03_bulk_headers_on_real_mime` — List-Unsubscribe + One-Click Post header + Feedback-ID + well-formed Message-ID + multipart/alternative proven on the exact wire MIME. FIX DEPLOYED: Feedback-ID header added for Gmail FBL. CAN-SPAM postal+unsub enforced pre-send (round 2) |
| SEND-04 | PASS | `test_item2_reingest_suppressed_never_resurrected`, `test_item2b_delete_lead_preserves_suppression`, `test_send04_plus_case_dot_variants_suppressed` — case variants refused; suppression enforced at send time in `send_email` itself; re-ingest/delete/merge cannot resurrect. Residual documented: plus-tag variants of never-before-seen addresses (not exploitable — recipients come only from FMCSA registry) |
| SEND-05 | PASS | Stale-claim requeue + send-recorded-only-after-provider-accept tests; crash window documented (seconds-wide, inherent to at-least-once) |
| SEND-06 | PASS | Warmup ramp per-mailbox enforced server-side in worker; intra-hour pacing spreads sends evenly; parallel-bypass impossible (single worker, in-process loop); backlog throttle inherent to pacing caps |
| SEND-07 | PASS partial | Central-time send window + weekday logic verified rounds 4-5; DST handled by CT-aware window logic; long-delay steps persist in DB (survive restarts — verified by design + restart resilience test) |
| SEND-08 | PASS | `test_send08_mailto_tel_anchor_links_not_rewritten` — mailto/tel/anchor never corrupted, `&`-URLs round-trip exactly; merge-tag fallbacks never leak literal `{{first_name}}` (round before last); MIME correctness proven in test_send03 |
| SEND-09 | PASS | No Microsoft 365 connectors (zero exposure to SMTP AUTH retirement); SES-only + 1 disabled SMTP stub. Postmaster OAuth token Fernet-encrypted (`test_watchlist3`). CASA/restricted scopes N/A — Postmaster scope is read-only, no Gmail data access |
| SEND-10 | PASS | `test_item5_ooo_in_reply_to_does_not_cancel_alias_human_does` (OOO no-cancel + alias cancel via thread headers); `test_send10_malicious_mime_does_not_crash_poller` (100KB headers, invalid surrogates — no crash); `Auto-Submitted` checked |
| SEND-11 | PASS | SNS webhook signature+topic+freshness verified incl. no-redirect SSRF fix (item 4); bounce/complaint → immediate suppression proven item 2; auto-pause on caps/rejects in alerts.py worker monitor |
| SEND-12 | PASS | `test_send12_no_open_smtp_listener` — no SMTP listener exists, relay impossible; system emails (inbound welcome) enrollment-gated after item-1 fix — no anonymous-relay path remains |
| SEND-13 | PASS partial | 5 domains × 5 mailboxes isolation; warmup ramp; per-domain Postmaster spam-rate monitoring with LOW/BAD alerts. N/A: multi-tenant pools, ESP reselling |
| SEND-14 | PASS | Test sends restricted to portal-user addresses + suppression-checked + 10/day cap (verified in code review of `send_test_email` ses.py:664-700 — dynamic re-probe pending staging) |
| SEND-15 | PASS partial | Warmup traffic IS the real sending (no fake pool) — no cross-participant leakage possible by design; per-lead frequency caps via sequence logic; global opt-out across all mailboxes (central suppression) |

**Fix deployed this module:** Feedback-ID header on all outgoing mail (Gmail feedback-loop data in Postmaster).
**Residual:** complaint-rate auto-throttle thresholds exist in monitoring but hard auto-pause at 0.3% not yet wired to the worker (alert-only) — backlog item.
