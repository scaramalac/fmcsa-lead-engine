# n2-08 Report Analytics Accuracy Probe (OC-8)

- Lane: `docs/coordination/lanes/n2-08.md` (`origin/master`)
- Base: `7ae6d030bc872dfa784c082bebb5de0fd05185ff`
- Branch: `oc/n2-analytics-oc8` (note: requested name `oc/n2-analytics` is already attached to existing worktree `C:/agent-work/oc-n2-oc18`; used `-oc8` suffix to avoid collision)
- Mode: verify-only, no fixes, report only.
- Tests: `tests/test_n2_analytics.py` (10 passed)

## Scope / evidence

- Metric writer: `app/fleetscore/pdfreport/snapshots.py:101-116` (`record_metric`, `report_metrics` table DDL at `:43-49`).
- Real report path: `app/fleetscore/routes.py:305-400` (`/score/api/check` stores snapshot + counts; `/score/api/report` counts/guards/generates).
- Sample path: `app/fleetscore/routes.py:403-480` (`/score/api/sample-report`, fixed synthetic snapshot, no metric calls).
- CTA click: `app/fleetscore/booking.py:420-430` (`/book` records only when `src == "score"`).
- Operator surface: `app/cyber2027_api.py:821-868` (`GET /api/cyber2027/pdf-report-metrics`; lane text names `app/cyber2027.py` but endpoint is in `app/cyber2027_api.py`).

## Findings

### 1) Counter double-counting (sample vs real / real request path)
- **Sample report:** no double-count. `/score/api/sample-report` never calls `record_metric` (source inspection; probe confirms no `report_requests/downloads/generated/gen_ms_total` rows written). Evidence: `tests/test_n2_analytics.py::test_sample_report_does_not_increment_report_metrics`.
- **Real report requests inflated:** `record_metric("report_requests")` is called at `app/fleetscore/routes.py:365` before rate-limit checks (`_report_rate_ok()` at `:366`, `_token_rate_ok()` at `:368`) and before snapshot lookup (`load_snapshot(token)` at `:370`). Invalid/expired/rate-limited requests therefore increment `report_requests`. Evidence: `test_report_request_counted_before_rate_limit_or_snapshot_lookup`.
- **Generated/download counters:** `reports_generated`/`report_gen_ms_total` recorded only after successful generation (`:382-383`); `report_failures` on exception (`:385`); `report_downloads` recorded after generation (`:390`) before response return. No dedupe; repeated downloads of same valid token count again (consistent with request/download semantics, but not unique downloads).

### 2) CTA attribution correctness (`src=score` only?)
- **Correctly gated:** `/book` increments `cta_clicks` only when `src == "score"` (`app/fleetscore/booking.py:423-426`). Bare `/book`, empty `src`, other values (`email`), and different case (`Score`) do not count. Evidence: `test_cta_attribution_only_src_score`.
- **Double-count risk:** no dedupe/session guard; each `src=score` page load increments. Refresh/repeat visits overcount. Evidence: `test_cta_attribution_double_counts_on_refresh`.
- **Attribution scope:** counts page visits with `src=score`, not verified downstream conversions; endpoint name/field `cta_conversion = cta_clicks/assessments_completed` is a ratio of clicks to assessments, not booked/verified conversions.

### 3) Day-bucket boundary behavior (UTC vs business tz)
- **Observed:** buckets use UTC via `time.strftime("%Y-%m-%d", time.gmtime())` (`app/fleetscore/pdfreport/snapshots.py:104`).
- **Business tz:** project rule is America/Chicago for time math; metrics are not business-tz bucketed.
- **Matters:** yes at boundary. Example: `2026-12-30T00:30:00Z` is `2026-12-29 18:30:00` America/Chicago, but metric is stored under UTC day `2026-12-30`. Evidence: `test_day_bucket_uses_utc_not_business_tz`.
- **Also:** `record_metric` swallows all exceptions (`snapshots.py:113-114`), so metric write failures are silent.

### 4) Metrics endpoint workspace isolation
- **Auth:** unauthenticated request returns 401 (`_enforce`); confirmed by `test_metrics_endpoint_requires_auth`.
- **Workspace gate:** requires cyber-workspace viewer (`cyber_workspace_id` + `_enforce(conn, request, "viewer")`, `app/cyber2027_api.py:827-833`). A logged-in user who is not a cyber-workspace member gets 403. Evidence: `test_metrics_endpoint_workspace_isolation_non_cyber_user`.
- **Data scope is global, not workspace-scoped:** endpoint reads `SCORE_DB` `report_metrics` with no workspace filter; schema has no `workspace_id` (`snapshots.py:43-49`). Any authorized cyber viewer sees global totals across all assessments/reports. Evidence: `test_metrics_endpoint_returns_global_counters_no_workspace_scope`.
- **Risk:** no cross-workspace row leakage query exists because there is no workspace dimension; however metrics are fleet-global and not tenant-isolated by design.

### 5) `avg_generation_ms` math correctness
- **Formula:** `round(ms / gen) if gen else None` (`app/cyber2027_api.py:861-867`). No division-by-zero when `gen==0`.
- **Empty data:** returns `None` for `avg_generation_ms` and `cta_conversion`. Evidence: existing + probe tests.
- **Rounding:** uses Python `round()` (banker's rounding on .5). Example: `round(301/2)==150`. Result is integer.
- **Skew/inconsistency:** counters are independent rows incremented separately; if `report_gen_ms_total` exists but `reports_generated` is missing/zero, avg becomes `None` and ms total is hidden from the avg (though still visible in totals). Evidence: `test_avg_generation_ms_skew_when_components_out_of_sync`.
- **Denominator choice:** avg uses `reports_generated` count, not `report_requests`/`report_downloads`; this is reasonable but means failed requests/downloads do not affect avg.

## Validation

- `AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/test_n2_analytics.py --no-header -p no:warnings` → `10 passed`.

## Status

Verify-only lane complete; no product code fixed. No PR created.
