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

    # lead documents (operator-uploaded signed-carrier paperwork — irreplaceable)
    docs_dir = Path("/home/ubuntu/fmcsa-lead-engine/data/lead_documents")
    if docs_dir.exists() and any(docs_dir.iterdir()):
        import tarfile
        docs_gz = BKDIR / f"lead-docs-{stamp}.tar.gz"
        with tarfile.open(docs_gz, "w:gz") as tar:
            tar.add(str(docs_dir), arcname="lead_documents")
        print(f"documents backup: {docs_gz.name} ({docs_gz.stat().st_size // 1024} KB)")

    # fmcsa registry db — weekly (sundays); re-derivable from public data but slow
    leads_db = Path("/home/ubuntu/fmcsa-lead-engine/data/fmcsa_leads.db")
    if datetime.utcnow().weekday() == 6 and leads_db.exists():
        raw2 = BKDIR / f"leads-{stamp}.db"
        src2 = sqlite3.connect(str(leads_db))
        try:
            dst2 = sqlite3.connect(str(raw2))
            with dst2:
                src2.backup(dst2)
            dst2.close()
        finally:
            src2.close()
        gz2 = raw2.with_suffix(".db.gz")
        with open(raw2, "rb") as f_in, gzip.open(gz2, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)
        raw2.unlink()
        print(f"registry backup: {gz2.name} ({gz2.stat().st_size // 1024 // 1024} MB)")
        for old2 in sorted(BKDIR.glob("leads-*.db.gz"))[:-4]:
            old2.unlink()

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
        for extra in sorted(BKDIR.glob(f"lead-docs-{stamp}.tar.gz")) + sorted(BKDIR.glob(f"leads-{stamp}.db.gz")):
            s3.upload_file(str(extra), BUCKET, f"daily/{extra.name}")
            print(f"uploaded {extra.name}")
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
