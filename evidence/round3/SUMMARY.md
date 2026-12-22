# Round-3 evidence summary

- exact SHA under test: cd2eb56a4de1f1002c31d8648e72d96eff5262f7
- baseline reproduced before fixing: 14 failed / 3 passed (matches the audit exactly)
- final: 478 passed / 1 skipped in each of UTC, America/Los_Angeles, America/New_York — zero failures
- 17/17 delivery-path cases pass; 26/26 original regression cases pass; 14/14 round-2 release cases pass
- skip rationale: 1 pre-existing skip (environment-dependent SMS integration test, unchanged since before the audit)
- files: delivery_paths_results.txt, concurrency_and_import_results.txt, redacted_traces.txt
- redacted traces use only synthetic fixture data (example.com, fake provider), no live data or secrets
