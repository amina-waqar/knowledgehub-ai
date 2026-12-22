"""recover_uploads.py: reports by default, changes only what it was told to, deletes no documents."""
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

import models
import recover_uploads
from config import settings


@pytest.fixture
def world(db, make_user, tmp_path):
    user = make_user("alice")
    workspace = db.query(models.WorkspaceMember).filter_by(user_id=user.id).one().workspace_id
    uploads = tmp_path / "uploaded_files"
    uploads.mkdir()
    outside = tmp_path / "elsewhere.md"
    outside.write_text("must never be deleted")

    def add(status, minutes_old, name=None, path=None):
        file_path = path or (str(uploads / name) if name else None)
        if name:
            (uploads / name).write_text("kept for this upload")
        document = models.Document(
            title=f"{status}-{minutes_old}", type="runbook", status=status, workspace_id=workspace, file_path=file_path,
            uploaded_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_old),
        )
        db.add(document)
        db.commit()
        return document.id

    docs = {
        "abandoned": add("processing", 500, "abandoned.md"),
        "abandoned_outside": add("processing", 500, path=str(outside)),
        "running": add("processing", 2, "running.md"),
        "processed": add("processed", 900, "processed.md"),
        "failed": add("failed", 900, "failed-old.md"),
        "pending": add("pending", 900),
    }
    (uploads / "unreferenced-old.md").write_text("no document refers to this")
    old = time.time() - 3 * 3600
    os.utime(uploads / "unreferenced-old.md", (old, old))
    (uploads / "unreferenced-new.md").write_text("could belong to an upload in progress")
    return types_namespace(docs=docs, uploads=str(uploads), outside=outside, db=db)


def types_namespace(**kw):
    import types

    return types.SimpleNamespace(**kw)


def statuses(db):
    db.expire_all()
    return {d.id: d.status for d in db.query(models.Document)}


def test_report_only_changes_nothing(world):
    before = statuses(world.db)
    files = sorted(os.listdir(world.uploads))

    report = recover_uploads.recover(world.db, world.uploads, settings.STALE_PROCESSING_MINUTES)

    assert sorted(d["id"] for d in report["abandoned"]) == sorted([world.docs["abandoned"], world.docs["abandoned_outside"]])
    assert [os.path.basename(p) for p in report["unreferenced_files"]] == ["unreferenced-old.md"]
    assert report["marked_failed"] == [] and report["files_removed"] == []
    assert statuses(world.db) == before and sorted(os.listdir(world.uploads)) == files


def test_apply_marks_only_abandoned_documents_failed(world):
    before = statuses(world.db)

    report = recover_uploads.recover(world.db, world.uploads, settings.STALE_PROCESSING_MINUTES, apply=True)

    after = statuses(world.db)
    assert sorted(report["marked_failed"]) == sorted([world.docs["abandoned"], world.docs["abandoned_outside"]])
    assert after[world.docs["abandoned"]] == after[world.docs["abandoned_outside"]] == "failed"
    for name in ("running", "processed", "failed", "pending"):
        assert after[world.docs[name]] == before[world.docs[name]], f"{name} is untouched"
    assert len(after) == len(before), "no document row was deleted"
    assert report["files_removed"] == [] and "abandoned.md" in os.listdir(world.uploads), "files stay without the flag"


def test_remove_files_deletes_only_files_of_documents_it_just_marked_failed(world):
    recover_uploads.recover(world.db, world.uploads, settings.STALE_PROCESSING_MINUTES, apply=True, remove_files=True)

    left = set(os.listdir(world.uploads))
    assert "abandoned.md" not in left
    assert {"running.md", "processed.md", "failed-old.md", "unreferenced-old.md", "unreferenced-new.md"} <= left
    assert world.outside.exists(), "a path outside the upload directory is never touched"


def test_unreferenced_files_need_their_own_flag_and_must_be_old(world):
    recover_uploads.recover(world.db, world.uploads, settings.STALE_PROCESSING_MINUTES, apply=True, remove_files=True)
    assert "unreferenced-old.md" in os.listdir(world.uploads)

    recover_uploads.recover(
        world.db, world.uploads, settings.STALE_PROCESSING_MINUTES, apply=True, remove_unreferenced_files=True
    )

    left = set(os.listdir(world.uploads))
    assert "unreferenced-old.md" not in left
    assert "unreferenced-new.md" in left, "too recent: might belong to an upload in progress"
    assert {"running.md", "processed.md", "failed-old.md"} <= left, "files that documents refer to are kept"


def test_a_document_that_finished_since_the_report_is_left_alone(world, monkeypatch):
    real = recover_uploads.find_abandoned

    def stale_report(db, minutes):
        found = real(db, minutes)
        db.execute(models.Document.__table__.update().where(models.Document.id == world.docs["abandoned"]).values(status="processed"))
        db.commit()
        return found

    monkeypatch.setattr(recover_uploads, "find_abandoned", stale_report)

    report = recover_uploads.recover(world.db, world.uploads, 60, apply=True, remove_files=True)

    assert world.docs["abandoned"] not in report["marked_failed"]
    assert statuses(world.db)[world.docs["abandoned"]] == "processed"
    assert "abandoned.md" in os.listdir(world.uploads), "its file was not deleted"


def test_the_cli_is_report_only_unless_told_otherwise(world, monkeypatch, capsys):
    monkeypatch.setattr("database.SessionLocal", lambda: world.db)
    before = statuses(world.db)

    assert recover_uploads.main(["--upload-dir", world.uploads]) == 0

    out = capsys.readouterr().out
    assert "Report only" in out and "Abandoned documents" in out
    assert statuses(world.db) == before
    with pytest.raises(SystemExit):
        recover_uploads.main(["--remove-files"])
