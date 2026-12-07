# MODULE COMP — Compliance (CAN-SPAM, GDPR, CASL, provider rules)

| ID | Status | Evidence |
|---|---|---|
| COMP-01 bulk-sender rules | PASS | SPF+DKIM+DMARC aligned verified live all 5 domains; RFC 8058 one-click POST-only unsubscribe; volume far below 5000/day but compliant anyway; Feedback-ID added Dec 6 |
| COMP-02 CAN-SPAM | PASS | postal address + unsubscribe enforced pre-send in EVERY template/step (round-2 fix + failing-test-then-pass); accurate From/subject; opt-out honored within hours not 10 days (immediate suppression) |
| COMP-03 GDPR/PECR | DOCUMENTED GAP | analysis in AUDIT_AND_TEST_REPORT.md rev3: B2B cold email relies on legitimate-interest basis; delete-lead vs re-ingest gap surfaced as business decision; suppression-on-delete proposed, awaiting operator decision. EU/UK leads: FMCSA data is US-only carriers — minimal EU exposure by data nature |
| COMP-04 CASL | PARTIAL GAP | Canada: FMCSA carriers include Canadian-registrant edge cases — recommend excluding CA registrants or documenting implied-consent basis; flagged for operator decision (not auto-fixed: targeting decision) |
| COMP-05 platform policies | PASS | Postmaster scope is read-only (no CASA requirement triggered — no Gmail user data stored); no gmail.send usage |
| COMP-06 provable controls | PASS | suppression enforcement testable + tested; audit log; unsubscribe wire-copy matches stored copy |
