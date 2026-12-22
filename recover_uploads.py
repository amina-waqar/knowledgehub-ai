"""
Tidy up after an upload that was interrupted by a crash.

Run it yourself, by hand. Nothing runs it automatically, and by default it only
reports what it finds:

    python recover_uploads.py                     # report only
    python recover_uploads.py --apply             # mark abandoned documents as failed
    python recover_uploads.py --apply --remove-files
                                                   # ... and delete the files kept for them
    python recover_uploads.py --apply --remove-unreferenced-files
                                                   # delete files that no document refers to

What counts as abandoned
------------------------
A document whose status is still "processing" more than --older-than-minutes
(default STALE_PROCESSING_MINUTES, 60) after it was uploaded. An upload that is
really running finishes in far less time, so this means the process died. Such a
document already stops counting toward the workspace's document quota without
anyone running this; applying only makes its status say what happened.

What it never does
------------------
 - It never deletes a document row, log entry or chunk.
 - It never touches documents that are processed, pending or already failed.
 - --remove-files only deletes the file of a document it has just marked failed
   in this run, and only inside the upload directory.
 - --remove-unreferenced-files only deletes files in the upload directory that no
   document row refers to and that are older than --older-than-minutes, so a
   file belonging to an upload in progress is left alone.

The database is the one in DATABASE_URL and the directory the one in UPLOAD_DIR
(or --upload-dir). Set both for the same installation: files that the database
does not know about count as unreferenced. Take a backup first if it matters.
"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

import models
from config import settings


def _aware(moment: Optional[datetime]) -> Optional[datetime]:
    if moment is not None and moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def _inside(directory: str, path: str) -> bool:
    directory, path = os.path.realpath(directory), os.path.realpath(path)
    return os.path.commonpath([directory, path]) == directory and path != directory


def find_abandoned(db: Session, older_than_minutes: float, now: Optional[datetime] = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=older_than_minutes)
    rows = db.execute(
        select(
            models.Document.id, models.Document.workspace_id, models.Document.type,
            models.Document.title, models.Document.uploaded_at, models.Document.file_path,
        ).where(models.Document.status == "processing")
    ).all()
    return [
        {
            "id": row.id, "workspace_id": row.workspace_id, "type": row.type, "title": row.title,
            "uploaded_at": row.uploaded_at, "file_path": row.file_path,
            "file_exists": bool(row.file_path and os.path.exists(row.file_path)),
        }
        for row in rows
        if row.uploaded_at is not None and _aware(row.uploaded_at) < cutoff
    ]


def find_unreferenced_files(db: Session, upload_dir: str, older_than_minutes: float) -> list[str]:
    if not os.path.isdir(upload_dir):
        return []
    referenced = {
        os.path.realpath(path)
        for path in db.scalars(select(models.Document.file_path).where(models.Document.file_path.is_not(None)))
    }
    cutoff = time.time() - older_than_minutes * 60
    found = []
    for name in sorted(os.listdir(upload_dir)):
        path = os.path.join(upload_dir, name)
        if os.path.isfile(path) and os.path.realpath(path) not in referenced and os.path.getmtime(path) < cutoff:
            found.append(path)
    return found


def recover(
    db: Session,
    upload_dir: str,
    older_than_minutes: float,
    apply: bool = False,
    remove_files: bool = False,
    remove_unreferenced_files: bool = False,
) -> dict:
    """Returns what was found and, when applying, what was done."""
    abandoned = find_abandoned(db, older_than_minutes)
    unreferenced = find_unreferenced_files(db, upload_dir, older_than_minutes)
    report = {"abandoned": abandoned, "unreferenced_files": unreferenced, "marked_failed": [], "files_removed": []}
    if not apply:
        return report

    for document in abandoned:
        # Only if it is still processing: it may have finished since the report was built.
        done = db.execute(
            update(models.Document)
            .where(models.Document.id == document["id"], models.Document.status == "processing")
            .values(status="failed")
        )
        db.commit()
        if done.rowcount != 1:
            continue
        report["marked_failed"].append(document["id"])
        path = document["file_path"]
        if remove_files and path and os.path.isfile(path) and _inside(upload_dir, path):
            os.remove(path)
            report["files_removed"].append(path)
    if remove_unreferenced_files:
        for path in unreferenced:
            if _inside(upload_dir, path):
                os.remove(path)
                report["files_removed"].append(path)
    return report


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Report, and optionally tidy up, abandoned uploads.")
    parser.add_argument("--apply", action="store_true", help="make changes (default: report only)")
    parser.add_argument("--remove-files", action="store_true", help="with --apply: delete the files of abandoned documents")
    parser.add_argument(
        "--remove-unreferenced-files", action="store_true", help="with --apply: delete files no document refers to"
    )
    parser.add_argument("--upload-dir", default=settings.UPLOAD_DIR, help="default: UPLOAD_DIR")
    parser.add_argument("--older-than-minutes", type=float, default=settings.STALE_PROCESSING_MINUTES)
    args = parser.parse_args(argv)
    if (args.remove_files or args.remove_unreferenced_files) and not args.apply:
        parser.error("--remove-files and --remove-unreferenced-files need --apply")

    from database import SessionLocal

    with SessionLocal() as db:
        report = recover(
            db, args.upload_dir, args.older_than_minutes, args.apply, args.remove_files, args.remove_unreferenced_files
        )

    print(f"Abandoned documents (processing for over {args.older_than_minutes:g} minutes): {len(report['abandoned'])}")
    for document in report["abandoned"]:
        kept = "file kept" if document["file_exists"] else "no file"
        print(f"  #{document['id']} workspace {document['workspace_id']} {document['type']} uploaded {document['uploaded_at']} ({kept})")
    print(f"Files in {args.upload_dir} that no document refers to: {len(report['unreferenced_files'])}")
    for path in report["unreferenced_files"]:
        print(f"  {path}")
    if args.apply:
        print(f"Marked failed: {report['marked_failed']}; files removed: {len(report['files_removed'])}")
    else:
        print("Report only. Nothing was changed. Add --apply to mark abandoned documents as failed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
