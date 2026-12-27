# Integration decisions log — standalone component dispositions

## 2026-12-26

| component | decision | rationale |
|---|---|---|
| version_history.js | INTEGRATED (#153) | real gap, backend existed, browser-verified |
| inbox_filter_bar.js (QWEN-053) | NOT integrated | duplicates existing functional inbox filter bar (needs/sla_overdue/positive buttons already live and operator-tested); component retained as infrastructure |
| sequence step editor (QWEN-033) | superseded | reorder implemented directly in existing editor (#132) — component standalone |
| unsaved_guard.js (QWEN-048) | PENDING integration | real gap — template editor loses edits on navigation |
| step_preview.js (QWEN-058) | PENDING integration | real gap — campaign studio step preview |

Lesson for card-writing: audit existing surfaces before commissioning components (same class of mistake as the sequence editor). Filter-bar card should have been caught at card time.

## Uncertain-row resolution workflow (product gap, 3 live rows in prod)

Current design is deliberate: `uncertain` = provider handoff ambiguous, quarantined forever, never auto-retried (double-send risk outweighs silence). reconcile_window surfaces them as exceptions but mutates nothing.

Proposed resolution path (needs Stan sign-off — sending logic):
1. Operator-visible uncertain queue surface (count badge + list with age/lead/last error class)
2. Per-row operator actions: "mark sent — provider confirmed" / "mark failed — redrive as new row" / "cancel"
3. Redrive NEVER reuses the ambiguous row: fresh queue row with new logical identity, original stays cancelled-terminal — audit trail preserved
4. Auto-escalation: rows uncertain > 72h surface in the operator alert strip alongside positive-unworked
No auto-resolution ever: SES gives no retroactive per-message confirmation channel we can trust for this purpose.
