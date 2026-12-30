# n3 inbox classification + drafting probe (OC-6)

**Lane:** `docs/coordination/lanes/n3-05.md` (`origin/master`)
**Branch:** `oc/n3-inbox` @ `413ececb29bd963fab906671ba342c33e7a6b2be`
**Mode:** verify-only (no fixes). YOURNAME=OC-6.
**Tests:** `tests/test_n3_inbox.py` (25 tests: 24 passed, 1 xfailed strict) — synthetic fixtures only, no real sends/credentials.

## Surfaces probed (code evidence)

- Classification: `app/ses.py:2271-2287` `llm_classify_reply` (LLM map, empty/short -> "", invalid label -> ""), `2308-2324` `strip_quoted_reply` (cuts on `>`, `On...wrote:`, separators/headers/Original Message/mail-client/security banners; strips inline `Unsubscribe:` footer), `2326-2328` `NEGATIVE/OOO/POSITIVE_REPLY_RE`.
- Ingest/classify path: `app/ses.py:9377-9480` `POST /api/ses/replies/classify` (validates class, enforces tenant, flips classification, clears `drafted_reply` on any flip, auto-resolves terminal `not_interested`/`wrong_person` with `resolved_at=coalesce(...)` first-resolution-wins, mutates lead/queue/suppression, records event, spawns bg draft for positive).
- Resolve accounting: `app/ses.py:9513-9577` `_resolve_actor`, `resolve_reply` (first-resolution-wins via `coalesce`, preserves by/type/note when already resolved), `reopen_reply` (clears resolution markers; original resolved_at not preserved by design).
- Draft generation: `app/ses.py:10171-10226` `llm_draft_reply` (builds prompt from fixed facts + passed `company_name/state/extra_context` + reply body; returns "" on <3 char input; strips emoji; rejects <40 chars) and `POST /api/ses/replies/{id}/draft` (tenant-enforced, loads own lead from `fmcsa.leads`, passes opens count as extra context, stores `drafted_reply`).
- Tenant isolation: `app/ses.py:9483-9508` `_reply_workspace_id` (empty account_email => workspace 1 legacy; non-empty but no sender_account row => None/fail-closed) + `_enforce_reply_mutation` requires analyst role in owning workspace.

## Findings

### 1) Resolve race: one concurrent caller gets 500 (DEFECT, xfailed)
- **Repro (synthetic, concurrent):** two threads POST `/api/ses/replies/{id}/resolve` at the same time with different resolutions.
- **Expected:** both return 200 with the same coalesced first-resolution-wins result.
- **Actual (observed):** one caller returns 200, the other returns 500 Internal Server Error under contention; DB row remains coherent (single `resolved_at/by/type/note`, no mixed fields).
- **Evidence:** `app/ses.py:9539-9551` does select/check then UPDATE without transaction/locking; DB coalesce preserves first-wins invariant but the losing caller surfaces 500. Test: `test_resolve_race_both_callers_get_clean_coalesced_response` (xfail strict). Companion passing test `test_resolve_race_db_first_resolution_wins_even_under_contention` confirms DB invariant holds.
- **Impact:** operator/API client sees spurious failure on a racy double-resolve; state is not corrupted/mixed.

### 2) Classification edge cases (behaviour as observed)
- Empty body: `strip_quoted_reply("") -> ""`; `llm_classify_reply` returns "" for len<3 (no LLM call) — safe/no crash.
- Huge body: `strip_quoted_reply` preserves content (no crash on ~400k chars). `llm_classify_reply` trims to 1500 chars in prompt (`2273`) — bounded.
- Non-ASCII: preserved through strip/classify prompt; regexes still match ASCII keywords adjacent to non-ASCII (`Sí, interested`, `no thanks, 谢谢`).
- Quoted-reply chains: `>` cuts nested quotes; `On ... wrote:`/`From:`/`Sent:`/`Subject:`/`Original Message`/mail-client+gateway banners cut; inline `Unsubscribe: https://...` footer stripped. A quoted history containing "unsubscribe/stop emailing" does NOT leak into fresh text when the human reply is above it (verified) — prevents false negative.
- Residual risk (code-reading, not a failing test): `strip_quoted_reply` only recognizes specific quote markers; localized/uncommon quote headers not matching `_QUOTE_CUT_RE` could survive into fresh text and influence regex/LLM classification. No fabricated case demonstrated beyond covered patterns.

### 3) Draft generation — fact fabrication / cross-workspace context
- **No cross-workspace data passed (verified):** draft endpoint enforces tenant (`_enforce_reply_mutation`), loads lead by the reply's own `dot_number` (`app/ses.py:10207-10216`) and only passes `(body/snippet, company_name, state, extra_context opens-count)`. Test `test_draft_endpoint_enforces_tenant_isolation_and_uses_own_lead` confirms ws2 intruder denied (403, no LLM call) and ws1 prompt contains only its own lead, not ws2 lead.
- **Prompt pins facts (verified):** prompt includes fixed Truck Provider facts (12%, $12-15k, deductions, contact Stan/(708) 607-2742) and instructs "never invent other numbers" (`10151-10168`).
- **Fabrication guard is partial (risk):** output is NOT validated against facts/forbidden claims; only deterministic guards are emoji stripping and min-length>40 (`10183-10187`). A misbehaving LLM could still fabricate facts or ignore instructions. This is an inherent model-risk; no live LLM used (synthetic), so not asserted as a runtime defect.
- **Empty/short input:** returns "" (no LLM) for <3 chars.

### 4) Resolve-time accounting / auto-resolve / reopen
- First-resolution-wins holds: second resolve does not move `resolved_at/by/type/note` (`ses.py:9541-9547`, test passes).
- Reopen clears resolution markers; resolve-after-reopen sets a new resolution (accounting restarts) — matches code/design (`9570-9575`).
- Terminal classifications (`not_interested`/`wrong_person`) auto-resolve with first-resolution-wins; re-classifying terminal->terminal updates classification but preserves original resolution timestamp/type (`9400-9404`, `9424-9429`).
- Positive classification clears `drafted_reply` (prevents stale draft) and does NOT auto-resolve (`9397`, `9468` path).

### 5) Tenant isolation of reply mutations
- classify/resolve/reopen/draft all enforce `_enforce_reply_mutation` -> `require_workspace_role(...,"analyst")` on the reply's mailbox workspace (`9376-9393`, `9522-9538`, `9557-9569`, `10191-10202`): cross-workspace intruder gets 403, no state change (verified).
- Unknown/non-attributable mailbox (non-empty `account_email` with no sender_account) fails closed with 403 (verified).
- Legacy empty `account_email` maps to workspace 1 (verified).

## Validation

- `python -m pytest -q tests/test_n3_inbox.py --no-header -p no:warnings` -> `24 passed, 1 xfailed in 5.91s`.
- No app code changed. No real sends/credentials. Synthetic in-memory fixtures only.
