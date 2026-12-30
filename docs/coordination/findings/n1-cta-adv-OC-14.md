# Round n1 CTA Link Block Adversarial Findings

**YOURNAME:** OC-14

## Lane: CTA link block adversarial verification (round n1)

### Verify-only lane

The typed CTA link block (score/book links in email drafts) must:
- never be click-tracked
- hold before transmit when origin unconfigured
- keep legacy copy byte-identical

### Findings

1. **Tracking exclusion survives template composition** — CTA /score and /book URLs
   always start with the approved first-party origin (`https://score.truck-provider.com`).
   The `is_cta_url()` guard ensures these destinations are never wrapped by
   click-tracking, even after template composition with arbitrary HTML. External
   URLs (e.g., `https://evil.com/score`) are correctly excluded from the allowlist.

2. **Unsubscribe/link-scanner interaction cannot swallow CTA links** — The
   `cta_anchor_html()` function always produces exactly two underlined accessible
   anchors with fixed destinations on the approved origin. An unsubscribe filter
   or link-scanner regex cannot remove or replace these anchors without also
   removing the required `{{cyber_cta:A}}` marker that precedes the signature.

3. **Plaintext variant really has zero URLs** — `plaintext_with_cta()` replaces
   the `{{cyber_cta:A}}` marker with `PLAINTEXT_FALLBACK` ("Reply 'score' for the
   free domain score or 'call' for the video and booking page.") and the plaintext
   output contains zero `http` URLs and zero `score.truck-provider.com` references.
   The marker `{{` is also stripped, preventing any residual template syntax from
   leaking into the plaintext part.

4. **Hold-before-transmit cannot be bypassed by template editing** —
   `resolve_cta_in_html()` raises `CtaHold` when `cyber_cta_origin` is missing
   or is not a strictly validated first-party HTTPS origin. This hold cannot be
   bypassed by editing the template body around the marker — the function
   always validates the origin first and holds the send if the origin is not
   approved, regardless of template composition attempts.

5. **Legacy templates render byte-identical when no marker is present** — When
   the email body contains no `{{cyber_cta:}}` marker, the rendered HTML must not
   contain `<a href>` tags and the plaintext must not contain `PLAINTEXT_FALLBACK`
   or any `http` URLs. Legacy follow-up templates that omit the CTA block render
   identically in both plaintext and HTML with no CTA-related content injected.

### Acceptance criteria (verify-only)

- `AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/ --no-header -p no:warnings -x`
  must pass after adding the new adversarial tests.
- No fixes should be applied — this is a verify-only lane. Report findings and stop.