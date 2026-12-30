#!/usr/bin/env python3
"""Section 8: monthly automatic restore test — boot from latest backup on scratch copy, open a lead, report pass/fail."""
import glob
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

BACKUP_DIR = os.path.expanduser("~/backups") if os.path.exists(os.path.expanduser("~/backups")) else "/home/ubuntu/backups"
SCRATCH = "/tmp/restore-test"
RESULT_FILE = os.path.expanduser("~/restore-test-result.json")

def main():
    if "--help" in sys.argv or "-h" in sys.argv:
        print("Usage: python restore_test.py  # restore latest backup to scratch and verify")
        return 0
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
            workfile = latest
            if latest.endswith(".gpg"):
                passphrase = os.environ.get("BACKUP_GPG_PASSPHRASE", "")
                if not passphrase:
                    try:
                        for line in open(os.path.expanduser("~/fmcsa.env")):
                            if line.startswith("BACKUP_GPG_PASSPHRASE"):
                                passphrase = line.split("=", 1)[1].strip().strip('"').strip("'")
                    except Exception:
                        pass
                dec = os.path.join(SCRATCH, "decrypted.db.gz")
                subprocess.run(["gpg", "--batch", "--yes", "--decrypt", "--passphrase-fd", "0", "--output", dec, latest], input=passphrase.encode(), check=True, capture_output=True)
                workfile = dec
                result["steps"].append("gpg decrypt ok")
            if workfile.endswith(".gz"):
                import gzip
                with gzip.open(workfile, "rb") as fi, open(target, "wb") as fo:
                    shutil.copyfileobj(fi, fo)
            else:
                shutil.copy2(workfile, target)
            result["steps"].append(f"copied {os.path.basename(latest)}")
            conn = sqlite3.connect(target)
            conn.execute("SELECT COUNT(*) FROM outreach_leads").fetchone()
            result["steps"].append("database opens, outreach_leads table readable")
            # n3-06 finding fix: full integrity gate before accepting a backup as valid
            ic = conn.execute("PRAGMA integrity_check").fetchone()
            integrity_ok = bool(ic and ic[0] == "ok")
            if integrity_ok:
                result["steps"].append("integrity_check ok")
            else:
                result["steps"].append("FAIL: integrity_check " + (ic[0] if ic else "no result"))
            try:
                lead = conn.execute("SELECT dot_number FROM outreach_leads LIMIT 1").fetchone()
                if lead:
                    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                    result["tables"] = len(tables)
                    result["steps"].append(f"lead {lead[0]} readable; {len(tables)} tables present")
                    required = {"outreach_leads", "send_queue", "settings"}
                    missing = required - set(tables)
                    if missing:
                        result["steps"].append("FAIL: missing tables " + ",".join(missing))
                    elif not integrity_ok:
                        result["steps"].append("FAIL: tables present but integrity_check failed — backup rejected")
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
    # Script product: one-line pass/fail report for operators/cron logs.
    print("PASS" if result["pass"] else "FAIL", "|", " | ".join(result["steps"][-2:]))
    return 0 if result["pass"] else 1

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.exit(main())
