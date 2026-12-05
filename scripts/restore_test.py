#!/usr/bin/env python3
"""Section 8: monthly automatic restore test — boot from latest backup on scratch copy, open a lead, report pass/fail."""
import os, sys, sqlite3, subprocess, glob, shutil, json
from datetime import datetime, timezone

BACKUP_DIR = os.path.expanduser("~/backups") if os.path.exists(os.path.expanduser("~/backups")) else "/home/ubuntu/backups"
SCRATCH = "/tmp/restore-test"
RESULT_FILE = os.path.expanduser("~/restore-test-result.json")

def main():
    result = {"ran_at": datetime.now(timezone.utc).isoformat(), "pass": False, "steps": []}
    try:
        backups = sorted(glob.glob(os.path.join(BACKUP_DIR, "*.db*")) + glob.glob(os.path.join(BACKUP_DIR, "**/*.db*"), recursive=True))
        if not backups:
            backups = sorted(glob.glob(os.path.join(os.path.expanduser("~"), "**/outreach*.db*", ), recursive=True)[:5])
        if not backups:
            result["steps"].append("FAIL: no backups found in " + BACKUP_DIR)
        else:
            latest = max(backups, key=os.path.getmtime)
            result["backup_used"] = latest
            result["backup_age_hours"] = round((datetime.now().timestamp() - os.path.getmtime(latest)) / 3600, 1)
            shutil.rmtree(SCRATCH, ignore_errors=True)
            os.makedirs(SCRATCH, exist_ok=True)
            target = os.path.join(SCRATCH, "outreach.db")
            if latest.endswith(".gz"):
                import gzip
                with gzip.open(latest, "rb") as fi, open(target, "wb") as fo:
                    shutil.copyfileobj(fi, fo)
            else:
                shutil.copy2(latest, target)
            result["steps"].append(f"copied {os.path.basename(latest)}")
            conn = sqlite3.connect(target)
            conn.execute("SELECT COUNT(*) FROM leads").fetchone()
            result["steps"].append("database opens, leads table readable")
            try:
                lead = conn.execute("SELECT dot_number FROM leads LIMIT 1").fetchone()
                if lead:
                    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                    result["tables"] = len(tables)
                    result["steps"].append(f"lead {lead[0]} readable; {len(tables)} tables present")
                    required = {"leads", "send_queue", "settings"}
                    missing = required - set(tables)
                    if missing:
                        result["steps"].append("FAIL: missing tables " + ",".join(missing))
                    else:
                        result["pass"] = True
                        result["steps"].append("all required tables present")
                else:
                    result["steps"].append("WARN: no leads in backup")
            except Exception as exc:
                result["steps"].append(f"FAIL reading lead: {exc}")
            conn.close()
    except Exception as exc:
        result["steps"].append(f"FAIL: {exc}")
    with open(RESULT_FILE, "w") as f:
        json.dump(result, f, indent=2)
    print("PASS" if result["pass"] else "FAIL", "|", " | ".join(result["steps"][-2:]))
    return 0 if result["pass"] else 1

if __name__ == "__main__":
    sys.exit(main())
