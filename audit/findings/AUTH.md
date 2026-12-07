# MODULE AUTH — Authentication, sessions, SSO, keys, staff tooling

**Architecture: Google-OIDC-only login, server-side sqlite sessions, no passwords, no signup, no reset/magic-link, no API keys, no SAML/SCIM, no MFA management (delegated to Google Workspace, which enforces the operator's own MFA).**

| ID | Status | Evidence |
|---|---|---|
| AUTH-01 | N/A — no password storage exists anywhere (OAuth-only); `test_auth03_no_password_bruteforce_surface` locks this | no credential surface |
| AUTH-02 | PASS | `test_auth02_user_enumeration_login` — denial path is uniform; existence managed by Google |
| AUTH-03 | PASS | No password form to brute-force (OAuth-only). XFF-spoofing cannot reset any rate bucket — proven by live production probe in item-6 closeout |
| AUTH-04 | N/A | No reset/magic-link/invite tokens exist (`test_auth04_no_reset_tokens_exist`) |
| AUTH-05 | N/A | No account linking — single allowed-users list, login binds only to verified Google `email` claim |
| AUTH-06 | N/A | MFA enforced by Google Workspace on the operator account — the portal never sees credentials |
| AUTH-07 | PASS | `test_auth07_session_cookie_flags_and_revocation` — HttpOnly+Secure+SameSite=lax, CSPRNG 192-bit session ids, server-side revocation table, logout revokes (`auth_logout` → `revoke_session`), 30-day absolute expiry, HMAC-signed cookie payload. No tokens in URLs |
| AUTH-08 | **WAS MEDIUM → FIXED → PASS** | **Finding: id_token claims were base64-decoded but never validated — no `aud`, `iss`, or `exp` check** (google_auth.py, auth_callback). Practical exploitability was low (server-to-server TLS exchange, single-use codes) but violated OIDC core validation. FIX DEPLOYED: aud==client_id, iss==accounts.google.com, exp freshness all enforced; regression `test_auth08_id_token_claims_validated`. State parameter: cookie-bound, validated, CSPRNG (round 5). No SAML/SCIM exists |
| AUTH-09 | N/A (truncated spec) | No API keys/PATs/OAuth-apps exist — nothing to leak or abuse |

**Attack-chain note:** the only session-theft residual is cookie theft via XSS — mitigated by HttpOnly (unreadable to JS) plus the escaping tests in UI module. `signout-everywhere` exists for operator-initiated revocation.

| AUTH-10 | N/A | No staff/support/admin tooling, no impersonation feature exists — the portal is the only tool and has a single operator |
| AUTH-11 | PASS partial | Account lifecycle: signout-everywhere revokes all sessions server-side; deletion/offboarding N/A (single operator). Documented: no session-list UI — low priority |
