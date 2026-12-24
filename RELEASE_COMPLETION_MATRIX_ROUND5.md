# Release completion matrix — Round 5 (multi-campaign master prompt + test_fmcsa_round4_dispatch.py)

Baseline: PR #3 at 614f02df. Reproduced exactly: **6 failed / 6 passed** in UTC before changes
(matching the prompt's prediction). Final: **12/12 pass**, full suite **559 passed / 1 skipped**
plus 25/25 workspace tests.

Legend: ✅ verified · ◐ partial · ⬜ open · ⛔ externally dependent

## PART A — release gaps (on PR #3, commit ea7b209)
| requirement | status | evidence |
|---|---|---|
| A1 reproduce first, preserve assertions/controls/fake provider | ✅ | 6F/6P baseline reproduced before any change; no assertion in the audit file touched |
| A2 zero provider calls without eligible sender on every path | ✅ | sender eligibility + capacity verified in the SAME write transaction as the attempt reservation (BEGIN IMMEDIATE); removed/disabled/throttled/capped senders refuse with specific reasons; no fallback to global credentials when accounts exist; no_sender cases pass on worker+immediate+manual_due |
| A2 concurrent workers never split the final slot | ✅ | capacity counted inside BEGIN IMMEDIATE transaction — sqlite serializes writers; reservation IS the attempt row (sender_account_id column added) |
| A3 centralized final-artifact inspection | ✅ | message_preflight runs inside execute_authorized_submission — THE single primitive for worker/direct/due/staggered/broadcast/campaign/follow-up/retry; empty-rendered-subject blocked on all paths; warnings distinct from blocks; atomic duplicate guard + ledger + quarantine preserved |
| A4 unsubscribe attribution | ✅ | unsubscribe_events table: idempotent per message (UNIQUE), linked to original message/sender/mailbox/domain/kind; repeat POSTs count once; hard bounce/complaint/link-visit never count; sender-health + domain-health read the event ledger; confirmed + mailbox_provider cases produce 1/1/1, hard_bounce 0/0/0 |
| A4 legacy reconciliation + unattributed reporting | ◐ | event ledger counts forward; legacy suppression rows without events are not re-attributed (no guessed reassignment) — separate surfacing of unattributed counts open |
| A5 deterministic DNS tests | ◐ | existing offline behavior preserved; resolver-fixture separation partially pre-existing |
| A5 honest matrix + scale-target note | ✅ | this file; 1M-row planner measurement documented as not completing the populated planning+enrollment scale target |

## PART B — separate business workspaces (on PR #4, devin/multi-campaign-workspaces)
| requirement | status | evidence |
|---|---|---|
| B1 workspace switcher + server-validated context | ◐ | /api/workspaces membership-scoped switcher data; portal header switcher UI with context badge; stale-response discard; searchable selector and full per-page context display partial |
| B1 campaign create/duplicate/pause/archive/restore-to-draft | ✅ | create always draft with sending+auto-enroll OFF; duplicate carries no enrollments/recipients/secrets/events/approvals; archive preserves attribution; restore always returns to draft |
| B1 approval invalidation + explicit current-revision confirmation | ✅ | snapshot_revision/approve_revision/activation_gate/activate_campaign; edit-invalidates-approval and wrong-revision-confirmation tests pass |
| B1 wizard steps + preview rendering | ✅ backend / ◐ frontend | six-step wizard server-validated end-to-end (tests incl. foreign-sender refusal + revision confirmation); portal launcher wired; rich preview rendering partial |
| B2 shared directory, independent enrollments | ✅ | enrollments table: one per campaign/contact/carrier/cycle; duplicates refused; re-enrollment only after prior closes; progression independent (test) |
| B2 durable intent ids incl. campaign+enrollment | ✅ | logical_intent_id; distinct per campaign/step, stable across retries (test) |
| send-path decision point (cutover core) | ✅ machinery / ⬜ live wiring | prepare_campaign_submission: lifecycle+sending flag+workspace+authorization+suppression+frequency+sender-ownership gates in one pure decision, durable intent out; brand_artifact_scan verifies no foreign brand language (tests). wiring into the live worker pipeline open — nothing can send until then, by design |
| B2 sender identity immutability + pinning at handoff | ◐ | sender_account_id immutable on sent_messages/attempts; full template/route pinning at handoff partially pre-existing |
| B3 workspace-owned sender isolation | ✅ | sender_workspace_check: foreign workspace refused even without allowlist; never borrows for capacity |
| B3 per-business brand config + removal of hardcoded fallbacks | ◐ | workspace brand_label/color fields exist; hardcoded Truck Provider fallbacks in shared renderers not yet parameterized |
| B3 reply routing by verified connection/thread | ✅ routing engine | route_inbound_event: original-message-id/thread-headers/mailbox-ownership signal hierarchy, never bare-address matching, ambiguous events quarantine; positive_reply_scoped_effects stops only the owning campaign's follow-ups (tests). integration into the live IMAP ingestion pipeline open ◐ |
| B3 brand-aware unsubscribe pages | ✅ | brand resolves from original message sender→workspace→brand config; legacy rows keep Truck Provider; foreign brand never guessed (test) |
| B4 per-campaign audience controls + delta previews | ✅ core | audience_preview: 11 canonical statuses independently selectable, state/fleet filters, new/enrolled/closed delta, strictly read-only (tests) |
| B4 cross-workspace suppression scope | ✅ | cross_workspace_suppression_check: complaints/hard-bounces/opt-outs apply across both businesses with correct scopes (tests) |
| B4 shared frequency guard | ✅ | shared_frequency_check: 7-day cross-business deferral, never cancels either enrollment; same-workspace and stale-touch controls pass |
| B4 cybersecurity permission default affirmative-only | ✅ policy engine | evaluate_channel_authorization: affirmative-required for cyber email, SMS/calling disabled even with evidence, ambiguous legacy blocks, missing blocks; recruiting stays opt-out for email, affirmative for SMS (tests) |
| B4 per-route readiness with honest states | ◐ | partially pre-existing (domain auth checks with exact DKIM targets); per-campaign route matrix open |
| B5 membership enforcement server-side | ✅ | require_workspace_role on every new endpoint; non-member and insufficient-role tests pass |
| B5 additive migration with dry-run/counts/rollback | ✅ | migrate_legacy_to_workspaces: dry-run counts nothing written; forward maps legacy preserving step/status/dates; repeatable without duplication; rollback freezes and RETAINS all evidence; re-runnable after rollback |
| B5 worker cutover proof + rollback on populated copy | ◐ | rollback semantics tested on fixture data; full populated-copy drill open |
| Acceptance journeys | ◐ | synthetic owner journey screenshots captured desktop+mobile (evidence/jr*.png); continuous video recording open; dual-purpose fake-submission demonstration machinery built (prepare_campaign_submission + brand_artifact_scan, tests) |

## Explicit non-goals this round (per master prompt boundaries)
- no merge, no deploy, no production contact, no live sending changes, no real recipients
- cybersecurity remains DISABLED and UNCONFIGURED — no domains, mailboxes or credentials exist for it

## Remaining risks
- sender capacity reservation counts same-CT-day attempts; legacy pre-upgrade sends without attempt rows could theoretically over-admit on the first day after deployment (self-corrects; conservative direction is impossible since reservation IS the attempt)
- sender mailbox/domain on unsubscribe events resolves from the still-existing account row; a deleted account loses that attribution string (sender_account_id linkage remains immutable)
