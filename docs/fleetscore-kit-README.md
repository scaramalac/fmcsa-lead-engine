# Fleet domain score v2

Use START_HERE.txt as the priority instruction. This is a reviewable standalone FastAPI implementation for integration with the existing FMCSA project. It supersedes the previous browser-only implementation. No production services or accounts were changed.

## What is included

| Component | Current scope |
| --- | --- |
| Domain, mandatory unchecked consent, Cloudflare Turnstile | Client form plus server authorization, single-use state and a mandatory Siteverify response. Needs an approved origin and real credentials for staging. |
| Rate limits | Fixed-window rate limits in shared local SQLite. Initial defaults are tunable. Add edge controls and a shared atomic store before multi-host use. |
| Scoring | Six bounded public policy observations from a fixed resolver. No connections to the submitted website. No public penetration testing or broader host inventory. |
| Results | Scoring rules, observed status, point distribution, three suggested priorities when applicable, responsible roles and a three-page local PDF. No email collection. |
| Scope | Partial domain and email coverage. Website, brand, infrastructure and compliance are marked unassessed. No EFROS score equivalence. |
| Comparison | A private, local reader for a previously authorized EFROS v1.0 PDF summary. No public access, stored customer file or bundled results. |
| Campaign | Original copy-draft.json contains seven proposed revisions. No live emails, calls, HaloPSA or calendar changes. The app must supply the separate video-first /book page. |

## Layout and readiness

- score_v2/server.py contains create_app, an isolated service factory for an HTTPS ingress. Use a dedicated origin and do not apply its middleware to unrelated portal endpoints. The booking route is an existing or future application integration point.
- score_v2/policy.py contains the limited policy evaluator. This method reports published indicators. It does not implement a complete standards validator or reproduce any provider's methodology.
- score_v2/psl.json contains reformatted ASCII rules in ICANN and private groups from the Mozilla Public Suffix List distributed with OpenJDK. Preserve PUBLIC_SUFFIX_LICENSE.md and review list freshness before release. Internationalized domains are unsupported in this version.
- score_v2/static contains the live page. Do not serve the entire ZIP or package as web content. Never deploy the separate static preview file. It contains simulated data and no working external calls.

## Configuration

Configure the Turnstile widget in Managed mode restricted to the actual approved hostname. Use an HTTPS reverse proxy with a host allowlist, trusted-proxy rules, request size caps, rate limits and no direct public access to the origin. Avoid body logs, session replay, third-party analytics and logging verification responses. Confirm the privacy notice before launch. Set these values via private configuration, never a committed file.

| Variable | Meaning |
| --- | --- |
| SCORE_ORIGIN | Canonical lowercase HTTPS scheme and host only, with no trailing slash or port |
| TURNSTILE_SITE_KEY | Public widget key for the approved host |
| TURNSTILE_SECRET | Matching private key, from the secret store |
| SCORE_LIMIT_KEY | Separate high-entropy random secret of at least 32 characters shared by the service workers |
| SCORE_DB | Absolute path under a private writable directory outside static storage. One local file shared by workers on one machine. |

Use Python 3.11+ with the project's reviewed versions of FastAPI, HTTPX and Uvicorn. For an isolated reference server behind approved HTTPS ingress, the app factory is invoked with the following command.

    python -m uvicorn score_v2.server:create_app --factory --host 127.0.0.1 --no-access-log

The standalone factory rejects missing settings. Keep the main recruiting application independent of this feature. The demonstration uses synchronous short SQLite transactions suitable for a small single-host pilot only. Plan shared rate and replay controls for multiple machines, strict storage permissions and scheduled cleanup of expired rows even when traffic stops. The pseudonymous authorization record expires after 30 days with request-driven cleanup in this build. That period is a proposed default. It records an attestation, not proof of domain ownership.

## Testing

Use an isolated environment with the existing project dependencies, pypdf and Playwright with Chromium. Run from the unzipped project root.

    python -m unittest discover -s tests -v
    python tests/browser_check.py

Set CHROMIUM to an existing local Chromium executable if needed. Tests intercept the resolver, Turnstile and widget. The browser suite uses synthetic endpoint fixtures and the API suite exercises the FastAPI application through ASGI. These are distinct tests, not a live integrated run. Verify cookies, action, hostname, cData, timestamps, CSP, privacy, origin, quota limits and resolver availability on approved staging before launch. The test runner never needs a real secret. Review and lock dependencies with the project before production.

## Optional private report summary

Only in an isolated operator environment, for an authorized, trusted copy of an existing report. Never accept untrusted PDFs from the public. Run locally with a maintained installation of pypdf. The tool reads the cover and executive score summary of the supported v1.0 layout. It prints a private summary to the terminal. It performs no network requests. Avoid copying output to shared logs or marketing systems.

    python operator_tools/read_report.py /private/report.pdf --domain fleet.example

The domain comparison prevents accidental mix-ups. It does not authenticate the PDF or validate authority, freshness or integrity. Confirm the original with the provider. Never mix the historic six category values with the live public-policy estimate.
