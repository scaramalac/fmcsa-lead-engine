#!/bin/bash
# Production deploy with backup rotation. Run on the server: bash scripts/deploy_production.sh
set -e
cd "$(dirname "$0")/.."
STAMP=$(date +%Y%m%d-%H%M)
cp data/outreach.db "data/pre-deploy-backup-$STAMP.db"
# rotation: keep newest 3 uncompressed, gzip older uncompressed, delete gz older than 7 days
ls -t data/pre-deploy-backup-*.db 2>/dev/null | tail -n +4 | while read f; do gzip -5 "$f" 2>/dev/null || true; done
find data -name 'pre-deploy-backup-*.db.gz' -mtime +7 -delete 2>/dev/null || true
git fetch -q origin && git reset -q --hard origin/master
venv/bin/pip install -r requirements.txt
sudo systemctl restart fmcsa.service
sleep 4
systemctl is-active fmcsa.service
echo "tracebacks: $(sudo journalctl -u fmcsa.service --since '1 min ago' | grep -ci traceback || echo 0)"
