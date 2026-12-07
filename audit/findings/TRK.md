# MODULE TRK — Tracking, unsubscribe, view-in-browser

| Sub-check | Status | Evidence |
|---|---|---|
| Token unguessability / no static key | PASS | `test_watchlist1_no_static_key_tracking_tokens` — per-message `token_urlsafe(18)`, no HMAC/shared-key oracle; bit-flip/truncation = no match (lookup is exact-match sql) |
| Enumeration of other recipients | PASS | tokens are random lookups, not sequential; no id-based tracking endpoints |
| Click redirect allowlist | PASS | round 6-followup: userinfo/prefix/backslash/control-char variants forced to safe default; javascript:/data: rejected |
| Scanner/prefetch false opens & clicks | PASS | bot-open filtering (MPP/GoogleImageProxy UAs + <60s timing), bot-click filtering (<90s + UA) retroactively applied; HEAD prefetch = 405 (can't unsubscribe or register); one-click unsubscribe requires POST (RFC 8058 correct) |
| Scanners auto-unsubscribing | PASS | GET on unsubscribe does NOT unsubscribe (round 2 verified); scanners clicking links cannot opt out |
| View-in-browser | N/A | feature does not exist |
| PII in query strings | PASS | tokens only, never raw emails (round 5) |
| Rate limiting on tracking endpoints | PASS | global middleware rate limit applies to all routes |
