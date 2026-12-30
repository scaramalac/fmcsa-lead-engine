# Lane: PDF layout QA automation (round pdf-3)

You are a QA engineer for the FleetScore PDF reporting engine in this repository.
Work on branch `qwen/pdf-qa-layout` from origin/devin/pdf-report-engine. Do NOT create a PR.

The spec requires: no clipped text, no overlapping elements, no unexpected blank pages,
correct page numbering — verified programmatically where possible.

Your job:
1. Write tests in `tests/test_pdf_layout_qa.py` that render representative PDFs
   (excellent/good/average/poor/zero/perfect scores, long domains, missing branding)
   using pymupdf and assert: every text span is inside the page mediabox margins,
   no text span overlaps another by more than a small tolerance, no page is blank.
2. Run them, find real layout defects in `app/fleetscore/pdfreport/engine.py`,
   and document each with page numbers and screenshots in
   `docs/coordination/findings/pdf-layout-qa-YOURNAME.md`.
3. Do NOT fix the engine yourself — document precisely. Do not weaken assertions
   to make tests pass; if the engine violates the spec, the test must fail and the
   finding must be documented.

Synthetic fixtures only. Commit and push when done.
