# LANE P0-PERF — performance audit + measurement harness (fleet worker lane)

Scope: create `docs/coordination/P0_PERF_AUDIT.md` ONLY. Do not touch any other file.

Task: audit the FleetScore landing page for performance against the spec targets
(LCP <= 2.5s, INP <= 200ms, CLS <= 0.1, Lighthouse 95+). Read
app/fleetscore/static/index.html, score.css, score.js, landing.js and
app/fleetscore/routes.py on master.

Produce: (1) a static-analysis audit — every render-blocking resource, every large
asset, every layout-shift risk (images without dimensions, late-loading fonts, DOM
mutation patterns), every long-task risk in JS; (2) a concrete measurement harness
proposal: exact commands/scripts using free tooling (Lighthouse CLI, WebPageTest API,
or playwright + performance API) that could run in CI or locally to produce the
spec-required numbers at the spec viewport sizes; (3) a prioritized fix list ordered
by expected impact, each mapped to the exact file/line pattern causing it.

Never invent measurements — clearly separate measured facts (you may run the static
files locally with any python http server) from static-analysis predictions.

Branch: oc/p0-perf-<worker>, PR with --base master. Validation: file exists, audit
covers all four resources, harness is concrete enough to execute verbatim.
