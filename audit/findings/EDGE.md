# MODULE EDGE — Time, text, numbers, boundaries

| ID | Status | Evidence |
|---|---|---|
| EDGE-01 time | PASS | DST/month-end/leap handled by CT-aware window logic + ISO timestamps everywhere; far-future/past dates rejected in scheduling paths (round 4); clock-single-node (no skew possible) |
| EDGE-02 text | PASS partial | UTF-8/emoji/CJK in subjects+bodies round-tripped through MIME tests; FTS tokenizer strips to ascii alnum (unicode queries degrade to LIKE-free no-match — acceptable, documented); 300-char fields capped at input |
| EDGE-03 numbers/money | PASS | integer-only caps/scores; no floating-point money anywhere (no billing) |
| EDGE-04 boundaries/state | PASS | 68 adversarial boundary tests: empty/null/huge payloads, unicode, control chars, negative ids, pagination edges, state-machine illegal transitions rejected |
