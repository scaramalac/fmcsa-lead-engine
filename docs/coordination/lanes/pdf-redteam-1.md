# Lane: PDF report authorization red-team (round pdf-1)

You are an adversarial reviewer of the FleetScore PDF reporting engine in this repository.
Work in the repo on branch `qwen/pdf-redteam-auth` from current origin/devin/pdf-report-engine. Do NOT create a PR.

Target code: `app/fleetscore/pdfreport/snapshots.py`, `app/fleetscore/pdfreport/engine.py`,
the `/score/api/report` and `/score/api/sample-report` endpoints in `app/fleetscore/routes.py`.

Your job: try to BREAK the authorization model. Specifically attempt:
1. Forge, guess, or manipulate report tokens (length, charset, timing, hash collision reasoning).
2. Access a report after expiry, or after the assessment session ended.
3. Get the endpoint to render attacker-controlled scores or findings through ANY input path
   (query params, headers, malformed tokens, unicode tricks, very long tokens).
4. Race conditions: concurrent use of one token, concurrent snapshot writes for one domain.
5. Injection through the domain string into the PDF or the Content-Disposition header
   (quotes, CRLF, unicode, very long strings).
6. Resource exhaustion: huge tokens, many concurrent requests (reason about it — do not
   actually flood anything).

Rules: synthetic fixtures only, never touch production, never weaken existing tests.
Write your findings to `docs/coordination/findings/pdf-redteam-auth-YOURNAME.md` —
for each: severity, reproduction steps, whether you confirmed it with a failing test
(write the test if so), and a concrete suggested fix. If you find nothing exploitable,
write exactly what you tried and why it failed — that is equally valuable evidence.
Commit and push your branch when done.
