# LANE P0-COPYREVIEW — adversarial copy + claims review (fleet worker lane)

Scope: create `docs/coordination/P0_COPY_REVIEW.md` ONLY. Do not touch any other file.

Task: adversarially review every word of customer-facing copy in
app/fleetscore/static/index.html on master (the P0-redesigned landing page) as a
skeptical trucking-company owner AND as an FTC compliance reviewer.

Produce a table with one row per concern: exact quoted text, section, issue type
(unverifiable claim / hype / fake-urgency risk / confusing jargon / grammar /
unsubstantiated statistic / trust undermining), severity, and a concrete rewrite.
Pay special attention to: anything implying guaranteed outcomes, statistics without
sources, absolute claims ("never", "always", "guaranteed"), and anything a competitor
could screenshot to mock us. Verify the 8 threat scenarios and 17 FAQ answers are
factually defensible — flag any that need sources.

Also answer honestly: would YOU, as a fleet owner who received this cold email,
trust this page enough to enter your domain? List the top 5 trust-breakers and
top 5 trust-builders.

Branch: oc/p0-copyreview-<worker>, PR with --base master. Validation: file exists,
covers all 13 sections, trust assessment present.
