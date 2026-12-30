# n1-08 Copy Draft Compliance Audit (OC-8)

- Lane: `docs/coordination/lanes/n1-08.md` (as on `origin/master`, SHA `939a1689c842ff6256bffc6e91a94d203a1f6e94`)
- Branch: `oc/copyaudit` (from required base `df2ef4f1c3000b65e12a4cfc481407e1a6c0c71d`)
- Scope: analysis-only; no app code changed.
- Sources audited:
  - `docs/fleetscore-copy-draft.json` (7 pending proposed replacements; `program_key=freight_cybersecurity_2027_carriers_50_plus`, `status=review_only`)
  - Render/compliance machinery: `app/cyber2027.py:652-683` (`render_message`), `app/cyber_cta.py:1-120` (typed CTA marker/HTML/plaintext resolution), `app/ses.py:1031-1075` (MIME boundary CTA + unsubscribe handling)
  - Existing draft gate: `tests/test_copydrafts.py` (confirms drafts load pending and never overwrite live copy)

## Method / evidence

- Inspected all 7 draft bodies + subject lists (`docs/fleetscore-copy-draft.json` lines: C1A=6, C1B=16, C4B=26, M03A=36, M03B=43, C1A_EVERGREEN=50, SCORE=57).
- Regex scan over draft body+subjects: no `http(s)://`, `www.`, or bare-domain URLs found in any of the 7.
- Spam/misleading trigger scan (guarantee/act now/urgent/limited time/risk free/no obligation/click here/winner/100%/!!!/buy now/order now): no hits. "free" appears (C1A/C4B/M03A/C1A_EVERGREEN/SCORE) as factual offer descriptor ("free score"/"free domain security score") — not a deceptive trigger by itself.
- Render simulation (synthetic) via `app.cyber2027.render_message` + `app.cyber_cta.plaintext_with_cta` + `resolve_cta_in_html` with approved origin:
  - all 7: `plain_has_url=False` (no raw http/www URL in resolved plaintext), `anchors=2`, `underlined=2`, postal present, stop/unsubscribe instruction present, `{{unsubscribe_url}}` token present.
- Typed-CTA rule (`app/cyber_cta.py`): plaintext substitutes marker with reply-instruction fallback (`Reply 'score'...`), never a raw sales-domain URL; HTML resolves to exactly two underlined accessible anchors (`/score`, `/book`) on approved first-party HTTPS origin; missing/invalid origin raises `CtaHold` (hold, not degraded send).

## Per-draft verdicts

### C1A (`docs/fleetscore-copy-draft.json:6-15`)
- CAN-SPAM postal address: PASS (injected by `render_message` only when non-empty; holds if missing, `app/cyber2027.py:665-667`).
- CAN-SPAM opt-out: PASS (stop-reply instruction + `{{unsubscribe_url}}` token required by `render_message` footer, `:669-671`; real signed URL substituted at dispatch; SES also adds HTML "Unsubscribe" anchor).
- Spam-trigger / misleading / fabricated urgency: PASS. References "December 13, 2026 Mississippi... reported..." — specific factual-style claim; not fabricated urgency, but factual accuracy depends on source-of-truth (operator should confirm incident details before approval). No urgency/countdown/guarantee.
- Typed-CTA link rules: PASS. Body contains no URL/markup; CTA marker injected above signature only when `cta_arm` set (`:672-678`); plaintext resolves to reply-instruction fallback (no raw sales URL); HTML resolves to exactly 2 underlined anchors.
- Plaintext URLs / HTML anchors: PASS at draft-body level (0 URLs). PASS at rendered CTA level (plaintext no raw URL; HTML 2 underlined anchors for CTA block). NOTE: full sent plaintext will contain the resolved unsubscribe URL by design (CAN-SPAM / `app/ses.py` keeps bare URL in plain text) — this is the required opt-out mechanism, not a promotional CTA URL.
- Verdict: **PASS (pending operator fact-check of the MS DOT incident claim).**

### C1B (`docs/fleetscore-copy-draft.json:16-25`)
- CAN-SPAM postal/opt-out: PASS (same render gate/footer as C1A).
- Spam/misleading/fabricated urgency: PASS. Hypothetical scenario ("A driver calls...") is illustrative, not a fabricated real incident/urgency claim; no guarantees.
- Typed-CTA rules: PASS (no URL/markup in body; marker/2-anchor/plaintext-fallback enforced by machinery).
- Plaintext URLs / HTML anchors: PASS (draft 0 URLs; rendered CTA = no raw sales URL, 2 underlined anchors). Same unsubscribe-URL-in-final-plaintext note as C1A.
- Verdict: **PASS.**

### C4B (`docs/fleetscore-copy-draft.json:26-35`)
- CAN-SPAM postal/opt-out: PASS.
- Spam/misleading/fabricated urgency: PASS. "15 minutes" is a stated review offer, not fabricated urgency/deadline; no pressure language.
- Typed-CTA rules: PASS.
- Plaintext URLs / HTML anchors: PASS (draft 0 URLs; rendered CTA = no raw sales URL, 2 underlined anchors). Unsub-URL-in-final-plaintext note applies.
- Verdict: **PASS.**

### M03A (`docs/fleetscore-copy-draft.json:36-42`)
- CAN-SPAM postal/opt-out: PASS.
- Spam/misleading/fabricated urgency: PASS. Includes truthful limitation ("It can�t tell whether an inbox has been hacked.") — good compliance signal, no misleading guarantee.
- Typed-CTA rules: PASS.
- Plaintext URLs / HTML anchors: PASS (draft 0 URLs; rendered CTA = no raw sales URL, 2 underlined anchors). Unsub-URL-in-final-plaintext note applies.
- Verdict: **PASS.**

### M03B (`docs/fleetscore-copy-draft.json:43-49`)
- CAN-SPAM postal/opt-out: PASS.
- Spam/misleading/fabricated urgency: PASS. No urgency/guarantee; factual prompt.
- Typed-CTA rules: PASS.
- Plaintext URLs / HTML anchors: PASS (draft 0 URLs; rendered CTA = no raw sales URL, 2 underlined anchors). Unsub-URL-in-final-plaintext note applies.
- Verdict: **PASS.**

### C1A_EVERGREEN (`docs/fleetscore-copy-draft.json:50-56`)
- CAN-SPAM postal/opt-out: PASS.
- Spam/misleading/fabricated urgency: PASS. Evergreen variant removes the dated MS-DOT incident reference (good); hypothetical scenario only.
- Typed-CTA rules: PASS.
- Plaintext URLs / HTML anchors: PASS (draft 0 URLs; rendered CTA = no raw sales URL, 2 underlined anchors). Unsub-URL-in-final-plaintext note applies.
- Verdict: **PASS.**

### SCORE (`docs/fleetscore-copy-draft.json:57-64`)
- CAN-SPAM postal/opt-out: PASS.
- Spam/misleading/fabricated urgency: PASS. Transactional/requested-score framing; "15-minute call" is an offer, not urgency.
- Typed-CTA rules: PASS.
- Plaintext URLs / HTML anchors: PASS (draft 0 URLs; rendered CTA = no raw sales URL, 2 underlined anchors). Unsub-URL-in-final-plaintext note applies.
- Verdict: **PASS.**

## Findings / notes (non-blocking)

1. **Unsubscribe URL appears in final plaintext by design.** Draft bodies contain zero URLs. The render pipeline places `{{unsubscribe_url}}` (token) and SES substitutes a real signed URL; SES plain text keeps the bare URL (`app/ses.py:1038-1055` keeps/handles unsub link; plain part is not stripped of URL the way HTML is). This satisfies CAN-SPAM but means literal "plaintext variant contains zero URLs" is only true for the draft-body / pre-dispatch-render stage, not the final sent plaintext. Promotional CTA URLs are correctly absent from plaintext (reply-instruction fallback only).
2. **HTML anchor count in fully-sent message is 2 (CTA) + 1 (unsubscribe) = 3.** The CTA block itself is exactly 2 underlined accessible anchors (`app/cyber_cta.py:97-109`). SES adds a separate underlined "Unsubscribe" anchor (`app/ses.py:1068-1074`), so total rendered HTML anchors are 3. The typed-CTA rule ("exactly two underlined anchors") is satisfied for the CTA block; the extra anchor is the required opt-out link.
3. **C1A factual claim needs operator confirmation.** "On December 13, 2026, Mississippi�s transportation department reported..." is specific; verify against source before approving (not a code issue).
4. **No `[placeholder]`/missing-mandatory-element risk.** `render_message` returns `None` (holds) when postal/unsub missing or placeholder tokens detected (`app/cyber2027.py:665-667,679-682`).

## Validation

- `python -m pytest -q tests/test_copydrafts.py --no-header -p no:warnings` → `3 passed`.
- Full suite not fully re-run in this lane (analysis-only; no code changed). Prior n1 baseline on this machine: Windows env lacks `grep`, causing `tests/test_adversarial.py::test_auth04_no_reset_tokens_exist` to error under `-x` (known env issue observed earlier this session); not caused by this lane.
