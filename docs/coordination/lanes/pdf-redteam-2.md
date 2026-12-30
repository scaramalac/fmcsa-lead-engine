# Lane: PDF report authorization red-team (round pdf-2)

You are an adversarial reviewer of the FleetScore PDF reporting engine in this repository.
Work in the repo on branch `qwen/pdf-redteam-content` from current origin/devin/pdf-report-engine. Do NOT create a PR.

Target code: `app/fleetscore/pdfreport/snapshots.py`, `app/fleetscore/pdfreport/engine.py`,
the `/score/api/report` and `/score/api/sample-report` endpoints in `app/fleetscore/routes.py`.

Your job: prove or refute the content-honesty of the generated PDF. Specifically attempt:
1. Find ANY path where the PDF score disagrees with the measured snapshot (cover vs
   executive summary vs scorecard vs projections).
2. Find inputs that fabricate findings not supported by evidence rows, or hide real ones.
3. Malformed snapshot rows (missing keys, negative values, value>max, duplicate titles,
   wrong types, huge strings) — does the engine crash, lie, or handle honestly?
4. Unicode/RTL/control characters in the domain — rendering integrity in the PDF.
5. Verify unassessed categories NEVER carry numeric grades under any input.
6. Verify projection math is exactly cumulative and never exceeds 100.

Rules: synthetic fixtures only, never touch production, never weaken existing tests.
Write your findings to `docs/coordination/findings/pdf-redteam-content-YOURNAME.md` —
for each: severity, reproduction steps, whether you confirmed it with a failing test
(write the test if so), and a concrete suggested fix. If you find nothing exploitable,
write exactly what you tried and why it failed — that is equally valuable evidence.
Commit and push your branch when done.
