# Send-volume inflow analysis — verified 2026-12-26 (production data)

## What's verified

- 1,438 sends in the last 24h (target: 2,000/day sustained)
- Today's midday "dead zone" (~10am-4pm PT, near-zero sends) is **the weekend policy
  working as configured**: today is Saturday — follow-ups are disabled on weekends,
  first-touches flow. The morning burst was first-touch sends draining the eligible
  first-touch pool (715 queued leads); once drained, nothing weekend-eligible remained.
- Lead availability is NOT the constraint on weekdays: 420 follow-up leads matured
  TODAY alone (423 total due right now), plus 715 never-contacted queued.
- Worker loop math (app/ses.py worker): 15s tick; enqueue_due_funnel_steps batch 6/tick
  (theoretical max 24/min), process_send_queue 3/tick (12/min = 720/hr), plus hourly
  budget pacing caps and the fair-tenant scheduler.
- The 6,245 "active" enrollments are all at step 0 with next_follow_up dates in the
  past — they are legacy-migration artifacts, deliberately owned by the legacy driver
  (see enqueue_due_enrollment_steps docstring). Current volume is driven by the legacy
  outreach_leads funnel, not the enrollment system.

## What this means for 2,000/day sustained (weekdays)

- Staging capacity (24/min theoretical) far exceeds the need (~83/hr average during
  the window) — the machinery CAN sustain it when eligible leads exist.
- The real weekday levers, in order of impact:
  1. **Eligible-pool depth**: the funnel needs enough leads maturing per day. 420/day
     maturing today is close to but below the 2000 target's needs when combined with
     first-touch inflow. Watch Monday's numbers — the first real weekday data point
     after the dead-zone-free analysis.
  2. **New-lead ingestion rate**: the 715 never-contacted pool depletes; sustained
     volume needs continuous FMCSA ingestion matching daily send volume.
  3. Frequency guard / suppression correctly caps per-recipient contact — expansion
     must come from NEW leads, not more touches per lead (deliverability-correct).

## What is NOT wrong

- No evidence of worker failure, starvation bug, or staging defect in today's pattern.
- The enrollment system's step-0 artifacts are by design (legacy ownership split).

## Open questions for operator decision

- Should weekend first-touch volume scale up (deeper first-touch pool use on weekends)?
- Target ingestion rate per day to sustain 2,000 sends/day long-term?
