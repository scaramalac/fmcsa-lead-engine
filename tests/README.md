# Regression test suite — FMCSA Lead Engine

Guards every bug class found in the Dec 4 audit. Source-scanning tests verify the protective
code still exists; behavioral tests verify logic directly.

## Run

```bash
pip install pytest
python3 -m pytest tests/ -v
```

On the production server, the template-content test also runs (it skips locally without a DB):

```bash
cd ~/fmcsa-lead-engine
OUTREACH_DB=~/fmcsa-lead-engine/data/outreach.db venv/bin/python -m pytest tests/ -v
```

## What each test guards

| Test | Bug | Before-fix evidence |
|---|---|---|
| test_b3_spintax_* | B3 mangled spintax — literal pipes/braces in carrier-facing emails | old regex `\{([^{}]*\|[^{}]*)\}` can't match groups containing `{{variables}}`; fails structurally |
| test_b4_spintax_with_variables | B4 resolver couldn't handle variables inside groups | demonstrated against b912704~1 code |
| test_b5_unsubscribe_url_survives_render | B5 placeholder blanked → empty opt-out link in sent mail | before: `{{unsubscribe_url}}` removed at render; after: passthrough |
| test_b2_guard_keys_read_back | B2 digest/autoqueue/blacklist guards written but never read → digest spam, 7x funnel over-intake | scans source for written guard keys not read back |
| test_can_spam_postal_appended_every_send | CAN-SPAM: postal address required on every message, was first-touch-only | scans send_email for first_send gate |
| test_can_spam_templates_have_optout_language | template content compliance | runs on server against live template DB |
| test_suppression_rechecked_at_send_time | race: unsubscribed-after-enqueue still sent | scans process_send_queue for the re-check |
| test_unsub_get_requires_confirmation | link scanners (Proofpoint/Mimecast) mass-unsubscribing leads via GET prefetch | scans GET handler for direct perform_unsubscribe call |
| test_click_redirect_requires_valid_token | open redirect usable in phishing with portal domain | scans track_click |
| test_sqlite_wal_and_busy_timeout | locked-db write failures under concurrent load | scans connect() |
| test_b13_smart_case | FMCSA SHOUTING-CAPS names in subjects/bodies | behavioral |
