# n1 PDF fonts/print/accessibility verification (OC-15)

Lane card: `docs/coordination/lanes/n1-15.md` (origin/master). Verify-only; no product fixes.

## Scope checked
- `app/fleetscore/pdfreport/engine.py` (report build, Platypus/ReportLab)
- `app/fleetscore/pdfreport/theme.py` (DejaVu font registration)
- `app/fleetscore/pdfreport/widgets.py` (severity chips, gauge/radar/hbar)
- Generated PDF inspected via `pypdf` (fonts/resources/annotations/content streams) and `page.extract_text()`.

## Test added
- `tests/test_pdf_printaccess.py` (synthetic fixture, in-memory report build)

Coverage (heuristics documented inline in test docstring/comments):
1. **Fonts embedded (pypdf font inspection):** confirms embedded DejaVu/DVS font objects exist (`FontDescriptor` has `FontFile/FontFile2/FontFile3`). 
2. **Severity not color-only (text-label heuristic):** extracts text and asserts severity tokens (`CRITICAL/HIGH/MEDIUM/LOW`) appear and appear with finding IDs (`F-##` / `HIGH + CRITICAL` summary). Color chips in `widgets.chip()` also draw text labels (`String(...)`).
3. **No white-on-white text (heuristic):** scans content streams for white fill color used alongside text operators; allows white text only when page also paints non-white fill (dark/colored contrast regions like cover/header/chips). This is a stream-level heuristic, not full visual rendering.
4. **No external resource references:** asserts no `EmbeddedFiles`, no XObject `/URI`/`/F`/`/Subtype /External`, no font `/F` external refs, and no URI link annotations in default (no-branding) report. Separately confirms configured branding links appear only as explicit `https://` Link annotations.

## Findings

### DEFECT (xfail, strict) — unembedded base-14 font present
- Evidence: pypdf font inspection of generated report finds `/Helvetica` with no `FontFile/FontFile2/FontFile3` (unembedded base-14). Repro: build default report via `app.fleetscore.pdfreport.engine.build_report` and inspect page `/Resources/Font`.
- Code context: `theme.register_fonts()` registers/uses DejaVu (`DVS`/`DVS-Bold`) and widgets/styles mostly use `theme.FONT*`; however the final PDF still contains an unembedded Helvetica font object. This violates the spec requirement "all fonts embedded".
- Test: `test_all_fonts_embedded_including_base14` is `@pytest.mark.xfail(strict=True)` (reports only; no fix).

### Passes observed
- Embedded DejaVu/DVS project fonts present.
- Severity indications carry textual labels in extracted text (not color-only).
- No white-on-white text detected by heuristic.
- No external resource references / external file specs; default report has no URI annotations; configured links are explicit https annotations only.

## Validation
- `python -m pytest -q tests/test_pdf_printaccess.py` => `5 passed, 1 xfailed, 4 warnings in 60.60s (0:01:00)`
- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/ --no-header -p no:warnings -x` (required) => stopped after 1 failure on unrelated env/subprocess issue: `FAILED tests/test_adversarial.py::test_auth04_no_reset_tokens_exist - FileNotFoundError: [WinError 2] The system cannot find the file specified` (after 96 passed). Not caused by this lane (only the two allowed files added). New PDF print/access test passes/xfails as expected when run directly.

## Notes / limits
- "No white-on-white" is a content-stream heuristic (not pixel rendering). It can miss edge cases involving Form XObjects/complex color spaces; no such XObject external refs were found.
- Severity label check is text-extraction based (acceptable per lane card). It confirms textual labels exist; it does not prove visual contrast ratios.
