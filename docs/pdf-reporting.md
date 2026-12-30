# PDF Reporting Engine — operator documentation

## What it is

Professional cybersecurity assessment reports generated server-side with open-source
ReportLab. Replaces the browser-generated 3-page PDF as the primary deliverable when
enabled; the browser PDF remains available as a fallback at all times.

## Enable / disable

Set the environment variable and restart the service:

```
PDF_ENGINE=reportlab
```

Any other value (or unset) disables every report endpoint — they return 404 — and the
customer surface hides the sample/download links automatically (the landing probes the
endpoint and hides dead links). No other rollback step is needed.

## Operator settings (Cyber workspace → PDF report settings)

Workspace-isolated panel. Fields left empty are simply omitted from reports — no
placeholders are ever printed. Every save creates a version entry (last 50 kept).

| field | effect |
|---|---|
| Report title | cover headline (default: Cybersecurity Assessment Report) |
| Brand line | cover top-left identity line |
| Advisor name / title | consultation-page signature |
| Business phone / contact email / website | consultation-page contact lines |
| Booking URL | the Book a Free Consultation button target — must be `https://`; should point at the video-first `/book` page |
| Score URL | the Review My Security Score button target — must be `https://` |
| Disclaimer | methodology-section addition |

Environment variables (`PDF_BRAND_LINE`, `PDF_REPORT_TITLE`, `PDF_ADVISOR_NAME`,
`PDF_ADVISOR_TITLE`, `PDF_BOOKING_URL`, `PDF_SCORE_URL`, `PDF_PHONE`, `PDF_EMAIL`,
`PDF_WEBSITE`, `PDF_DISCLAIMER`) provide defaults; workspace settings take precedence.

Preview links render sample reports (strong/average/poor synthetic fixtures) with the
current saved settings applied — exactly what customers receive.

## Security model (what operators should know)

- Reports render **only** from server-authorized assessment snapshots captured at
  scoring time. There is no way to supply scores or findings through any endpoint.
- Report access is a 256-bit random token, stored only as a SHA-256 hash, valid 30
  minutes, rate-limited per token (10 downloads / 10 min) and fleet-wide (120 / hour).
- Reports are generated in memory, never written to disk, marked noindex/no-store.
- The sample report is fixed deterministic content served from process cache — zero
  per-request CPU cost.
- Nothing is ever emailed or transmitted to third parties automatically.

## Deployment

Standard deployment: merge the PR, deploy with `scripts/deploy_production.sh`, set
`PDF_ENGINE=reportlab` in the production environment, restart, verify:

```
curl -s -o /dev/null -w "%{http_code}" https://<host>/score/api/sample-report   # 200
curl -s -o /dev/null -w "%{http_code}" -I https://<host>/score/api/sample-report # 200 (cheap probe)
curl -s -o /dev/null -w "%{http_code}" "https://<host>/score/api/report?token=forged"  # 403
```

## Rollback

Remove or change `PDF_ENGINE` away from `reportlab`, restart. All report endpoints
return 404; the landing hides its sample/report links within one page load; the
browser PDF is the only remaining path. No data migration involved — snapshot rows
in the score database expire within 30 minutes regardless.

## Performance (measured)

median generation 0.064s · p95 0.066s · file size ~66KB · 10 concurrent generations
completed in 0.69s wall on the development VM. Generation runs in worker threads —
the FastAPI event loop and the email engine are never blocked.
