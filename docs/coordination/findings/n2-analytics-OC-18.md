# FleetScore report analytics accuracy probe (OC-18)

Lane: `n2-08`. Branch `oc/n2-analytics` @ `7ae6d03`. Verify-only: no production files modified.

## Method

`tests/test_n2_analytics.py` exercises `record_metric()` in
`app/fleetscore/pdfreport/snapshots.py:101`, the public report/book routes in
`app/fleetscore/routes.py` and `app/fleetscore/booking.py`, and the operator endpoint
`/api/cyber2027/pdf-report-metrics` in `app/cyber2027_api.py:821` (the card named
`app/cyber2027.py`, but the endpoint lives in `cyber2027_api.py`). Synthetic fixtures only.

Validation: `AWS_EC2_METADATA_DISABLED=true C:\Python314\python.exe -m pytest -q
tests/test_n2_analytics.py --no-header -p no:warnings` — all tests pass.

## Findings

### 1. MEDIUM — `report_requests` counts rejected/rate-limited requests (request vs delivery mismatch)
`app/fleetscore/routes.py:365` calls `record_metric("report_requests")` **before** the
rate checks (`:366-369`) and token validation (`:370-372`). Forged/expired tokens (403)
and 429s increment `report_requests`, while `reports_generated` / `report_failures` do
not. Verified by `test_invalid_and_rate_limited_requests_still_inflate_report_requests`:
two rejected calls leave `report_requests=2`, `reports_generated` and `report_failures` absent.
Consequence: `report_requests != reports_generated + report_failures`, so comparisons
against request volume overstate failures/abandonment.

### 2. LOW — `reports_generated` and `report_downloads` increment together on the same GET
`routes.py:382` and `:390` both increment by 1 for one successful `/score/api/report`
response. There is no separate download action; summing the two counters double-counts
report deliveries. Verified by `test_real_report_records_generated_and_downloads_once_each`.

### 3. LOW — `cta_clicks` is unauthenticated GET attribution on `src=score`
`app/fleetscore/booking.py:422-426` increments on `GET /book?src=score` only.
`/book?src=other` and `/book` are ignored; `/book/?src=score` also counts
(`test_cta_clicks_only_src_score_get_is_counted`). Legitimate score-page CTAs do use
`href="/book?src=score"` (`app/fleetscore/static/index.html:32,42`), so attribution
works for real clicks — but the counter is client-controllable and GET-triggered, so
prefetchers/crawlers or anyone appending `?src=score` inflate `cta_clicks` and
`cta_conversion` (`cyber2027_api.py:857-858`) without an assessment.

### 4. MEDIUM — day buckets and 30-day cutoff are UTC, not business timezone (America/Chicago)
`snapshots.py:104` uses `time.strftime("%Y-%m-%d", time.gmtime())` and
`cyber2027_api.py:838` computes `since` with `time.gmtime(...)`. For an instant
2026-12-29 02:30 UTC = 2026-12-28 20:30 America/Chicago, the metric is bucketed as
`2026-12-29` (`test_day_bucket_uses_utc_not_business_tz`). Evening business-day
traffic (18:00/19:00-23:59 local) lands on the next operator-facing date; the 30-day
window cutoff also shifts by up to 6 hours relative to local midnight. Totals are not
lost, but daily charts and day-level comparisons are off by one local day.

### 5. HIGH (design) — metrics endpoint is workspace-gated but the data has zero workspace isolation
`cyber2027_api.py:825-831` calls `cyber_workspace_id(conn)` and
`_enforce(conn, request, "viewer")`: unauthenticated → 401, non-member of the
cybersecurity workspace → 403 (`test_metrics_endpoint_auth_and_no_workspace_isolation`).
However `report_metrics` (`snapshots.py:43-48`) has only `(day, metric, count)` — no
`workspace_id` column — and the endpoint reads the entire global `SCORE_DB`
(`cyber2027_api.py:833-843`). Any cybersecurity viewer therefore reads fleet-wide
metrics from every workspace/public source sharing that DB; workspace A cannot be
separated from workspace B. This is a global analytics store behind a single-workspace
visibility gate, not per-workspace scoping.

### 6. MEDIUM — `SCORE_DB` default path mismatch hides metrics when env var is unset
`snapshots.py:24` defaults to `<cwd>/data/score.db`, while `cyber2027_api.py:833`
defaults to `<cwd>/score.db`. With `SCORE_DB` unset, `record_metric` writes to
`data/score.db` and the operator endpoint reads a different (usually nonexistent)
file, returning empty `totals` despite recorded data
(`test_score_db_default_path_mismatch_when_env_unset`).

### 7. CLEAN — sample/report counter separation and avg math
- `sample_report` imports `record_metric` at `routes.py:438` but never calls it; the
  cached `_SAMPLE_CACHE` path (`:445-451`) records nothing, so sample traffic does not
  inflate real metrics (`test_sample_report_does_not_record_any_metrics`).
- `record_metric` uses an atomic UPSERT `count = count + ?` (`snapshots.py:108-110`) —
  no conflict double-increment.
- `avg_generation_ms` uses Python 3 true division with a zero guard
  (`round(ms / gen) if gen else None`, `cyber2027_api.py:856`), so no integer-division
  loss and no division-by-zero on empty data
  (`test_avg_generation_ms_true_division_and_empty_guard`). Minor bias: each generation
  duration is floored to integer ms with `max(1, int(...))` at `routes.py:383`, so
  sub-ms renders are recorded as 1ms and the average skews slightly high.
