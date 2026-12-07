# MODULE TEN — Tenant isolation and authorization

**Architecture verdict: single-tenant system.** One operator, one workspace, cookie-session auth, no tenant_id column anywhere, no roles, no API keys, no agency model. Verified by full inventory of schema + all 108 endpoints (round 6). Cross-tenant attacks are impossible by construction — there is nothing to isolate.

| ID | Status | Evidence |
|---|---|---|
| TEN-01 | PASS | Object inventory in audit/00-system-model.md; every object type belongs to the single workspace |
| TEN-02 | N/A (BOLA) / PASS external equivalent | No tenant B exists. External-attacker equivalent: 7 sensitive endpoints probed unauthenticated live → all 401 (round 6); `public_access_guard` bypass attempts (`/./`, `//`, trailing slash) blocked (round 6 follow-up, live probes) |
| TEN-03 | N/A roles / PASS mass-assignment | No roles exist. Mass assignment impossible by construction — all 108 payload-read sites use explicit field picks or allowlists (round 6 audit, R6-2) |
| TEN-04 | N/A | No tenant-scoped queries needed; single workspace. SQLite busy_timeout + WAL verified |
| TEN-05 | PASS | Tokens: per-message `secrets.token_urlsafe` (CSPRNG, no static/shared key — `test_watchlist1_no_static_key_tracking_tokens`); unsubscribe/tracking tokens unguessable, per-object; no cross-purpose reuse possible (single purpose each) |
| TEN-06 | N/A | No agency/sub-account/white-label |
| TEN-07 | PASS partial | No shared suppression/enrichment caches across tenants (single tenant). The one multi-party surface — inbound form — now enrollment-gated (item 1 fix) |

Residual: the single workspace IS the whole blast radius — credential compromise = total compromise. MFA does not exist (documented accepted risk, single-operator system behind strong password + session controls).
