# n1 PDF Content-Injection Probe (OC-3)

- Lane card: docs/coordination/lanes/n1-03.md (origin/master)
- Branch: oc/pdf-injection @ df2ef4f1c3000b65e12a4cfc481407e1a6c0c71d
- Scope: verify-only adversarial probe; no fixes.
- Test: 	ests/test_pdf_injection_probe.py (synthetic fixtures only)

## Method

Built PDFs via pp.fleetscore.pdfreport.engine.build_report() and also exercised the server-authorized snapshot path (store_snapshot -> load_snapshot -> uild_report) with hostile dynamic content.

Payload classes covered:
- control chars (\x00..\x1f)
- bidi overrides / isolates (\u202e, \u202c, \u2066, \u2069, etc.)
- zero-width chars (\u200b, \u200c, \u200d, \u2060)
- HTML-ish / ReportLab markup tags (<script>, <font>, <img>, </para>, <iframe>, etc.)
- 10KB+ strings
- Unicode/RTL-heavy domain strings
- newline floods

Dynamic fields probed: domain (snapshot/domain) and branding/config fields rendered by the engine (eport_title, dvisor_name, dvisor_title, rand_line, phone, email, website, disclaimer, ooking_url, score_url). Note: the engine has no company_name field; dvisor_name/rand_line/eport_title were probed as analogous dynamic identity fields.

## Result summary

- **No crashes observed.** All hostile inputs generated a valid PDF (valid %PDF- header, expected page geometry) and text extraction completed.
- **Leaks observed (sanitization bypass).** Several dynamic fields are rendered with raw canvas.drawString() and bypass esc(), so markup/bidi/control payloads can leak into rendered/extracted PDF text.

## Confirmed leaks (evidence)

1. **Domain rendered unsanitized via canvas** (pp/fleetscore/pdfreport/engine.py):
   - stored as snapshot["domain"] = str(snapshot.get("domain", ""))[:250] (no escaping) in uild_report().
   - drawn raw in cover (c.drawString(PAGE_MARGIN, y - 100, snapshot["domain"]), ~L307-315), and embedded raw in confidential/footer strings (confidential = ... % domain, L185/L398; footer draws it).
   - Repro (extracted text): domain <script>alert(1)</script>.example.com appears literally; </para><para>INJECTED</para>.example.com appears literally; bidi idi\u202eexample\u202c.com retains U+202E in extracted text.
   - Impact: ReportLab-markup-like tags / bidi override chars reach the rendered PDF text stream (content-injection / visual-spoofing surface). No execution in PDF viewers observed, but sanitization invariant is violated.

2. **Branding fields rendered unsanitized via canvas** (pp/fleetscore/pdfreport/engine.py):
   - eport_title drawn raw in header (L149-156) and cover (L286-292).
   - rand_line drawn raw on cover (L252-255).
   - consultation page draws raw dvisor_name, dvisor_title, phone, email, website via drawString (L760-800).
   - Repro: <font ...> in eport_title, <script> in dvisor_name/phone, <iframe> in email, bidi U+202E in dvisor_title leak into extracted text.
   - disclaimer is rendered through Paragraph(esc(disclaimer)) (safe path) — not leaking.

3. **Snapshot path stores unsanitized domain** (pp/fleetscore/pdfreport/snapshots.py): store_snapshot() validates/recomputes rows+score but persists domain as given; unsafe domain then flows to canvas rendering. Generation did not crash (10KB+ domain handled), but unsanitized content is preserved.

## Not observed / nuance

- No generation crashes or exceptions for 10KB payloads, newline floods, RTL-heavy unicode, control chars, or markup payloads.
- Some control chars / bidi isolates were not visible in pypdf extracted text for some fields (extraction/font mapping may drop them); this is not evidence of sanitization, since esc() is not applied on the canvas paths.
- esc() itself correctly strips bidi overrides/C0 controls and escapes &<> for the Paragraph-based rendering path.

## Tests

	ests/test_pdf_injection_probe.py encodes:
- hard pass invariants: no crash + valid/extractable PDF for hostile domains/branding/10KB/newline-flood/RTL payloads and snapshot roundtrip.
- xfail(strict=True) on confirmed leak cases (domain markup/bidi leak; branding markup/bidi leak) to document defects without fixing.
- xfail (non-strict) probe for zero-width chars.

Targeted run: 27 passed, 10 xfailed in 228.95s (0:03:48).

## Recommendation (report-only)

Apply esc() (or an equivalent canvas-safe sanitizer) consistently to all canvas-drawn dynamic strings (domain, eport_title, rand_line, advisor/contact fields, and any confidential/footer composition) — not only Paragraph content. Consider normalizing/limiting domain length at snapshot/store boundary as defense-in-depth.

## Validation

- pytest -q tests/test_pdf_injection_probe.py --no-header -p no:warnings -x => 27 passed, 10 xfailed in 198.58s.
- Full-suite -x command required by lane (AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/ --no-header -p no:warnings -x) stopped at pre-existing/environmental failure before reaching probe tests: 	ests/test_adversarial.py::test_auth04_no_reset_tokens_exist fails with FileNotFoundError: [WinError 2] because sqlite3 CLI is not on PATH in this environment (reproduced standalone). Not caused by this lane's changes.
