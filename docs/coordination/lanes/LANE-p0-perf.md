# LANE P0-PERF — performance measurement + optimization report (fleet worker lane)

Scope: create `docs/coordination/P0_PERF_REPORT.md` ONLY. Do not modify any application file.

Task: analyze app/fleetscore/static/index.html, score.css, score.js, landing.js, book.html,
book.js on master (or branch devin/p0-landing-redesign if present) for performance against
the spec targets: LCP <= 2.5s, INP <= 200ms, CLS <= 0.1, Lighthouse 95+ across categories.

Document: (1) every render-blocking or heavy resource with byte sizes; (2) specific
optimization opportunities ranked by expected impact — each as a concrete, implementable
recommendation with the exact file and approximate location; (3) anything that would
regress if naively optimized (e.g. CSP constraints, the deferred-turnstile pattern);
(4) a measurement plan: how to verify CWV in production once deployed.

Constraints: analysis-only — no code changes. Branch oc/p0-perf-<worker>, PR --base master.
