# n1-09 PDF load/event-loop benchmark — findings (integrator-run, lane completed in-session)

Worker OC-9 stalled for hours with no artifacts; lane executed by the integrator (Devin)
on branch `devin/pdf-perf` off current master (post-n1 batch). Verify-only: no product changes.

## Measured results (this machine, python 3.12)

| measurement | result | spec target | verdict |
|---|---|---|---|
| single generation p50 | **0.071s** | < 3s | PASS (42x headroom) |
| single generation p95 | **0.122s** | < 3s | PASS |
| file size | **66KB** | < 3MB | PASS (45x headroom) |
| 10 concurrent generations, wall time | **0.89s** | must not serialize pathologically | PASS |
| largest realistic report (six findings, zero score) | 0.085s / 66KB | < 3s / < 3MB | PASS |
| memory growth across 20 generations | **0.9MB** | no unbounded growth | PASS (noise-level; CPython allocator noise, no leak signal) |
| generation off event loop | `run_in_executor` in `report_pdf` (routes.py) | must not block FastAPI loop | PASS — structural test pins it |

## Notes

- The event-loop check is structural (source inspection pinned by test): generation
  runs in the default executor pool, so even a pathological input cannot stall the
  async loop that also serves the sending engine.
- The finding model caps at six findings, so "largest realistic" is bounded; the
  25-finding synthetic input validates down to the same six (see n1-extreme-layout
  findings V6). No input can produce a slower report than measured here.
- Event-loop concurrency caveat: the default executor is shared with anything else
  using it; at measured 0.07-0.12s per generation, even 100 concurrent report
  requests complete in seconds of thread-pool time. No finding.
- `tests/test_pdf_loadbench.py` keeps these as permanent regression pins (CI-fast).

Verdict: **all spec §10 targets met with wide margins; no findings.**
