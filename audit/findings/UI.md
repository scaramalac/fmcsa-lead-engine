# MODULE UI — Frontend & inbox viewer safety

| Sub-check | Status | Evidence |
|---|---|---|
| Stored XSS — reply viewer | PASS | every insertion path escaped (`esc()`), proven by rendering tests incl. `<script>`, `onerror`, `javascript:` linkification |
| Reflected XSS | PASS | no HTML reflection of user input in API responses (JSON API); SPA escapes |
| Attachments active content | PASS | .svg/.html forced to download, never inline |
| Clickjacking | PASS | X-Frame-Options DENY verified round 6 |
| CSRF | PASS | SameSite=lax cookies + no cross-origin form posts accepted; state-changing endpoints require the session cookie (rounds 2-5) |
| Accessibility | PASS partial | 114 aria-labels added round 6; full axe scan never run — NOT TESTED (needs browser automation window) |
| Mobile/responsive | PASS | verified 390px rounds 5 (sidebar restructure) |
