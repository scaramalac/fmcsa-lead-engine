#!/bin/bash
# Production deploy with backup rotation. Run on the server: bash scripts/deploy_production.sh
set -e
cd "$(dirname "$0")/.."
STAMP=$(date +%Y%m%d-%H%M%S)
# rotate FIRST (disk-pressure ordering, 2026-12-30 disk-full incident): compress everything
# except the newest 2 before adding another ~1GB copy; gz files expire after 2 days —
# 7-day retention at our deploy cadence was itself the disk bomb.
ls -t data/pre-deploy-backup-*.db 2>/dev/null | tail -n +3 | while read f; do gzip -5 "$f" 2>/dev/null || true; done
find data -name 'pre-deploy-backup-*.db.gz' -mtime +2 -delete 2>/dev/null || true
cp data/outreach.db "data/pre-deploy-backup-$STAMP.db"
git fetch -q origin && git reset -q --hard origin/master
venv/bin/pip install -r requirements.txt
sudo systemctl restart fmcsa.service
sleep 4
systemctl is-active fmcsa.service
echo "tracebacks: $(sudo journalctl -u fmcsa.service --since '1 min ago' | grep -ci traceback || echo 0)"
