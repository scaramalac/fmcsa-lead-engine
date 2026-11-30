#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 ingest.py --months 9 --scope full --refresh
