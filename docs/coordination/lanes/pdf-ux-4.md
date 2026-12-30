# Lane: report design critique (round pdf-4)

You are a senior cybersecurity-consulting report designer reviewing the FleetScore
PDF engine output in this repository. Work on branch `qwen/pdf-ux-review` from
origin/devin/pdf-report-engine. Do NOT create a PR.

Generate sample PDFs (see tests/test_pdf_report.py for fixture shapes; run the engine
with low/medium/high/zero/perfect scores), render pages with pymupdf, and critique
visual quality against top-tier consulting deliverables (think Big-4 security reports):
typography hierarchy, spacing, color use, information density per page, chart quality,
executive readability, print behavior.

Deliverable: `docs/coordination/findings/pdf-ux-review-YOURNAME.md` — a ranked list of
concrete, actionable improvements (each: what page, what defect, what change, why).
Be specific and ruthless, but implement nothing yourself. Commit and push when done.
