# MODULE AI — AI features (reply classifier)

| Sub-check | Status | Evidence |
|---|---|---|
| Prompt injection → actions | PASS | classifier output is label-only, word-boundary validated (hardened round 6-followup); no tool use, no agency — injection cannot send/export/delete anything; worst case = wrong label on own lead |
| Token-bomb DoS | PASS | input truncated before Anthropic call (verified round 6-followup) |
| Cross-tenant data leakage | N/A | single tenant; classifier sees only the one reply being classified |
| System-prompt leakage | PASS | output schema is one word — nothing to leak into |
| Untrusted-content boundary | PASS | reply text is data in the prompt, output validated; negative-reply auto-suppression is deterministic code, not LLM judgment |
