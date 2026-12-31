# LANE P0-COPYREVIEW — independent copy + compliance review (fleet worker lane)

Scope: create `docs/coordination/P0_COPY_REVIEW.md` ONLY. Do not modify any file.

Task: read app/fleetscore/static/index.html on branch devin/p0-landing-redesign (or master
if merged) with the spec's voice constraints. Flag every instance of: hype, fake urgency,
unverifiable claims, fabricated-implication, missing disclosures, unclear audience fit,
accessibility-hostile copy. For each: exact quote, why it violates, proposed rewrite.
Also verify: every FAQ answer is accurate against what the system actually does (read
app/fleetscore/routes.py, booking.py, policy.py) — flag any copy that overpromises
(e.g. what the score measures, privacy behavior, sharing behavior).

End with a verdict section: ship/no-ship per section (A-M) with blocking issues listed.

Branch oc/p0-copyreview-<worker>, PR --base master. Validation: verdicts for all 13 sections.
