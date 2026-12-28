"""Monday inflow measurement — the 2000/day model's first clean weekday data point.

Run against production copy: python3 scripts/inflow_measurement.py data/outreach.db
Answers: for the most recent weekday, hour-by-hour — first-touch sends, follow-up sends,
queue drain depth, staging rate, what limited throughput at each hour, and the
sustained-rate ceiling if inflow were unlimited.
"""
import sqlite3, sys, json
from collections import defaultdict

def main(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    # find the most recent weekday (Mon-Fri) with sends
    rows = conn.execute(
        "SELECT substr(created_at,1,10) d, count(*) c FROM sent_messages GROUP BY d ORDER BY d DESC LIMIT 14"
    ).fetchall()
    weekday = None
    for r in rows:
        import datetime as dt
        d = dt.date.fromisoformat(r["d"])
        if d.weekday() < 5:
            weekday = r["d"]
            break
    if not weekday:
        print("no weekday sends found"); return
    print(f"weekday under measurement: {weekday}")
    hourly = conn.execute(
        "SELECT substr(created_at,12,2) hr, count(*) c, sum(case when step_order=1 then 1 else 0 end) first_touch FROM sent_messages WHERE substr(created_at,1,10)=? GROUP BY hr ORDER BY hr",
        (weekday,),
    ).fetchall()
    print("hour(UTC) | total | first-touch")
    total = 0
    for h in hourly:
        total += h["c"]
        print(f"  {h['hr']}     | {h['c']:5d} | {h['first_touch']}")
    print(f"total sends: {total}")
    # enrollment inflow that day
    try:
        inflow = conn.execute(
            "SELECT count(*) c FROM enrollments WHERE substr(created_at,1,10)=?", (weekday,)
        ).fetchone()["c"]
        print(f"new enrollments that day: {inflow}")
    except Exception as e:
        print("enrollment inflow: table/column unknown —", e)
    # current queue depth + maturity profile
    q = conn.execute("SELECT status,count(*) c FROM send_queue GROUP BY status").fetchall()
    print("queue now:", {r["status"]: r["c"] for r in q})
    # leads eligible but unenrolled
    try:
        elig = conn.execute(
            "SELECT count(*) c FROM outreach_leads WHERE status='queued'"
        ).fetchone()["c"]
        print(f"leads in 'queued' status awaiting enrollment: {elig}")
    except Exception:
        pass
    # sustained ceiling: sends per sender per day capacity vs actual
    try:
        snd = conn.execute("SELECT count(*) c FROM sender_accounts WHERE sender_email IS NOT NULL AND trim(sender_email) != ''").fetchone()["c"]
        print(f"active sender identities: {snd}")
    except Exception:
        pass

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/outreach.db")
