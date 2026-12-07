# MODULE API — API security

| Sub-check | Status | Evidence |
|---|---|---|
| API-01 object-level authz | PASS | single-tenant; all non-public routes cookie-gated, verified live (7 probes → 401) + middleware bypass attempts blocked |
| API-02 secrets in responses | PASS (fixed) | watchlist item 4: webhook_token now masked at API edge; sender passwords stripped + Fernet-encrypted; regression tests `test_watchlist4*` |
| API-03 mass assignment | PASS | all 108 payload-read sites use explicit picks/allowlists (round 6 full audit) |
| API-04 rate limits | PASS | global middleware limiter + per-endpoint caps (inbound 5/hr/IP, test-send 10/day); XFF-spoof-proof (item-6 live probe) |
| API-05 schema validation | PASS-with-note | unknown fields ignored not rejected — verified non-exploitable (R6-2); documented decision |
| API-06 CORS | PASS | no CORS headers = same-origin only; no `*` anywhere (round 6) |
| Verb tampering / method override | PASS | HEAD→405 proven; no method-override middleware exists |
| GraphQL | N/A | does not exist |
