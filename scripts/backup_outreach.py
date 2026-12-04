#!/usr/bin/env python3
"""Daily backup of outreach.db: sqlite online backup -> gzip -> local rotation + S3 off-site copy."""
import gzip
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

DATA = Path("/home/ubuntu/fmcsa-lead-engine/data/outreach.db")
BKDIR = Path("/home/ubuntu/backups")
BUCKET = "fmcsa-outreach-backups"
REGION = "us-east-2"
KEEP_LOCAL = 14

def main() -> int:
    BKDIR.mkdir(exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    raw = BKDIR / f"outreach-{stamp}.db"
    src = sqlite3.connect(str(DATA))
    try:
        dst = sqlite3.connect(str(raw))
        with dst:
            src.backup(dst)
        dst.close()
    finally:
        src.close()
    gz = raw.with_suffix(".db.gz")
    with open(raw, "rb") as f_in, gzip.open(gz, "wb", compresslevel=9) as f_out:
        shutil.copyfileobj(f_in, f_out)
    raw.unlink()
    size_kb = gz.stat().st_size // 1024
    print(f"local backup: {gz.name} ({size_kb} KB)")

    backups = sorted(BKDIR.glob("outreach-*.db.gz"))
    for old in backups[:-KEEP_LOCAL]:
        old.unlink()
        print(f"rotated out: {old.name}")

    try:
        import boto3
        s3 = boto3.client("s3", region_name=REGION)
        try:
            s3.head_bucket(Bucket=BUCKET)
        except Exception:
            s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
            s3.put_public_access_block(
                Bucket=BUCKET,
                PublicAccessBlockConfiguration={"BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True},
            )
            print(f"created private bucket {BUCKET}")
        s3.upload_file(str(gz), BUCKET, f"daily/{gz.name}")
        print("uploaded to s3")
        objects = s3.list_objects_v2(Bucket=BUCKET, Prefix="daily/").get("Contents", [])
        objects.sort(key=lambda o: o["Key"])
        for obj in objects[:-30]:
            s3.delete_object(Bucket=BUCKET, Key=obj["Key"])
            print(f"s3 rotated: {obj['Key']}")
    except Exception as exc:
        print(f"S3 upload failed (local backup still valid): {type(exc).__name__}: {exc}")
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
