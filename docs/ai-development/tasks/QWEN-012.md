# QWEN-012 — deliverability protection regression tests (OC-4)

| field | value |
|---|---|
| Task ID | QWEN-012 |
| Owner | OC-4 |
| Base commit SHA | `35954b991bfeefcedf2827ba7c8d84050562c87d` |
| Branch | `qwen/qwen-012-deliverability-protection-tests` |
| Allowed files | `tests/test_deliverability_protection.py` (new) ONLY |

## Coverage required (read app/ses.py per-domain auto-pause + domain health first)

1. per-domain auto-pause: when bounce rate for a recipient domain crosses the threshold,
   new sends to that domain defer — synthetic seeds, exact boundary (at threshold vs one past)
2. a domain BELOW threshold is not paused (positive control)
3. domain opt-out: a domain on the opt-out list never receives first touches or follow-ups
4. pause lift: when the pause condition clears, sends resume
5. bounce classification: hard bounce vs soft bounce vs complaint — verify the classifier's
   routing of each to the correct suppression/pause outcome with synthetic SES events

Rules: synthetic fixtures only, temp sqlite, deterministic (pin sending_policy where the
dispatch path consults it — see tests/test_workspace_campaigns.py for the established
monkeypatch pattern), never weaken tests.

## Validation

```
python -m pytest -q tests/test_deliverability_protection.py --no-header -p no:warnings
AWS_EC2_METADATA_DISABLED=true python -m pytest -q tests/ --no-header -p no:warnings
```

Handoff: draft PR with validation output. No merge.
