# n2-09 findings — workspace isolation probe: cyber2027 API surface (OC-19)

**Verdict: API-layer isolation HOLDS. One latent cross-workspace merge defect
in the report-branding loader.** Method: empirical probe (TestClient, header-stubbed
identity, seeded ws1=truck-provider + ws2=cybersecurity memberships) against
`app/cyber2027_api.py` @ `7ae6d03`, branch `oc/n2-wsisolation`. Verify-only —
no production code changed. Repros are the named tests in
`tests/test_n2_wsisolation.py`. Synthetic fixtures only.

## What holds (verified)

Authorization is enforced server-side at the cyber boundary for every probed
endpoint: `_enforce` (`cyber2027_api.py:25-36`) 401s with no identity, resolves
the cybersecurity workspace by slug (fail-closed 503 on ambiguity, `:39-46`),
then `require_workspace_role` (`app/workspaces.py:404-413`, rank ladder `:120`).

| Caller | GET settings | POST settings | PDF preview | Metrics | Audience preview |
|---|---|---|---|---|---|
| unauthenticated | 401 | 401 | 401 | 401 | 401 |
| authenticated non-member | 403 | 403 | 403 | 403 | 403 |
| ws1 owner / ws1 viewer | 403 | 403 | 403 | 403 | 403 |
| cyber viewer | 200 | **403** | 200 | 200 | **403** (needs analyst, `:254`) |
| cyber analyst / recruiter | 200 | **403** (needs campaign_manager, `:789`) | 200 | 200 | 200 |
| cyber campaign_manager / owner | 200 | 200 | 200 | 200 | 200 |

- **Workspace A cannot touch B:** ws1 owner is denied everywhere, including with
  `?workspace=<cyber>` on the GET. Symmetrically the POST handler takes no
  workspace from the client at all (`:788-790`), and `workspace_id`/`workspace`/
  `wsid` payload fields are ignored by the field whitelist (`:717-718`) — a
  cyber manager aiming a payload at ws1 writes only `pdf_report_settings_w<cyber>`;
  the ws1 key is never created (`test_settings_post_workspace_id_payload_trick_ignored`).
- **Viewer cannot write:** viewer/analyst/recruiter all 403 on POST settings.
- **Unauthenticated reaches nothing:** 401 on all five endpoints
  (`test_unauthenticated_reaches_nothing`). Prod note: `current_email`
  additionally requires a valid @truckprovider.com cookie + allowlist
  (`app/google_auth.py:77-95`); `_enforce`'s 401 is a second layer.
- **Fail-closed workspace resolution:** renaming the cyber workspace out from
  under slug+name yields 503 for everyone incl. cyber owner
  (`test_cyber_workspace_unresolvable_fails_closed_503`).
- **Preview cannot be redirected:** `GET pdf-report-preview?workspace_id=<ws1>`
  still renders with cyber settings; the ws1-seeded advisor marker is absent
  from the PDF bytes (`test_pdf_preview_uses_cyber_settings_not_query_workspace`).

## B1 — DEFECT (latent, currently unreachable via the API): `load_operator_settings` merges settings across ALL workspaces

- Evidence: `app/fleetscore/pdfreport/snapshots.py:174` —
  `SELECT key, value FROM settings WHERE key LIKE 'pdf_report_settings_w%'`
  (no workspace predicate, no `ORDER BY`), then `merged.update(...)` per row
  (`:177-182`). The merged dict is stamped onto generated reports via
  `load_branding()` (`snapshots.py:150-151`, precedence over env), used at
  `app/fleetscore/routes.py:377` (real reports) and `:463` (public sample).
- Repro (`test_defect_load_operator_settings_merges_all_workspaces`): seed
  `w<cyber>={advisor:CyberAdvisor, phone}` , `w<ws1>={advisor:Ws1Advisor,
  phone:Ws1Phone, brand_line:Ws1Brand}`, `w999={advisor:W999Advisor, website}` →
  merged output contains ws1-only `brand_line`, w999 `website`, ws1 `phone`;
  `load_branding()` returns the ws1 phone over an env-set value. Shared-field
  winner is whichever row the unordered scan visits last (insertion order) —
  precedence is accidental, not policy.
- **Defect or intentional? Defect (latent).** The write/read pair in
  `cyber2027_api.py` is explicitly per-workspace (`_pdf_settings_key(wsid)`
  `:698-699`, exact-key `load_pdf_settings(conn, wsid)` `:702-710`, history keyed
  per-ws `:747`), i.e. the design intent is one settings row per workspace.
  The loader contradicts that design. Today it is *unreachable as a leak via
  the API* because the only writer always resolves the cyber workspace
  (`:788`), so exactly one `w<id>` settings row can exist through supported
  paths — merge == that row. It becomes a live cross-workspace branding bleed
  the moment any second workspace writes a `pdf_report_settings_w<id>` row
  (the key helper is already parameterised for that future). Fix direction
  (report-only): select the single cyber key (resolve slug like
  `cyber_workspace_id`) instead of the `LIKE` merge — Devin's call.

## B2 — LOW/info: metrics endpoint is cyber-gated but reports GLOBAL aggregates

- `report_metrics` has no workspace column (`snapshots.py:101-116` writers are
  dashboard-wide: `record_metric` from FleetScore routes) and the endpoint
  selects it unfiltered (`cyber2027_api.py:839-841`). A cyber viewer therefore
  sees totals spanning all report generation, not a cyber slice; there is no
  per-workspace breakdown to leak *from*, and no domains/tokens/content in the
  payload (asserted). Access is still correctly cyber-only (ws1/unauth denied).
  Repro: `test_metrics_cyber_gated_global_aggregate_characterisation`.

## B3 — LOW: settings history exposes editor emails to any cyber viewer

- GET settings returns last-10 `{at, actor}` history (`cyber2027_api.py:777-778`);
  a cyber *viewer* learns every editor's email. Intra-workspace only.
  Repro: `test_settings_history_exposes_editor_emails_to_cyber_viewer`.

## Robustness that holds in the loader

The `_history` key also matches the `LIKE` pattern, but its list-shaped JSON
fails `dict.update` and is skipped (`snapshots.py:179-182`); malformed JSON
rows are skipped; non-allowed/non-string fields are dropped (`:183-192`) —
`test_load_operator_settings_history_and_garbage_rows_skipped`.

## Validation

- New tests: `tests/test_n2_wsisolation.py` — **18 passed** (28 passed together
  with the existing `test_pdf_settings_api.py` + `test_pdf_metrics.py` suites).
- Full suite @ `7ae6d03` (card validation is "run your tests"; full run for the
  record): **2167 passed, 5 failed, 1 skipped, 13 xfailed** in 633s, via temp
  PATH shims (`python3`->python 3.14.5, Git grep) on this Windows host.
  All 5 failures are pre-existing/environmental and none is in this surface:
  warmup-capacity 8-vs-12/day (`test_audience_fill`, `test_workspace_readiness`),
  fleetscore_gate tmp-unlink `WinError 32` x2, and
  `test_pdf_loadbench::test_memory_stable_across_20_generations`
  (`ModuleNotFoundError: resource` — Unix-only stdlib module absent on Windows;
  fails identically in isolation). Production diff is empty (verify-only).
