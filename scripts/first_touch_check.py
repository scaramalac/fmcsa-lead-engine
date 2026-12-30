"""first_touch_check.py — morning first-touch validation harness (read-only).

Run ON the production host after the first real sends go out:
    python3 scripts/first_touch_check.py [N]

Verifies the first N real sent messages (sent_messages table) for:
  1. No unrendered template placeholders in subject/body
  2. Unsubscribe mechanism present in body
  3. CAN-SPAM postal address present in body
  4. Campaign attribution present on every send
  5. No sends to blocklisted/unsubscribed recipients
  6. Queue health: pending backlog not erroring in bulk
NOTE: header-level checks (List-Unsubscribe header, SPF/DKIM alignment, exact
From domain) are NOT in the DB — verify those in the seed inboxes separately.
Prints PASS/FAIL per check; exit non-zero on any FAIL.
"""
import re
import sqlite3
import sys

DB = "/home/ubuntu/fmcsa-lead-engine/data/outreach.db"


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    conn = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    conn.row_factory = sqlite3.Row
    fails = []

    rows = conn.execute(
        "SELECT * FROM sent_messages ORDER BY id DESC LIMIT ?", (n,)
    ).fetchall()
    print("inspecting %d most recent sends" % len(rows))
    if not rows:
        print("FAIL: no sends found — either nothing went out (check send_queue) or wrong db")
        sys.exit(1)

    def report(name, bad, total):
        status = "PASS" if bad == 0 else "FAIL"
        print("%s: %s (%d/%d clean)" % (name, status, total - bad, total))
        if bad:
            fails.append(name)

    ph = [r["id"] for r in rows if re.search(r"\{\{[^}\n]{1,80}\}\}|\{\w[\w. -]{0,60}\}|%\(\w+\)s|\*\|[A-Z_]+\|\*", (r["subject"] or "") + (r["body"] or ""))]
    report("no unrendered placeholders", len(ph), len(rows))
    if ph:
        print("  offending send ids:", ph[:10])

    unsub = [r["id"] for r in rows if "unsubscribe" not in (r["body"] or "").lower()]
    report("unsubscribe mechanism in body", len(unsub), len(rows))
    if unsub:
        print("  offending send ids:", unsub[:10])

    addr = [r["id"] for r in rows if not re.search(
        r"\d{2,6}\s+\w+.{0,40}(st|ave|rd|dr|ln|blvd|road|street|avenue|suite|ste)\b",
        r["body"] or "", re.I) and "po box" not in (r["body"] or "").lower()]
    report("postal address present", len(addr), len(rows))
    if addr:
        print("  offending send ids:", addr[:10])

    unattributed = [r["id"] for r in rows if not r["campaign_id"] and not r["sequence_id"]]
    report("campaign/sequence attribution", len(unattributed), len(rows))

    # suppression re-check
    emails = [(r["recipient"] or "").lower() for r in rows if r["recipient"]]
    hits = []
    tables = [t[0] for t in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for st in ("blocklist", "phone_dnc"):
        if st not in tables:
            continue
        scols = [c[1] for c in conn.execute("PRAGMA table_info(%s)" % st)]
        ecol = next((c for c in scols if "email" in c.lower()), None)
        if not ecol:
            continue
        for e in emails:
            if conn.execute("SELECT 1 FROM %s WHERE lower(%s)=? LIMIT 1" % (st, ecol), (e,)).fetchone():
                hits.append(e)
    report("no blocklisted recipients", len(hits), len(rows))
    if hits:
        print("  blocklisted recipients hit:", hits[:5])

    # queue health snapshot
    q = dict(conn.execute(
        "SELECT status, COUNT(*) FROM send_queue GROUP BY status").fetchall())
    print("queue state:", {k: v for k, v in sorted(q.items())})
    err = q.get("error", 0) + q.get("failed", 0)
    total = sum(q.values()) or 1
    if err / total > 0.05:
        print("FAIL: error rate %.1f%% of queue" % (100 * err / total))
        fails.append("queue error rate")
    else:
        print("PASS: queue error rate %.1f%%" % (100 * err / total))

    print("RESULT:", "FAIL" if fails else "PASS", "-", len(rows), "sends inspected")
    print("REMINDER: verify List-Unsubscribe header + From alignment in seed inboxes — not in DB.")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
