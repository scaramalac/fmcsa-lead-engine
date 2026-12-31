"""Production remediation: recompute fit_category for every lead from its stored
freight_tags/exclusion_tags under the flatbed-only rules (operator directive Dec 31),
then cancel pending send_queue rows for leads that lost qualification.

Idempotent, batched, and dry-run by default — pass --apply to write.

The stored tags are the evidence; only the fit derivation changed, so reclassification
needs no external data. Rules (must match ingest.classify):
  exclusions non-empty          -> excluded
  name_flatbed in tags          -> high_confidence
  cargo_flatbed_strong|general  -> qualified
  otherwise                     -> unclassified
"""
import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime


def derive_fit(tags: list[str], exclusions: list[str]) -> str:
    if exclusions:
        return "excluded"
    if "name_flatbed" in tags:
        return "high_confidence"
    if "cargo_flatbed_strong" in tags or "cargo_flatbed_general" in tags:
        return "qualified"
    return "unclassified"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write changes (default dry-run)")
    ap.add_argument("--leads-db", default="data/fmcsa_leads.db")
    ap.add_argument("--outreach-db", default="data/outreach.db")
    ap.add_argument("--batch", type=int, default=5000)
    args = ap.parse_args()

    conn = sqlite3.connect(args.leads_db, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    cur = conn.execute("SELECT dot_number, freight_tags, exclusion_tags, fit_category FROM leads")
    changes = {}
    scanned = 0
    t0 = time.time()
    updates = []
    while True:
        rows = cur.fetchmany(args.batch)
        if not rows:
            break
        for dot, tags_j, exc_j, fit in rows:
            scanned += 1
            try:
                tags = json.loads(tags_j or "[]")
                exc = json.loads(exc_j or "[]")
            except Exception:
                continue
            new_fit = derive_fit(tags, exc)
            if new_fit != fit:
                changes[(fit, new_fit)] = changes.get((fit, new_fit), 0) + 1
                updates.append((new_fit, dot))
        if updates and args.apply:
            conn.executemany("UPDATE leads SET fit_category=? WHERE dot_number=?", updates)
            conn.commit()
            updates.clear()
    if updates and args.apply:
        conn.executemany("UPDATE leads SET fit_category=? WHERE dot_number=?", updates)
        conn.commit()
    print(f"scanned {scanned} leads in {time.time()-t0:.0f}s")
    for (old, new), n in sorted(changes.items(), key=lambda kv: -kv[1]):
        print(f"  {old} -> {new}: {n}")
    total_changed = sum(changes.values())
    print(f"total reclassified: {total_changed}" + ("" if args.apply else " (dry-run, nothing written)"))

    # queue cleanup: cancel pending first-touch/follow-up rows for leads that lost qualification
    out = sqlite3.connect(args.outreach_db, timeout=30)
    out.execute("PRAGMA busy_timeout=30000")
    lost = conn.execute(
        "SELECT dot_number FROM leads WHERE fit_category NOT IN ('qualified','high_confidence')"
    ).fetchall()
    lost_dots = [r[0] for r in lost]
    pending = out.execute("SELECT dot_number, count(*) FROM send_queue WHERE status='pending' GROUP BY dot_number").fetchall()
    pending_dots = {r[0]: r[1] for r in pending}
    hit = {d: n for d, n in pending_dots.items() if d in set(lost_dots)}
    print(f"pending queue rows for non-flatbed leads: {sum(hit.values())} across {len(hit)} leads")
    if args.apply and hit:
        marks = ",".join("?" * len(hit))
        out.execute(
            f"UPDATE send_queue SET status='cancelled', error='flatbed-only reclassification (operator directive Dec 31)', updated_at=datetime('now') WHERE status='pending' AND dot_number IN ({marks})",
            list(hit),
        )
        out.commit()
        print("queue rows cancelled")

    # sequence halt (operator directive Dec 31): non-flatbed leads already in a sequence
    # must stop advancing — the follow-up generator only advances statuses in
    # ('queued','follow_up','positive'), so moving them to 'unqualified' halts all future
    # follow-up generation in addition to the pending-row cancellation above.
    haltable = out.execute(
        "SELECT dot_number, status FROM outreach_leads WHERE status IN ('queued','follow_up','positive','contacted','new')"
    ).fetchall()
    lost_set = set(lost_dots)
    halt = [d for d, st in haltable if d in lost_set]
    print(f"sequence enrollments to halt for non-flatbed leads: {len(halt)}")
    if args.apply and halt:
        ts = datetime.now().isoformat(timespec="seconds")
        for i in range(0, len(halt), 500):
            chunk = halt[i:i + 500]
            marks = ",".join("?" * len(chunk))
            out.execute(
                f"UPDATE outreach_leads SET status='unqualified', notes=substr(coalesce(notes,'') || ' | flatbed-only halt Dec 31', 1, 500), updated_at=? WHERE dot_number IN ({marks}) AND status IN ('queued','follow_up','positive','contacted','new')",
                [ts, *chunk],
            )
            out.commit()
        print("sequence enrollments halted")
    conn.close()
    out.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
