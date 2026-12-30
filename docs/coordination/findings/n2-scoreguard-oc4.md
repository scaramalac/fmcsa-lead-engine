# n2-07 /score guard-chain adversarial re-probe (OC-4)

Branch: `oc/n2-scoreguard` (detached at `7ae6d030bc872dfa784c082bebb5de0fd05185ff`, per lane card)
Lane card: `docs/coordination/lanes/n2-07.md` (origin/master)
Scope: verify-only (no fixes, no PR)

## Surface probed
`app/fleetscore/routes.py` guard chain: `/score/api/prepare` + `/score/api/check` via `_validated` -> `Guard.create/consume/approve` -> `verified()`.
Tests: `tests/test_n2_scoreguard.py` (synthetic only; Turnstile/DNS intercepted with `httpx.MockTransport`; no real outbound network).

## Cases exercised (7 passing)

1. **Reused challenge / replay**: valid prepare+check succeeds once (score 100, 1 approval row, 1 Turnstile call, 6 DNS calls). Immediate replay with same ref/token/cookie returns `403 {"detail":"Verification expired or unavailable. Please verify again."}`; no second Turnstile/DNS/approval.
2. **Challenge for domain A used to check domain B**: ref/token/cookie from domain A rejected when body domain swapped to B (`403 DENIED`), and no DNS scoring calls occurred.
3. **Consent version drift**: prepare with wrong `consentVersion` rejected (`403`, "confirm domain authorization"); valid prepare followed by check with wrong `consentVersion` rejected before DNS.
4. **Expired bucket / expired challenge**: expired challenge (expires=1) fails closed (`403 DENIED`, no DNS). Expired rate-limit buckets (expires=1,hits=999) are purged and do not block a fresh valid challenge; valid check succeeds.
5. **Concurrent single-challenge race**: 3 concurrent submits of same prepared challenge -> codes `[200,403,403]`; exactly 1 Turnstile call, 6 DNS calls, 1 approval row (atomic claim holds).
6. **Malformed JSON/shapes/oversized/bad token-ref**: wrong content-type -> 415; malformed JSON/array/extra key/missing key -> 400; non-boolean consent values -> 400/403; oversized body -> 400/413; bad ref/token shapes on check (`short`, spaces, wrong length) -> 403; no DNS calls.
7. **No domain-enumeration oracle on probed error paths**: after a successful assessment for domain A, bad-challenge probes for assessed domain A vs never-seen domain B returned identical `403` + identical body (`{"detail":DENIED}`) and no domain echo. Wrong-consent-version prepare for assessed vs unseen also identical `403` bodies; no domain name leaked.

## Observations (no fixes made)
- Guard failures collapse to generic `DENIED`/shape errors and do not echo domain; probed paths showed no assessed-vs-unseen oracle.
- Atomic one-shot challenge claim occurs before Siteverify (`Guard.consume` inserts used token before `verified()`), which matches the replay/race results.
- Rate-limit buckets are per-client/per-kind and purged on expiry; expired stale buckets did not create a false block in the tested case.
- Not probed beyond lane scope: real Cloudflare Turnstile semantics, proxy/IP trust configuration, distributed multi-host deployment, or non-test Host-header enforcement behavior.

## Validation
- `python -m pytest -q tests/test_n2_scoreguard.py --no-header -p no:warnings` => `7 passed in 6.49s`

## Status
Complete (verify-only). No PR. No fixes.
