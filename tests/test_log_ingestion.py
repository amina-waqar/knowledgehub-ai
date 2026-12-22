"""
Log upload pipeline, end to end through /admin/upload.

Every test here runs on SQLite, and again on PostgreSQL when TEST_POSTGRES_URL
names an empty test database (the concurrency behaviour differs between them).
"""
import io
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import log_ingestion
import main
import models
from config import settings
from conftest import SAMPLE_LOG, SAMPLE_RUNBOOK, TEST_PASSWORD, login, upload
from database import Base
from ingest_fixtures import (  # noqa: F401  (fixtures are picked up by name)
    POSTGRES_URL, backend, counts, entries, extra_client, jsonl, run_concurrently, session_factory, team_with,
    temp_dir, workspace_id_of,
)

# Formats and stats

FORMATS = {
    "jsonl": (jsonl({"time": "2024-06-01T10:00:00Z", "level": "info", "msg": "a"}, {"level": 50, "msg": "b"}), "json"),
    "logfmt": (b'time=2024-06-01T10:00:00Z level=info msg="started" service=api\nlevel=error msg=boom\n', "logfmt"),
    "text": (SAMPLE_LOG, "text"),
    "python": (b"2024-06-01 10:00:00,123 - app.worker - ERROR - job failed\n2024-06-01 10:00:01,000 - app.worker - INFO - ok\n", "text"),
    "access": (
        b'127.0.0.1 - - [01/Jun/2024:10:00:00 +0000] "GET /health HTTP/1.1" 200 12\n'
        b'127.0.0.1 - - [01/Jun/2024:10:00:01 +0000] "POST /pay HTTP/1.1" 500 0\n',
        "access",
    ),
}


@pytest.mark.parametrize("name", FORMATS)
def test_supported_formats(client, db, admin_headers, name):
    content, expected_format = FORMATS[name]

    response = upload(client, admin_headers, f"{name}.log", content)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["format"] == expected_format
    assert body["status"] == "processed"
    stored = entries(db, body["id"])
    assert len(stored) == body["log_entries_created"] == body["ingest_stats"]["records"] >= 2
    assert all(entry.workspace_id == stored[0].workspace_id for entry in stored)


def test_stats_are_recorded_and_correct(client, db, admin_headers):
    content = SAMPLE_LOG + b"password=hunter2hunter2 token=abcdef123456abcdef\n"

    body = upload(client, admin_headers, "app.log", content, title="App log").json()

    document = db.get(models.Document, body["id"])
    stats = document.ingest_stats
    assert stats == body["ingest_stats"]
    assert stats["records"] == 5
    assert stats["blank_lines"] == 1
    assert stats["physical_lines"] == 6
    assert stats["levels"] == {"INFO": 1, "ERROR": 1, "WARN": 1, "UNKNOWN": 2}
    assert stats["redactions_total"] >= 2
    assert document.size_bytes == len(content) == body["size_bytes"]
    assert document.content_sha256 == body["content_sha256"]
    import hashlib

    assert document.content_sha256 == hashlib.sha256(content).hexdigest(), "hash is of the original bytes"
    assert document.original_filename == "app.log"
    assert document.file_path is None
    assert document.status == "processed"


def test_entries_get_their_fields(client, db, admin_headers):
    upload(client, admin_headers, "a.jsonl", jsonl({"time": "2024-06-01T10:00:00Z", "level": 50, "msg": "boom", "service": "api"}))

    (entry,) = entries(db)
    assert entry.level == "ERROR" and entry.message == "boom" and entry.service == "api"
    assert entry.parse_status and entry.timestamp.year == 2024


def test_service_form_field_is_the_default_service(client, db, admin_headers):
    response = client.post(
        "/admin/upload",
        headers=admin_headers,
        data={"title": "t", "service": "checkout-api"},
        files={"file": ("a.log", b"2024-06-01T10:00:00Z INFO hello\n", "text/plain")},
    )

    assert response.status_code == 201
    assert entries(db)[0].service == "checkout-api"


def test_utf8_bom_and_crlf_are_handled(client, db, admin_headers):
    content = b"\xef\xbb\xbf2024-06-01T10:00:00Z INFO first\r\n2024-06-01T10:00:01Z ERROR second\r\n"

    body = upload(client, admin_headers, "a.log", content).json()

    assert [entry.message for entry in entries(db)] == ["first", "second"]
    assert body["log_entries_created"] == 2


def test_nul_in_a_json_value_is_stored(client, db, admin_headers):
    """PostgreSQL text columns reject NUL, which used to fail the whole upload."""
    response = upload(client, admin_headers, "a.jsonl", jsonl({"level": "info", "msg": "a\u0000b"}))

    assert response.status_code == 201, response.text
    assert "\x00" not in entries(db)[0].message


# Rejected uploads

def refused(client, headers, content, filename="bad.log", **fields):
    return upload(client, headers, filename, content, **fields)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"   \n\n\t\n",
        b"\x00\x01\x02binary" * 50,
        b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n",
        b"PK\x03\x04" + b"\x00" * 100,
        b"\x89PNG\r\n\x1a\n" + b"x" * 100,
        bytes(range(128, 256)) * 20,
    ],
    ids=["empty", "whitespace", "nul-binary", "pdf-named-log", "zip", "png", "undecodable"],
)
def test_non_text_and_empty_files_are_rejected_and_leave_nothing(client, db, admin_headers, content):
    response = refused(client, admin_headers, content)

    assert response.status_code == 422, response.text
    assert counts(db) == (0, 0)


def test_extension_and_client_mime_are_not_trusted(client, db, admin_headers):
    response = client.post(
        "/admin/upload",
        headers=admin_headers,
        data={"title": "t"},
        files={"file": ("renamed.log", b"%PDF-1.4\n%binary", "text/plain")},
    )

    assert response.status_code == 422
    assert counts(db) == (0, 0)


def test_unsupported_extension_is_rejected(client, admin_headers):
    assert refused(client, admin_headers, b"x", filename="a.exe").status_code == 400
    assert refused(client, admin_headers, b"x", filename="a.json").status_code == 400


def test_oversized_file_is_rejected_while_streaming(client, db, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_LOG_UPLOAD_MB", 0.001)  # about 1 KB

    response = refused(client, admin_headers, b"2024-06-01T10:00:00Z INFO x\n" * 100)

    assert response.status_code == 413
    assert counts(db) == (0, 0)


def test_too_many_lines_is_rejected(client, db, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_LOG_LINES", 10)

    assert refused(client, admin_headers, b"a\n" * 11).status_code == 413
    assert refused(client, admin_headers, b"a\n" * 10).status_code == 201
    assert refused(client, admin_headers, b"a\n" * 9 + b"no newline at the end").status_code == 201


def test_invalid_metadata_is_rejected(client, admin_headers):
    assert upload(client, admin_headers, "a.log", SAMPLE_LOG, title="   ").status_code == 422
    assert upload(client, admin_headers, "a.log", SAMPLE_LOG, title="x" * 201).status_code == 422
    bad_service = client.post(
        "/admin/upload",
        headers=admin_headers,
        data={"title": "t", "service": "bad service!"},
        files={"file": ("a.log", SAMPLE_LOG, "text/plain")},
    )
    assert bad_service.status_code == 422


# Duplicates

def test_same_file_twice_in_one_workspace_is_a_conflict(client, db, admin_headers):
    first = upload(client, admin_headers, "a.log", SAMPLE_LOG)
    second = upload(client, admin_headers, "renamed.log", SAMPLE_LOG, title="Other title")

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["existing_document_id"] == first.json()["id"]
    assert counts(db) == (1, 4)


def test_same_file_in_different_workspaces_is_allowed(client, db, admin_headers, user_headers):
    assert upload(client, admin_headers, "a.log", SAMPLE_LOG).status_code == 201
    assert upload(client, user_headers, "a.log", SAMPLE_LOG).status_code == 201
    assert counts(db) == (2, 8)


def test_a_failed_upload_does_not_block_a_retry(client, db, admin_headers, monkeypatch):
    monkeypatch.setattr(log_ingestion, "insert_batch", lambda *a: (_ for _ in ()).throw(RuntimeError("disk")))
    assert upload(client, admin_headers, "a.log", SAMPLE_LOG).status_code == 500
    monkeypatch.undo()

    assert upload(client, admin_headers, "a.log", SAMPLE_LOG).status_code == 201


def test_concurrent_duplicate_uploads_store_one(session_factory, client, db, admin_headers):
    jobs = [lambda c: upload(c, admin_headers, "a.log", SAMPLE_LOG)] * 4

    responses = run_concurrently(session_factory, jobs)

    assert sorted(r.status_code for r in responses) == [201, 409, 409, 409], [r.text for r in responses]
    with session_factory() as check:
        assert counts(check) == (1, 4)


def test_database_constraint_is_the_final_authority(client, db, admin_headers, monkeypatch):
    """If the checks are bypassed (a race), the unique constraint still yields a clean 409."""
    first = upload(client, admin_headers, "a.log", SAMPLE_LOG).json()
    real = log_ingestion.find_duplicate
    calls = []

    def blind(session, workspace_id, sha):
        calls.append(1)
        return None if len(calls) <= 2 else real(session, workspace_id, sha)

    monkeypatch.setattr(log_ingestion, "find_duplicate", blind)
    response = upload(client, admin_headers, "again.log", SAMPLE_LOG)

    assert response.status_code == 409
    assert response.json()["existing_document_id"] == first["id"]
    assert len(calls) >= 3, "the constraint, not the checks, caught it"
    assert counts(db) == (1, 4)


def test_other_integrity_errors_are_not_reported_as_duplicates(client, db, admin_headers, monkeypatch):
    def broken(session, rows):
        raise IntegrityError("INSERT INTO log_entries (message) VALUES ('SECRET-PARAM-VALUE')", {}, Exception("NOT NULL constraint failed: log_entries.level"))

    monkeypatch.setattr(log_ingestion, "insert_batch", broken)
    response = upload(client, admin_headers, "a.log", SAMPLE_LOG)

    assert response.status_code == 500
    assert response.json() == {"detail": log_ingestion.GENERIC_FAILURE, "code": "upload_failed"}
    assert counts(db) == (0, 0)


# Quotas

def test_document_quota(client, db, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_DOCUMENTS_PER_WORKSPACE", 2)

    assert upload(client, admin_headers, "1.log", b"2024-06-01T10:00:00Z INFO one\n").status_code == 201
    assert upload(client, admin_headers, "guide.md", SAMPLE_RUNBOOK).status_code == 201, "runbooks count too"
    response = upload(client, admin_headers, "3.log", b"2024-06-01T10:00:00Z INFO three\n")

    assert response.status_code == 409
    assert "limit" in response.json()["detail"]
    assert counts(db)[0] == 2
    assert upload(client, admin_headers, "4.md", b"# another runbook\n\nsome words here\n").status_code == 409


def test_entry_quota_is_cumulative_and_rolls_back(client, db, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_LOG_ENTRIES_PER_WORKSPACE", 5)

    assert upload(client, admin_headers, "1.log", b"2024-06-01T10:00:00Z INFO a\n" * 3).status_code == 201
    response = upload(client, admin_headers, "2.log", b"2024-06-01T10:00:01Z INFO b\n" * 3)

    assert response.status_code == 409
    assert counts(db) == (1, 3), "the refused upload left no partial rows"


def test_quotas_are_per_workspace(client, db, admin_headers, user_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_DOCUMENTS_PER_WORKSPACE", 1)
    monkeypatch.setattr(settings, "MAX_LOG_ENTRIES_PER_WORKSPACE", 3)

    assert upload(client, admin_headers, "1.log", SAMPLE_LOG[:90]).status_code == 201
    assert upload(client, user_headers, "1.log", SAMPLE_LOG[:90]).status_code == 201


def test_concurrent_uploads_cannot_exceed_the_document_quota(session_factory, client, db, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_DOCUMENTS_PER_WORKSPACE", 2)
    jobs = [
        (lambda c, i=i: upload(c, admin_headers, f"{i}.log", f"2024-06-01T10:00:00Z INFO distinct {i}\n".encode()))
        for i in range(5)
    ]

    responses = run_concurrently(session_factory, jobs)

    assert sorted(r.status_code for r in responses) == [201, 201, 409, 409, 409], [r.text for r in responses]
    with session_factory() as check:
        assert counts(check)[0] == 2


def test_concurrent_uploads_cannot_exceed_the_entry_quota(session_factory, client, db, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_LOG_ENTRIES_PER_WORKSPACE", 10)
    jobs = [
        (lambda c, i=i: upload(c, admin_headers, f"{i}.log", f"2024-06-01T10:00:00Z INFO batch {i}\n".encode() * 4))
        for i in range(4)
    ]

    responses = run_concurrently(session_factory, jobs)

    assert sorted(r.status_code for r in responses) == [201, 201, 409, 409], [r.text for r in responses]
    with session_factory() as check:
        assert counts(check)[1] == 8


# Roles

@pytest.mark.parametrize("kind", ["log", "runbook"])
def test_role_matrix(client, db, make_user, user_headers, kind):
    team, headers = team_with(client, db, make_user, user_headers, ["admin", "member", "viewer"])
    filename, content = ("a.log", SAMPLE_LOG) if kind == "log" else ("a.md", SAMPLE_RUNBOOK)

    assert upload(client, headers["viewer"], filename, content).status_code == 403
    assert upload(client, headers["member"], filename, content).status_code == 403
    assert counts(db)[0] == 0
    assert upload(client, headers["admin"], filename, content).status_code == 201
    assert upload(client, headers["owner"], "other-" + filename, content + b"\nmore\n").status_code == 201


def test_non_members_cannot_upload_into_a_workspace(client, db, make_user, user_headers, other_user_headers):
    team, headers = team_with(client, db, make_user, user_headers, [])

    response = upload(client, {**other_user_headers, "X-Workspace-Id": str(team)}, "a.log", SAMPLE_LOG)

    assert response.status_code in (403, 404)
    assert counts(db) == (0, 0)


def test_upload_lands_in_the_selected_workspace_only(client, db, make_user, user_headers):
    team, headers = team_with(client, db, make_user, user_headers, [])
    document_id = upload(client, headers["owner"], "a.log", SAMPLE_LOG).json()["id"]

    assert db.get(models.Document, document_id).workspace_id == team
    assert client.get(f"/logs/{document_id}/summary", headers=user_headers).status_code == 404
    assert client.get(f"/logs/{document_id}/summary", headers=headers["owner"]).status_code == 200


# Atomicity

def test_failure_part_way_through_rolls_everything_back(client, db, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "INGEST_BATCH_SIZE", 2)
    real, calls = log_ingestion.insert_batch, []

    def flaky(session, rows):
        calls.append(len(rows))
        if len(calls) == 3:
            raise RuntimeError("disk full /secret/path")
        real(session, rows)

    monkeypatch.setattr(log_ingestion, "insert_batch", flaky)
    response = upload(client, admin_headers, "a.log", b"2024-06-01T10:00:00Z INFO line\n" * 10)

    assert calls == [2, 2, 2], "two batches were already written when it failed"
    assert response.status_code == 500
    assert response.json() == {"detail": log_ingestion.GENERIC_FAILURE, "code": "upload_failed"}
    assert counts(db) == (0, 0)


def test_batches_are_bounded(client, db, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "INGEST_BATCH_SIZE", 3)
    sizes, real = [], log_ingestion.insert_batch
    monkeypatch.setattr(log_ingestion, "insert_batch", lambda s, rows: (sizes.append(len(rows)), real(s, rows)))

    upload(client, admin_headers, "a.log", b"2024-06-01T10:00:00Z INFO line\n" * 8)

    assert sizes == [3, 3, 2]


# Temporary files

def spooled(temp_dir):
    return list(temp_dir.iterdir())


BIG_LOG = b"2024-06-01T10:00:00Z INFO " + b"x" * 2000 + b"\n"


def big_log(count=700):
    return BIG_LOG * count  # about 1.4 MB, past Starlette's 1 MB in-memory spool


def test_temp_files_are_removed_after_success(client, temp_dir, admin_headers):
    assert upload(client, admin_headers, "a.log", big_log()).status_code == 201
    assert spooled(temp_dir) == []


def test_temp_files_are_removed_after_validation_failure(client, temp_dir, admin_headers):
    assert upload(client, admin_headers, "a.log", b"\x00" + big_log()).status_code == 422
    assert spooled(temp_dir) == []


def test_temp_files_are_removed_after_a_processing_failure(client, temp_dir, admin_headers, monkeypatch):
    monkeypatch.setattr(log_ingestion, "insert_batch", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))

    assert upload(client, admin_headers, "a.log", big_log()).status_code == 500
    assert spooled(temp_dir) == []


def test_temp_files_are_removed_after_a_duplicate(client, temp_dir, admin_headers):
    upload(client, admin_headers, "a.log", big_log())
    assert upload(client, admin_headers, "b.log", big_log()).status_code == 409
    assert spooled(temp_dir) == []


def test_temp_files_are_removed_when_forbidden(client, temp_dir, user_headers, other_user_headers, make_user):
    team = client.post("/workspaces", headers=user_headers, json={"name": "T"}).json()["id"]
    headers = {**other_user_headers, "X-Workspace-Id": str(team)}

    assert upload(client, headers, "a.log", big_log()).status_code in (403, 404)
    assert spooled(temp_dir) == []


def test_no_original_log_file_is_kept(client, upload_dir, admin_headers):
    upload(client, admin_headers, "a.log", SAMPLE_LOG)
    assert list(upload_dir.iterdir()) == []


# Redaction and safe errors

SECRET = "hunter2hunter2-very-secret"


def test_stored_records_are_redacted(client, db, admin_headers):
    content = (
        f"2024-06-01T10:00:00Z ERROR login failed password={SECRET}\n"
        f'{{"level":"error","msg":"call","apiKey":"{SECRET}","service":"api"}}\n'
        f"2024-06-01T10:00:02Z INFO url https://user:{SECRET}@db.internal/x\n"
    ).encode()

    assert upload(client, admin_headers, "a.log", content).status_code == 201

    for entry in entries(db):
        assert SECRET not in (entry.message or "") + (entry.raw or "") + str(entry.attributes) + (entry.service or "")


def test_metadata_is_redacted(client, db, admin_headers):
    response = client.post(
        "/admin/upload",
        headers=admin_headers,
        data={"title": f"incident password={SECRET}", "service": f"token={SECRET}"},
        files={"file": (f"dump-password={SECRET}.log", SAMPLE_LOG, "text/plain")},
    )

    body = response.json()
    document = db.get(models.Document, body["id"]) if response.status_code == 201 else None
    assert SECRET not in response.text
    if document is not None:
        assert SECRET not in f"{document.title} {document.original_filename} {document.ingest_stats}"
        assert all(SECRET not in str(entry.service) for entry in entries(db))
    else:
        assert response.status_code == 422, "an invalid service is refused without echoing it"


def test_filename_keeps_no_folders_or_control_characters(client, db, admin_headers):
    response = client.post(
        "/admin/upload",
        headers=admin_headers,
        data={"title": "t\x07itle"},
        files={"file": ("..\\..\\etc/passwd\x00/app.log", SAMPLE_LOG, "text/plain")},
    )

    assert response.status_code == 201
    document = db.get(models.Document, response.json()["id"])
    assert document.original_filename == "app.log"
    assert "\x07" not in document.title


def test_errors_never_expose_internals(client, db, admin_headers, monkeypatch):
    def boom(session, rows):
        raise RuntimeError(f"SELECT * FROM secrets /srv/app/uploaded_files/x password={SECRET}")

    monkeypatch.setattr(log_ingestion, "insert_batch", boom)
    response = upload(client, admin_headers, "a.log", SAMPLE_LOG)

    assert response.status_code == 500
    assert response.json() == {"detail": log_ingestion.GENERIC_FAILURE, "code": "upload_failed"}
    assert SECRET not in response.text and "srv" not in response.text and "SELECT" not in response.text


def test_database_errors_are_not_exposed_or_logged_with_parameters(client, admin_headers, monkeypatch, caplog):
    from sqlalchemy.exc import DataError

    def boom(session, rows):
        raise DataError("INSERT INTO log_entries VALUES (?)", {"message": SECRET}, Exception("invalid input syntax"))

    monkeypatch.setattr(log_ingestion, "insert_batch", boom)
    with caplog.at_level("DEBUG"):
        response = upload(client, admin_headers, "a.log", SAMPLE_LOG)

    assert response.status_code == 500
    assert SECRET not in response.text
    assert SECRET not in caplog.text, "log content must not reach the server log through the exception"
    assert "invalid input syntax" not in caplog.text, "driver messages are never logged"
    assert "category=data_error" in caplog.text and "class=DataError" in caplog.text


# Lock contention and the concurrency gate

def test_lock_contention_is_a_503_not_a_500(client, session_factory, db, backend, admin_headers):
    user_workspace = workspace_id_of(db, "admin_user")
    holder = session_factory()
    try:
        if backend == "sqlite":
            holder.execute(text("BEGIN IMMEDIATE"))
        else:
            holder.execute(select(models.Workspace).where(models.Workspace.id == user_workspace).with_for_update())
        response = upload(client, admin_headers, "a.log", SAMPLE_LOG)
    finally:
        holder.rollback()
        holder.close()

    assert response.status_code == 503, response.text
    assert response.headers["retry-after"]
    assert response.json() == {"detail": log_ingestion.BUSY, "code": "busy"}
    assert counts(db) == (0, 0)
    assert upload(client, admin_headers, "a.log", SAMPLE_LOG).status_code == 201, "recovers once the lock is gone"


def test_gate_bounds_running_and_waiting():
    gate = log_ingestion.IngestionGate(running=1, waiting=1, timeout=0.2)
    entered, release = threading.Event(), threading.Event()
    results = {}

    def hold():
        with gate.slot():
            entered.set()
            release.wait(5)

    def wait_then_fail(name):
        try:
            with gate.slot():
                results[name] = "ran"
        except log_ingestion.IngestError as exc:
            results[name] = exc.status_code

    holder = threading.Thread(target=hold)
    holder.start()
    entered.wait(5)
    waiter = threading.Thread(target=wait_then_fail, args=("waiter",))
    waiter.start()
    while gate._waiting == 0:
        pass
    wait_then_fail("overflow")  # queue is full: refused at once
    waiter.join(5)  # times out
    release.set()
    holder.join(5)

    assert results == {"overflow": 503, "waiter": 503}
    with gate.slot():
        pass


def test_gate_503_reaches_the_client(client, admin_headers, monkeypatch):
    monkeypatch.setattr(log_ingestion, "gate", log_ingestion.IngestionGate(running=1, waiting=0, timeout=0.1))
    release, entered = threading.Event(), threading.Event()

    def hold():
        with log_ingestion.gate.slot():
            entered.set()
            release.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    entered.wait(5)
    try:
        response = upload(client, admin_headers, "a.log", SAMPLE_LOG)
    finally:
        release.set()
        thread.join(5)

    assert response.status_code == 503 and response.headers["retry-after"]


def test_parsing_does_not_block_the_event_loop(client, admin_headers, monkeypatch):
    """The pipeline runs in a worker thread, not on the event loop's own thread."""
    seen = []
    real = log_ingestion.ingest_log
    monkeypatch.setattr(
        log_ingestion, "ingest_log", lambda *a, **k: (seen.append(threading.current_thread()), real(*a, **k))[1]
    )

    assert upload(client, admin_headers, "a.log", SAMPLE_LOG).status_code == 201
    assert seen and seen[0] is not threading.main_thread()


# Runbooks keep working

def test_runbook_regression(client, db, admin_headers, upload_dir):
    response = upload(client, admin_headers, "guide.md", SAMPLE_RUNBOOK, title="DB runbook")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["type"] == "runbook" and body["chunk_count"] >= 1
    document = db.get(models.Document, body["id"])
    assert document.file_path and os.path.exists(document.file_path)
    assert document.original_filename == "guide.md" and document.size_bytes == len(SAMPLE_RUNBOOK)
    chunks = db.query(models.DocumentChunk).filter_by(document_id=document.id).all()
    assert chunks and all(c.workspace_id == document.workspace_id for c in chunks)
    results = client.get("/search/runbooks", headers=admin_headers, params={"query": "database timeouts"}).json()["results"]
    assert results


def test_runbook_content_must_match_its_extension(client, db, admin_headers):
    assert upload(client, admin_headers, "fake.pdf", b"just text, not a pdf").status_code == 422
    assert upload(client, admin_headers, "fake.md", b"\x00\x01\x02" * 100).status_code == 422
    assert upload(client, admin_headers, "empty.md", b"").status_code == 422
    assert counts(db)[0] == 0


def test_runbook_failure_is_marked_failed_and_the_file_removed(client, db, admin_headers, upload_dir, monkeypatch):
    def boom(text):
        raise RuntimeError("model exploded /srv/x")

    monkeypatch.setattr(main, "generate_embedding", boom)
    response = upload(client, admin_headers, "guide.md", SAMPLE_RUNBOOK)

    assert response.status_code == 500
    assert "exploded" not in response.text and "/srv" not in response.text
    assert [d.status for d in db.query(models.Document)] == ["failed"]
    assert list(upload_dir.iterdir()) == []


def test_runbook_upload_is_not_deduplicated(client, admin_headers):
    assert upload(client, admin_headers, "a.md", SAMPLE_RUNBOOK).status_code == 201
    assert upload(client, admin_headers, "b.md", SAMPLE_RUNBOOK).status_code == 201


def test_failed_runbook_does_not_leave_chunks_or_a_file_when_forbidden(client, db, user_headers, upload_dir, monkeypatch):
    monkeypatch.setattr(settings, "UPLOADS_REQUIRE_GLOBAL_ADMIN", True)

    assert upload(client, user_headers, "a.md", SAMPLE_RUNBOOK).status_code == 403
    assert list(upload_dir.iterdir()) == []
    assert db.query(models.DocumentChunk).count() == 0
