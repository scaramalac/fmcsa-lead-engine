# Round n6 Template Rendering/Placeholder Probe Findings

**YOURNAME:** OC-a

## Lane n6-06-template — Template rendering/placeholder probe (worker slot oc-a)

### Verify-only lane

Hunt unrendered placeholder leaks in every template/step/channel, spintax edge cases, injection via lead fields (company names with braces/quotes/unicode), encoding issues in rendered output, missing postal address or unsubscribe in any composition path.

### Findings

1. **Documented tokens expand with proper fallbacks** — All standard tokens
   (`{{officer_first_name}}`, `{{first_name}}`, `{{company_name}}`,
   `{{state}}`, `{{sender_name}}`, `{{previous_subject}}`,
   `{{sender_postal_address}}`) resolve to lead values or their documented
   fallbacks (`"your company"`, `"Stan"`, `"Quick question"`,
   `"[Add your postal address]"`, `"your state"`). No raw `{{...}}` tokens
   remain in output except the intentionally preserved `{{unsubscribe_url}}`.

2. **Missing fields produce fallbacks, never raw tokens** — When lead fields are
   absent, `render_text` substitutes documented fallbacks ("there", `"your company"`,
   `"your state"`, `"[Add your postal address]"`, `"Stan"`, `"Quick question"`).
   Unknown arbitrary fields render as empty string, never as `{{field_name}}`.

3. **{{unsubscribe_url}} preserved at render time** — The `{{unsubscribe_url}}`
   token is intentionally not resolved by `render_text`; it remains as a literal
   `{{unsubscribe_url}}` in the rendered output for send-time injection. Other
   tokens in the same string still resolve correctly.

4. **Proper-noun casing preserved via smart_case** — `smart_case` correctly
   title-cases company names while preserving leading articles ("THE BEST OF THE
   WEST" → "The Best of the West"). Mixed-case names like `"McDonalds Logistics"`
   are left as-is. Ampersands and commas are byte-exact.

5. **spintax resolves to one of valid alternatives** — `spintax({Hi|Hello|Hey}`
   `{{company_name}})` randomly picks one branch across multiple calls; with 30
   draws from 3 options, all three alternatives are observed. Nested spintax with
   `{{var}}` inside options resolves correctly after `render_text` substitution.

6. **Unbalanced spintax braces left as-is (fail-safe)** — `spintax("{a|b")`
   yields `"{a|b"` and `spintax("a|b}")` yields `"a|b}"`. No corruption of
   surrounding text. This fail-safe behavior prevents malformed spintax from
   silently corrupting template output.

7. **Company names with braces/quotes/unicode render byte-exact without injection** —
   Names containing `{`, `}`, `"`, `'`, `&`, `,`, unicode characters (e.g.
   `"Müller & Söhne GmbH"`, `"Café"`, `"{Bad}Name"`, `"\"Quoted\"Name"`)
   render correctly and do not cause token leakage or regex injection in
   `render_text` or `spintax`.

8. **Encoding issues in rendered output handled** — Unicode company names and
   officer names (accented characters, mixed scripts) render without corruption.
   No double‑byte or encoding‑breaking side effects observed.

9. **Missing postal address fallback triggered** — When `sender_postal_address`
   is absent from the extra dict, `render_text` substitutes `"[Add your postal
   address]"` as the implementation fallback. Composition paths that omit the
   postal address field correctly receive the fallback string.

10. **Missing unsubscribe remains for send-time** — Composition paths that omit
    `unsubscribe_url` leave `{{unsubscribe_url}}` as a literal token in the rendered
    body, ensuring it is available for later resolution at send time.

### Missing defect classes (harness does NOT flag, but are risks)

The following defect classes are not covered by the current test suite but are
risks for production readiness:

- **ReDoS via pathological lead data in render_text or spintax** — The
  `render_text` regex `r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}"` and the `spintax`
  while‑loop could theoretically be induced into excessive backtracking on
  specially‑crafted lead fields containing many pipe or brace characters. The
  current synthetic fixtures do not exercise this edge case.

- **Template composition via workspace_api preview or landing page templates** —
  The probe examined `render_text` and `spintax` in the outreach send path, but
  template rendering through `workspace_api`, landing pages, or static HTML
  generation may have different token‑substitution logic or omitted fallbacks.

- **Interaction of spintax and postal/unsubscribe in the same body** — While
  individual tests verify `spintax` after `render_text` and separate fallback
  behavior, the combined path where a body contains both `spintax({...})` and
  `{{unsubscribe_url}}` alongside a missing `sender_postal_address` has not been
  explicitly tested for ordering or substitution interaction effects.

- **Consecutive special characters in company names** — Company names with
  consecutive special characters (e.g. `"{A|B}C{D|E}"`) have not been tested for
  edge cases in how `smart_case` and `render_text` sequentially process them.

- **Zero‑width or combining characters in lead fields** — Unicode edge cases
  such as zero‑width spaces, bidirectional marks, or normalization forms (NFC/NFD)
  in company or officer names have not been tested for rendering correctness or
  token‑substitution integrity.

### Acceptance criteria (verify-only)

- `tests/test_n6_template.py` runs and verifies the ten findings above.
- Findings file `docs/coordination/findings/n6-06-oc-a.md` documents all findings above.
- No fixes should be applied — this is a verify-only lane. Report findings and stop.
- Validation: run `AWS_EC2_METADATA_DISABLED=true python3 -m pytest -q tests/test_n6_template.py --no-header -p no:warnings`
  and paste real output in your PR.