#!/usr/bin/env python3
"""Daily backup of outreach.db: sqlite online backup -> gzip -> local rotation + S3 off-site copy."""
import gzip
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

DATA = Path("/home/ubuntu/fmcsa-lead-engine/data/outreach.db")
BKDIR = Path("/home/ubuntu/backups")
DOCS_DIR = Path("/home/ubuntu/fmcsa-lead-engine/data/lead_documents")
LEADS_DB = Path("/home/ubuntu/fmcsa-lead-engine/data/fmcsa_leads.db")
BUCKET = "fmcsa-outreach-backups"
REGION = "us-east-2"
KEEP_LOCAL = 14

logger = logging.getLogger(__name__)

def _passphrase() -> str:
    pw = os.environ.get("BACKUP_GPG_PASSPHRASE", "")
    if pw.strip():
        return pw.strip()
    envf = Path.home() / "fmcsa.env"
    if envf.exists():
        for line in envf.read_text().splitlines():
            if line.startswith("BACKUP_GPG_PASSPHRASE"):
                v = line.split("=", 1)[1].strip().strip('"').strip("'").strip()
                if v:
                    return v
    return ""


def _encrypt(path: Path, pw: str) -> Path:
    """AES256 symmetric-encrypt file in place via gpg; passphrase passed on fd 0
    (never on the command line, so it cannot leak via process listings).
    Fail-closed: if gpg fails or is missing, the plaintext source AND any partial
    .gpg are removed — plaintext never survives at rest (round n4 probe finding)."""
    final = path.with_name(path.name + ".gpg")
    out = _fresh_temp(final)
    try:
        subprocess.run(
            ["gpg", "--batch", "--yes", "--symmetric", "--cipher-algo", "AES256",
             "--passphrase-fd", "0", "--output", str(out), str(path)],
            input=pw.encode(), check=True, capture_output=True)
    except Exception:
        for victim in (path, out):
            try:
                victim.unlink()
            except OSError:
                pass
        raise
    try:
        os.replace(out, final)  # rename over a symlink never follows it (n5-04)
        path.unlink()
    except Exception:
        # fail-closed: a rename/unlink failure must not strand plaintext or a
        # plaintext-copy temp at rest (n5-04 OC-13 F2/F3)
        for victim in (path, out):
            try:
                victim.unlink()
            except OSError:
                pass
        raise
    return final


def _fresh_temp(target: Path) -> Path:
    """Unpredictable temp file in the target's dir for intermediate artifacts.
    Symlink attacks pre-create the PREDICTABLE final path; a random mkstemp name
    cannot be pre-created, and os.replace() renames over a symlink rather than
    following it — so victim files are never written through. (n5-04 OC-11/OC-12)"""
    import tempfile
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".bk-tmp-")
    os.close(fd)
    return Path(tmp)


def main() -> int:
    if "--help" in sys.argv or "-h" in sys.argv:
        print("Usage: python backup_outreach.py  # daily outreach.db backup to local+S3")
        return 0
    BKDIR.mkdir(exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    raw = _fresh_temp(BKDIR / "outreach.db")
    src = sqlite3.connect(str(DATA))
    try:
        dst = sqlite3.connect(str(raw))
        try:
            with dst:
                src.backup(dst)
            dst.close()
        except Exception:
            # fail-closed: a failed online backup must not leave the plaintext
            # copy at rest — .bk-tmp-* matches no rotation glob (n5-04 OC-13 F1)
            try:
                dst.close()
            except Exception:
                pass
            try:
                raw.unlink()
            except OSError:
                pass
            raise
    finally:
        src.close()
    gz_final = BKDIR / f"outreach-{stamp}.db.gz"
    gz = _fresh_temp(gz_final)
    try:
        with open(raw, "rb") as f_in, gzip.open(gz, "wb", compresslevel=9) as f_out:
            shutil.copyfileobj(f_in, f_out)
    except Exception:
        # fail-closed pre-encrypt: plaintext raw AND partial gz never survive a
        # disk-full/write failure (n5-04 OC-11 strict pin)
        for victim in (raw, gz):
            try:
                victim.unlink()
            except OSError:
                pass
        raise
    raw.unlink()
    try:
        os.replace(gz, gz_final)
    except Exception:
        # a failed rename strands the gzip'd plaintext temp — fail closed (n5-04 OC-13)
        try:
            gz.unlink()
        except OSError:
            pass
        raise
    gz = gz_final
    pw = _passphrase()
    if not pw:
        logger.error("BACKUP_GPG_PASSPHRASE unavailable — refusing plaintext backup; no backup written")
        gz.unlink()
        return 2
    gz = _encrypt(gz, pw)
    size_kb = gz.stat().st_size // 1024
    logger.info("local backup (encrypted): %s (%s KB)", gz.name, size_kb)

    # lead documents (operator-uploaded signed-carrier paperwork — irreplaceable)
    docs_dir = DOCS_DIR
    if docs_dir.exists() and any(docs_dir.iterdir()):
        import tarfile
        docs_gz_final = BKDIR / f"lead-docs-{stamp}.tar.gz"
        docs_gz = _fresh_temp(docs_gz_final)
        try:
            with tarfile.open(docs_gz, "w:gz") as tar:
                tar.add(str(docs_dir), arcname="lead_documents")
        except Exception:
            try:
                docs_gz.unlink()
            except OSError:
                pass
            raise
        try:
            os.replace(docs_gz, docs_gz_final)
        except Exception:
            try:
                docs_gz.unlink()
            except OSError:
                pass
            raise
        docs_gz = _encrypt(docs_gz_final, pw)
        logger.info("documents backup (encrypted): %s (%s KB)", docs_gz.name, docs_gz.stat().st_size // 1024)

    # fmcsa registry db — weekly (sundays); re-derivable from public data but slow
    leads_db = LEADS_DB
    if datetime.utcnow().weekday() == 6 and leads_db.exists():
        raw2 = _fresh_temp(BKDIR / "leads.db")
        src2 = sqlite3.connect(str(leads_db))
        try:
            dst2 = sqlite3.connect(str(raw2))
            try:
                with dst2:
                    src2.backup(dst2)
                dst2.close()
            except Exception:
                try:
                    dst2.close()
                except Exception:
                    pass
                try:
                    raw2.unlink()
                except OSError:
                    pass
                raise
        finally:
            src2.close()
        gz2_final = BKDIR / f"leads-{stamp}.db.gz"
        gz2 = _fresh_temp(gz2_final)
        try:
            with open(raw2, "rb") as f_in, gzip.open(gz2, "wb", compresslevel=6) as f_out:
                shutil.copyfileobj(f_in, f_out)
        except Exception:
            for victim in (raw2, gz2):
                try:
                    victim.unlink()
                except OSError:
                    pass
            raise
        raw2.unlink()
        try:
            os.replace(gz2, gz2_final)
        except Exception:
            try:
                gz2.unlink()
            except OSError:
                pass
            raise
        gz2 = _encrypt(gz2_final, pw)
        logger.info("registry backup (encrypted): %s (%s MB)", gz2.name, gz2.stat().st_size // 1024 // 1024)

    backups = sorted(BKDIR.glob("outreach-*.db.gz.gpg"))
    for old in backups[:-KEEP_LOCAL]:
        old.unlink()
        logger.info("rotated out: %s", old.name)
    for stale in BKDIR.glob(".bk-tmp-*"):
        # residue from a previous crashed/failed run — plaintext at rest otherwise (n5-04 OC-13)
        try:
            stale.unlink()
            logger.info("removed stale backup temp: %s", stale.name)
        except OSError:
            pass
    for legacy in sorted(BKDIR.glob("outreach-*.db.gz")) + sorted(BKDIR.glob("lead-docs-*.tar.gz")) + sorted(BKDIR.glob("leads-*.db.gz")):
        legacy.unlink()
        logger.info("removed legacy plaintext backup: %s", legacy.name)
    for old_docs in sorted(BKDIR.glob("lead-docs-*.tar.gz.gpg"))[:-KEEP_LOCAL]:
        old_docs.unlink()
        logger.info("rotated out: %s", old_docs.name)
    for legacy_leads in sorted(BKDIR.glob("fmcsa_leads-*.db.gz.gpg"))[:-2]:
        legacy_leads.unlink()
    for old2 in sorted(BKDIR.glob("leads-*.db.gz.gpg"))[:-4]:
        old2.unlink()
        logger.info("rotated out: %s", old2.name)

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
            logger.info("created private bucket %s", BUCKET)
        s3.upload_file(str(gz), BUCKET, f"daily/{gz.name}")
        logger.info("uploaded to s3")
        for extra in sorted(BKDIR.glob(f"lead-docs-{stamp}.tar.gz.gpg")) + sorted(BKDIR.glob(f"leads-{stamp}.db.gz.gpg")):
            s3.upload_file(str(extra), BUCKET, f"daily/{extra.name}")
            logger.info("uploaded %s", extra.name)
        objects = s3.list_objects_v2(Bucket=BUCKET, Prefix="daily/").get("Contents", [])
        objects.sort(key=lambda o: o["Key"])
        for obj in objects[:-30]:
            s3.delete_object(Bucket=BUCKET, Key=obj["Key"])
            logger.info("s3 rotated: %s", obj["Key"])
    except Exception as exc:
        logger.error("S3 upload failed (local backup still valid): %s: %s", type(exc).__name__, exc)
        return 1
    return 0

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.exit(main())
