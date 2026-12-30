# Lane n5-01-compliance — Compliance-first adversarial probe (worker slot oc-c)

Base: current master HEAD. Branch: oc/n5-01-compliance-<your-worker-id>.

Attack the compliance-first redesign merged in PR #315 (app/ses.py ingest classification, both IMAP and S3 paths). Try to construct replies where real opt-out/negative language escapes suppression: split across subject+body, casing tricks, unicode homoglyphs, quoted-chain marker forgery, empty fresh text, whitespace tricks, nested quotes, multipart edge cases. Also attack the inverse: prove a genuinely positive reply never suppresses. Write strict behavioral tests pinning any escape you find. Files: tests/test_n5_compliance.py + docs/coordination/findings/n5-01-<worker>.md

Rules: synthetic fixtures only; never weaken existing tests; strict-xfail pins for confirmed vulnerabilities; paste real pytest output in your PR. Touch only your lane files. Open PR with --base master.
