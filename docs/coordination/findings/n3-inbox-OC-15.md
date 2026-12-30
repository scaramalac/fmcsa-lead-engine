# n3 inbox classification + drafting probe (OC-15)

Lane: `docs/coordination/lanes/n3-05.md` (origin/master, n3-05). Verify-only; no product fixes.

## Scope / method
- Code reviewed: `app/ses.py` (`strip_quoted_reply`, `NEGATIVE_REPLY_RE`/`POSITIVE_REPLY_RE`/`OOO_REPLY_RE`, `llm_classify_reply`, `classify_reply` endpoint, `resolve_reply`/`reopen_reply`, `draft_reply_ai`/`llm_draft_reply`/`DRAFT_PROMPT`, `_enforce_reply_mutation`, inbox ingest paths around `poll_inbox`/`record_inbound_message`).
- Synthetic tests added: `tests/test_n3_inbox.py` (12 tests). No real sends, no credentials, no network (LLM stubbed).
- Probed edge cases: empty body, huge body, non-ASCII/emoji, quoted-reply chains; draft context isolation/fabrication surface; resolve-time accounting (reopen-after-resolve, auto-resolve race/first-wins); tenant isolation of reply mutations.

## Findings

### 1) Classification / quoted-reply stripping edge cases
**Observed (synthetic):**
- `strip_quoted_reply("")` => empty string (safe, no crash).
- Huge body (`"yes interested" + 50k quoted lines`) => stripped output keeps content (no crash) and still matches positive regex (`pos=True`). Bounded but large bodies pass through.
- Non-ASCII preserved (`"Bonjour, je suis int?ress?. Appelez-moi. ??"`) with no crash; regexes are ASCII-oriented so they may miss non-English intent (classification falls back to LLM path in ingest when heuristics do not match / word-count gate applies).
- Quoted own unsubscribe footer after `On ... wrote:` is cut by quote marker (`>` / `On ... wrote:`) so `NEGATIVE_REPLY_RE` does NOT fire on the quoted footer. Actual human "remove me" still detected. (covered by test)
- `llm_classify_reply` returns `""` for empty/<3-char bodies and truncates reply text to 1500 chars in prompt (bounded prompt observed for 50k-char input). No crash on non-ASCII.

**Risk / confusing case (manual probe, documented):**
- Quoted-reply chains that are NOT prefixed with `>` and do NOT match `_QUOTE_CUT_RE` markers can leak prior negative/opt-out text into the stripped body, causing false-negative classification. Repro:
  - body: `"Sounds good, tell me more.\n\nSome previous message text\nnot interested\nstop emailing me"` -> `strip_quoted_reply` returns full body (no marker matched) -> `NEGATIVE_REPLY_RE` matches (`neg=True`) even though the first line is positive.
  - body with indented "On Monday..." not matching the exact regex: `"Sounds good\n\n   On Monday they wrote but not matching pattern\n   not interested"` -> stripped keeps trailing "not interested", `neg=True`.
  Impact: heuristic/LLM-ingest paths using `strip_quoted_reply`+regex can misclassify a positive human reply as negative/opt-out when quoted chain text lacks `>`/standard markers. (Verify-only; no fix.)

### 2) Draft generation (fabrication / cross-workspace context leak)
**Observed (synthetic, LLM stubbed):**
- `draft_reply_ai` enforces auth + tenant boundary (`_enforce_reply_mutation` / workspace role). Cross-workspace draft denied (403).
- Draft prompt includes only own-thread context: reply body, own lead company/state, own opens count. Test confirms prompt contains own data (`tp body`, `TP Carrier LLC`, `TX`) and does NOT contain other-workspace secrets (`cy secret body`, `CY Secret LLC`, other email/phone).
- Prompt contains anti-fabrication instruction: `"Facts you must use accurately (never invent other numbers):"` and fixed factual block (88%/12%, MC/DOT 15 yrs, etc.). 
- Endpoint rejects too-short/empty model output with 503 (`len(out) > 40` guard in `llm_draft_reply`). 

**Limitation (not a code defect proven by test):** the endpoint stores/returns model text when >40 chars with no semantic fact-checking; a misbehaving model could still fabricate content not present in prompt facts. Tests prove no foreign-tenant context is supplied and anti-fabrication instruction exists; they cannot prove model compliance.

### 3) Resolve-time accounting / reopen / auto-resolve
**Observed:**
- `resolve_reply` is first-resolution-wins: second resolve does not overwrite `resolved_at/resolved_by/resolution_type/resolution_note` (SLA truth preserved). Confirmed.
- `reopen_reply` clears resolution markers (`resolved_at/by/type/note` set NULL/empty). Confirmed.
- After reopen, a new resolve sets a fresh resolution (new first-wins window). Confirmed.
- `classify_reply` auto-resolves terminal disinterest (`not_interested`/`wrong_person`) using `coalesce(resolved_at,?)` / CASE WHEN resolved_at IS NULL; if already resolved, original resolution is preserved while classification is still updated. Confirmed (manual resolve then classify not_interested).
- Reopen/resolve on one workspace does not permit cross-workspace reopen (403) and does not alter other workspace row.

**Accounting caveat:** reopen intentionally discards original resolved_at (per code comment) so historical resolution-time audit is lost after reopen; "first-resolution-wins" holds only within an unreopened resolution epoch.

### 4) Tenant isolation of reply mutations
**Observed:** cross-workspace classify/resolve/reopen/draft all denied with 403 for owner of other workspace; same-workspace mutation allowed; other workspace row unchanged. `reply_conversation`/list scoping was covered by existing `tests/test_inbox_tenant_isolation.py` (not modified); this probe confirms mutation surfaces enforce `_enforce_reply_mutation`.

## Validation
- `python -m pytest -q tests/test_n3_inbox.py` => `12 passed, 52 warnings in 11.09s`

## Files added
- `tests/test_n3_inbox.py`
- `docs/coordination/findings/n3-inbox-OC-15.md`
