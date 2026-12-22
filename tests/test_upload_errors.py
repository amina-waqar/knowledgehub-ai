"""
Machine-readable error codes, and failures that stay safe: nothing from a
driver message, SQL, parameters, failing rows, paths or exceptions reaches a
response or the application log.
"""
import logging

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DataError, IntegrityError, OperationalError

import log_ingestion
import main
from config import settings
from conftest import SAMPLE_LOG, SAMPLE_RUNBOOK, upload
from ingest_fixtures import backend, counts, session_factory, temp_dir  # noqa: F401

SECRET = "hunter2-SECRET-ROW-VALUE"


class FakePgError(Exception):
    """Shaped like a psycopg error: a SQLSTATE and a diag object, and a message that quotes the row."""

    def __init__(self, sqlstate, constraint=None):
        super().__init__(f'null value in column "message" violates not-null constraint\nDETAIL:  Failing row contains ({SECRET}, 7).')
        self.sqlstate = sqlstate
        self.diag = type("Diag", (), {"constraint_name": constraint})()


def raising(error):
    def boom(*args, **kwargs):
        raise error

    return boom


# Error codes

CODES = [
    ("duplicate", lambda c, h: (upload(c, h, "a.log", SAMPLE_LOG), upload(c, h, "b.log", SAMPLE_LOG))[1], 409, "duplicate_file"),
    ("empty", lambda c, h: upload(c, h, "a.log", b""), 422, "empty_file"),
    ("binary", lambda c, h: upload(c, h, "a.log", b"\x00" * 200), 422, "not_text"),
    ("title", lambda c, h: upload(c, h, "a.log", SAMPLE_LOG, title=" "), 422, "invalid_title"),
    ("pdf", lambda c, h: upload(c, h, "a.pdf", b"not a pdf"), 422, "not_pdf"),
    ("unsupported", lambda c, h: upload(c, h, "a.exe", b"x"), None, None),
]


@pytest.mark.parametrize("name, act, status, code", CODES, ids=[c[0] for c in CODES])
def test_error_codes(client, admin_headers, name, act, status, code):
    response = act(client, admin_headers)

    if status is None:
        assert response.status_code == 400
    else:
        assert response.status_code == status
        assert response.json()["code"] == code


def test_size_and_line_codes(client, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_LOG_UPLOAD_MB", 0.001)
    assert upload(client, admin_headers, "a.log", SAMPLE_LOG * 20).json()["code"] == "file_too_large"
    monkeypatch.setattr(settings, "MAX_LOG_UPLOAD_MB", 20)
    monkeypatch.setattr(settings, "MAX_LOG_LINES", 2)
    assert upload(client, admin_headers, "b.log", SAMPLE_LOG).json()["code"] == "too_many_lines"


def test_duplicates_and_quotas_have_different_codes(client, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_DOCUMENTS_PER_WORKSPACE", 1)
    first = upload(client, admin_headers, "a.log", SAMPLE_LOG)
    duplicate = upload(client, admin_headers, "a.log", SAMPLE_LOG)
    over_quota = upload(client, admin_headers, "b.log", SAMPLE_LOG + b"2024-06-01T10:50:00Z INFO other\n")

    assert first.status_code == 201
    assert duplicate.json()["code"] == "duplicate_file" and "existing_document_id" in duplicate.json()
    assert over_quota.json()["code"] == "document_quota_exceeded" and "existing_document_id" not in over_quota.json()
    assert duplicate.status_code == over_quota.status_code == 409, "same status, told apart by the code"


def test_entry_quota_code(client, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_LOG_ENTRIES_PER_WORKSPACE", 2)

    assert upload(client, admin_headers, "a.log", SAMPLE_LOG).json()["code"] == "entry_quota_exceeded"


def test_busy_code_when_the_ingestion_queue_is_full(client, admin_headers, monkeypatch):
    monkeypatch.setattr(log_ingestion, "gate", log_ingestion.IngestionGate(running=1, waiting=0, timeout=0.1))
    hold = log_ingestion.gate.slot()
    hold.__enter__()
    try:
        response = upload(client, admin_headers, "a.log", SAMPLE_LOG)
    finally:
        hold.__exit__(None, None, None)

    assert response.status_code == 503 and response.json()["code"] == "busy" and response.headers["retry-after"]


# Safe logging

DATABASE_ERRORS = [
    ("integrity", lambda: IntegrityError(f"INSERT ... VALUES ('{SECRET}')", {"message": SECRET}, FakePgError("23502", "log_entries_check"))),
    ("data", lambda: DataError(f"INSERT ... VALUES ('{SECRET}')", {"message": SECRET}, FakePgError("22021"))),
    ("operational", lambda: OperationalError("SELECT ...", {"p": SECRET}, FakePgError("08006"))),
]


@pytest.mark.parametrize("name, make", DATABASE_ERRORS, ids=[d[0] for d in DATABASE_ERRORS])
def test_database_errors_never_reach_the_response_or_the_log(client, admin_headers, monkeypatch, caplog, name, make):
    monkeypatch.setattr(log_ingestion, "insert_batch", raising(make()))
    with caplog.at_level(logging.DEBUG):
        response = upload(client, admin_headers, "a.log", SAMPLE_LOG)

    assert response.status_code == 500
    assert response.json() == {"detail": log_ingestion.GENERIC_FAILURE, "code": "upload_failed"}
    for text_ in (response.text, caplog.text):
        assert SECRET not in text_
        assert "Failing row" not in text_ and "INSERT" not in text_ and "violates" not in text_
    assert f"category={ {'integrity': 'integrity_violation', 'data': 'data_error', 'operational': 'database_unavailable'}[name] }" in caplog.text


def test_the_log_keeps_safe_diagnostic_detail(client, admin_headers, monkeypatch, caplog):
    error = IntegrityError("INSERT ...", {"m": SECRET}, FakePgError("23502", "log_entries_workspace_fk"))
    monkeypatch.setattr(log_ingestion, "insert_batch", raising(error))
    with caplog.at_level(logging.ERROR):
        upload(client, admin_headers, "a.log", SAMPLE_LOG)

    assert "sqlstate=23502" in caplog.text
    assert "constraint=log_entries_workspace_fk" in caplog.text
    assert "class=IntegrityError" in caplog.text and "log_ingestion.py:" in caplog.text


def test_free_text_is_never_logged_as_a_constraint_name(client, admin_headers, monkeypatch, caplog):
    error = IntegrityError("INSERT ...", {}, FakePgError("23502", f"name with spaces {SECRET}"))
    monkeypatch.setattr(log_ingestion, "insert_batch", raising(error))
    with caplog.at_level(logging.ERROR):
        upload(client, admin_headers, "a.log", SAMPLE_LOG)

    assert "constraint=" not in caplog.text and SECRET not in caplog.text


def test_other_exceptions_log_their_class_but_not_their_text(client, admin_headers, monkeypatch, caplog):
    monkeypatch.setattr(log_ingestion, "insert_batch", raising(OSError(28, f"No space left on device /srv/{SECRET}")))
    with caplog.at_level(logging.ERROR):
        response = upload(client, admin_headers, "a.log", SAMPLE_LOG)

    assert response.status_code == 500 and SECRET not in response.text
    assert "category=disk_error" in caplog.text and "errno=28" in caplog.text
    assert SECRET not in caplog.text and "/srv" not in caplog.text


def test_runbook_failures_are_logged_safely_too(client, admin_headers, monkeypatch, caplog, upload_dir):
    monkeypatch.setattr(main, "generate_embedding", raising(RuntimeError(f"model failed on {SECRET} at {upload_dir}")))
    with caplog.at_level(logging.DEBUG):
        response = upload(client, admin_headers, "guide.md", SAMPLE_RUNBOOK)

    assert response.status_code == 500 and response.json()["code"] == "upload_failed"
    assert SECRET not in response.text and str(upload_dir) not in response.text
    assert SECRET not in caplog.text and str(upload_dir) not in caplog.text
    assert "runbook processing failed" in caplog.text and "category=unexpected" in caplog.text


def test_filenames_and_paths_do_not_appear_in_logs(client, admin_headers, monkeypatch, caplog):
    monkeypatch.setattr(log_ingestion, "insert_batch", raising(RuntimeError("x")))
    with caplog.at_level(logging.DEBUG):
        client.post(
            "/admin/upload",
            headers=admin_headers,
            data={"title": f"title {SECRET}"},
            files={"file": (f"secret-file-{SECRET}.log", SAMPLE_LOG, "text/plain")},
        )

    assert SECRET not in caplog.text


# Database trouble on routes other than uploads

@pytest.fixture
def boom_route():
    """A throwaway route that raises whatever the test puts in the returned dict."""
    holder = {}

    def boom():
        raise holder["error"]

    main.app.add_api_route("/_test_boom", boom, methods=["GET"])
    routes = main.app.router.routes
    added = next(r for r in routes if getattr(r, "path", None) == "/_test_boom")
    routes.remove(added)
    routes.insert(0, added)  # the app ends with a catch-all static mount that would shadow it
    yield holder
    routes.remove(added)


def test_lock_contention_on_any_route_is_a_safe_503(client, boom_route, caplog):
    boom_route["error"] = OperationalError(f"UPDATE t SET x = '{SECRET}'", {"x": SECRET}, Exception(f"database is locked {SECRET}"))
    with caplog.at_level(logging.DEBUG):
        response = client.get("/_test_boom")

    assert response.status_code == 503 and response.headers["retry-after"]
    assert response.json() == {"detail": log_ingestion.BUSY, "code": "busy"}
    assert SECRET not in response.text and SECRET not in caplog.text


def test_other_database_errors_on_any_route_are_a_safe_500(client, boom_route, caplog):
    boom_route["error"] = IntegrityError(f"INSERT ... '{SECRET}'", {"x": SECRET}, FakePgError("23505"))
    with caplog.at_level(logging.DEBUG):
        response = client.get("/_test_boom")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error.", "code": "internal_error"}
    assert SECRET not in response.text and SECRET not in caplog.text


def test_real_sqlite_lock_contention_outside_uploads_is_a_503(client, session_factory, backend, user_headers, caplog):
    if backend != "sqlite":
        pytest.skip("SQLite's single write lock")
    holder = session_factory()
    holder.execute(text("BEGIN IMMEDIATE"))
    try:
        with caplog.at_level(logging.DEBUG):
            response = client.post("/incidents", headers=user_headers, json={"title": "t", "description": "d"})
    finally:
        holder.rollback()
        holder.close()

    assert response.status_code == 503, response.text
    assert response.headers["retry-after"] and response.json()["code"] == "busy"
    assert "UPDATE" not in response.text and "INSERT" not in response.text
    assert "INSERT" not in caplog.text, "SQL text is not logged"
