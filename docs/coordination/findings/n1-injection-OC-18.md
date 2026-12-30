# FleetScore PDF engine — dynamic content injection probe (OC-18)

Lane: `n1-03` (`oc/pdf-injection-b` @ `df2ef4f`). Verify-only: no production files modified.

## Method

`tests/test_pdf_injection_probe.py` writes synthetic assessment snapshots through
`store_snapshot()` (`app/fleetscore/pdfreport/snapshots.py:53`) and renders them end-to-end
via `GET /score/api/report` (`app/fleetscore/routes.py:357`) with `PDF_ENGINE=reportlab`.
Extracted text from every page is inspected with `pypdf` for C0 control chars, bidi
overrides, zero-width chars, markup execution, and size/page-count bounds.

Payload classes (injected separately into `domain` and into `rows[].status`):
control characters (`\x00-\x1f`), bidi overrides (`\u202a-\u202e`, `\u2066-\u2069`,
`\u200e/\u200f`), zero-width characters (`\u200b-\u200d`, `\ufeff`, `\u2060`), HTML tags
(`<b>`, `<script>`, `<a href>`), ReportLab markup (`<font color=red>`, `<br/>`, `<para>`,
`&amp;`), 10KB strings, Unicode RTL domain parts, and 200x CRLF newline floods.

Validation: `AWS_EC2_METADATA_DISABLED=true C:\Python314\python.exe -m pytest -q
tests/test_pdf_injection_probe.py --no-header -p no:warnings` → 18 passed in 92.64s.
No payload caused an exception, 500 response, or malformed PDF (all 9-10 pages,
`%PDF-` header, valid `PdfReader` parse).

## Confirmed leaks (unfixed, reported only)

1. **MEDIUM — Bidi overrides in `domain` survive into every page.**
   `engine.py:33` strips bidi overrides in `esc()`, but `domain` is drawn raw on the
   cover (`engine.py:257`: `c.drawString(..., snapshot["domain"])`) and in the
   per-page confidential footer (`engine.py:160` → `engine.py:125`). With
   `domain = "\u202eTRAC\u202c.example.com"`, extracted text on **all 10 pages**
   contains U+202E and U+202C (`test_known_leak_bidi_override_in_domain_survives_raw_canvas`).
   This permits visual spoofing of the assessed domain in the report. The `status`
   path is clean: `esc()` removes these overrides before `Paragraph` rendering.
   PDF metadata title (`engine.py:167`) also receives unescaped `domain`.

2. **MEDIUM — Zero-width characters survive both `domain` and `status`.**
   `esc()` (`engine.py:33`) does not cover U+200B, U+200C, U+200D, U+FEFF, U+2060.
   Injected zero-width chars appear in status-derived findings/scorecard text
   (pages 3-4) and on all pages via the raw `domain` canvas paths
   (`test_known_leak_zero_width_chars_survive_status_and_domain`). Invisible
   characters can alter rendered domain/identifier appearance (e.g. homograph
   spoofing) without changing visible text.

3. **LOW — C0 control characters in `domain` leak to the canvas.**
   `status` control chars are stripped by `esc()`, but raw `domain` drawing
   (`engine.py:257`, `engine.py:125`) passes `\x00-\x1f` to ReportLab; extracted
   text contains U+0000 glyphs (`test_known_leak_control_chars_in_domain_surface_as_nul`).
   No crash, but control bytes appear in the rendered PDF text layer.

## Confirmed inert / safe paths

- HTML and ReportLab markup injected into `status` or `domain` is escaped by `esc()`
  (`engine.py:34`) and rendered as literal text (`<script>alert(1)</script>`,
  `<font color=red>INJECT</font`); no `paraparser` errors, no markup execution.
- 10KB strings are bounded by `domain[:250]` (`engine.py:140`) and
  `status[:200]` (`models.py:138`) — no layout failure or oversized output.
- CRLF newline floods in `status` are collapsed/truncated safely; in `domain`
  they are drawn raw but bounded to 250 chars and never crash.
- RTL Unicode domain parts render without injected bidi control characters
  (ReportLab applies its own bidi shaping); download filename is sanitized by
  `routes.py:387` (`[^A-Za-z0-9.-]+` → `_`).
- Score honesty is unaffected: `build_report` recomputes `validate_rows` and
  `score_from_rows` (`engine.py:136-139`).

## Validation blocker (environment + pre-existing red on pinned base)

- `python3` is a Windows Store stub in this environment; the real interpreter with
  `reportlab`/`pypdf` installed is `C:\Python314\python.exe`, and `grep` for
  `tests/test_adversarial.py:1240` required `C:\Program Files\Git\usr\bin` on `PATH`.
- Full suite `-x` on pinned base `df2ef4f` stops at a pre-existing, unrelated failure:
  `tests/test_audience_fill.py::test_auto_fill_uses_warmup_effective_capacity`
  (`expected warmup-effective 8/day, got 12`) — reproduces with our probe file absent.
  `1 failed, 187 passed` at that stop point. No production code was modified to
  clear it (outside lane scope).
- All 18 new probe tests pass: `18 passed in 92.64s`.

## Recommendation (for Devin, not applied here)

Extend `esc()` (`engine.py:33`) to strip zero-width chars (`\u200b-\u200d`,
`\ufeff`, `\u2060`) and apply `esc()` (or a canvas-safe sanitizer) to `domain`
before cover `drawString`, footer `confidential`, and PDF metadata title.
