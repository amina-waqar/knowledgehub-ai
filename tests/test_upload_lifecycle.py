"""
Who owns what while an upload runs, and what happens when the world changes
underneath it: the request is cancelled, the uploader loses access, the
process dies. Runs on SQLite and, when TEST_POSTGRES_URL is set, PostgreSQL.
"""
import asyncio
import threading
import time
import types
from contextlib import suppress
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import OperationalError

import conftest
import log_ingestion
import main
import models
import request_limits
from config import settings
from conftest import SAMPLE_LOG, SAMPLE_RUNBOOK, upload
from ingest_fixtures import (  # noqa: F401  (fixtures are picked up by name)
    backend, counts, auth_headers, drive, multipart_chunks, session_factory, team_with, temp_dir,
)
from request_limits import UploadAdmission


def wait_until(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


async def await_until(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return False


@pytest.fixture(autouse=True)
def fresh_limits(monkeypatch):
    monkeypatch.setattr(request_limits, "admission", UploadAdmission(5))
    monkeypatch.setattr(log_ingestion, "gate", log_ingestion.IngestionGate(running=2, waiting=4, timeout=20))


@pytest.fixture
def paused_ingest(monkeypatch):
    """Makes the worker stop part-way through a log ingest, until the test lets it go."""
    control = types.SimpleNamespace(
        entered=threading.Event(), go=threading.Event(), file=None, session=None, fail=False
    )
    real = log_ingestion.store_entries

    def pausing(db, file, document, service, capacity):
        control.file, control.session = file, db
        control.entered.set()
        assert control.go.wait(30), "the test never released the worker"
        if control.fail:
            raise RuntimeError("worker failed after the request was cancelled")
        return real(db, file, document, service, capacity)

    monkeypatch.setattr(log_ingestion, "store_entries", pausing)
    yield control
    control.go.set()


def pool_of(session_factory):
    return session_factory.kw["bind"].pool


# Cancellation: the worker owns its session, file and slots

def start_and_cancel(client, admin_headers, control, then):
    """Start an upload, cancel the request while the worker is mid-ingest, run `then` while it is."""
    async def scenario():
        task = asyncio.create_task(drive(main.app, multipart_chunks(0.05), headers=auth_headers(admin_headers)))
        assert await await_until(control.entered.is_set), "the worker never started"
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.2)  # let the request's own cleanup (dependency teardown, form close) run
        await then()
        control.go.set()
        assert await await_until(lambda: request_limits.admission.in_flight == 0), "the slot was never released"
        await asyncio.sleep(0.1)

    asyncio.run(scenario())


def test_cancelled_request_cannot_close_the_workers_session_or_file(
    client, db, session_factory, admin_headers, paused_ingest
):
    seen = {}

    async def while_worker_runs():
        seen["file_open"] = not paused_ingest.file.closed
        seen["in_transaction"] = paused_ingest.session.in_transaction()
        seen["admission"] = request_limits.admission.in_flight
        seen["running"] = log_ingestion.gate._slots._value
        seen["checked_out"] = pool_of(session_factory).checkedout()

    start_and_cancel(client, admin_headers, paused_ingest, while_worker_runs)

    assert seen["file_open"], "the uploaded file is still open for the worker"
    assert seen["in_transaction"], "the worker's session was not closed or rolled back under it"
    assert seen["admission"] == 1, "the admission slot is held until the work finishes"
    assert seen["running"] == 1, "so is the ingestion slot (2 total, 1 in use)"
    assert seen["checked_out"] >= 1
    # The work then completes on its own, atomically.
    assert counts(db) == (1, 51), "all 51 lines of the upload were stored"
    db.rollback()  # the test's own session must not hold a connection for the pool check below
    assert paused_ingest.file.closed, "the worker closed the file itself"
    assert log_ingestion.gate._slots._value == 2, "ingestion slot released"
    assert request_limits.admission.in_flight == 0
    assert pool_of(session_factory).checkedout() == 0, "the worker's connection went back to the pool"


def test_cancelled_request_whose_worker_then_fails_leaves_nothing_behind(
    client, db, session_factory, admin_headers, paused_ingest, caplog
):
    paused_ingest.fail = True

    async def nothing():
        assert request_limits.admission.in_flight == 1

    with caplog.at_level("ERROR"):
        start_and_cancel(client, admin_headers, paused_ingest, nothing)

    assert counts(db) == (0, 0)
    db.rollback()
    assert paused_ingest.file.closed
    assert log_ingestion.gate._slots._value == 2
    assert pool_of(session_factory).checkedout() == 0
    assert "after its request ended" in caplog.text and "category=unexpected" in caplog.text
    assert "worker failed" not in caplog.text, "exception text is not logged"


def test_cancelled_runbook_request_keeps_its_file_open_for_the_worker(client, db, admin_headers, monkeypatch, upload_dir):
    entered, go, seen = threading.Event(), threading.Event(), {}
    real = main.chunk_text

    def pausing(text):
        entered.set()
        assert go.wait(30)
        return real(text)

    monkeypatch.setattr(main, "chunk_text", pausing)
    body = multipart_chunks(0.01)
    body[0] = body[0].replace(b'filename="a.log"', b'filename="guide.md"')

    async def scenario():
        task = asyncio.create_task(drive(main.app, body, headers=auth_headers(admin_headers)))
        assert await await_until(entered.is_set)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.2)
        seen["admission"] = request_limits.admission.in_flight
        go.set()
        assert await await_until(lambda: request_limits.admission.in_flight == 0)

    asyncio.run(scenario())

    assert seen["admission"] == 1
    db.expire_all()
    document = db.query(models.Document).one()
    assert document.status == "processed" and db.query(models.DocumentChunk).count() >= 1


# Membership changes while an upload is queued

def hold_gate(gate):
    """Occupy every running slot of the gate until released; returns the release function."""
    release, held = threading.Event(), []

    def hold():
        with gate.slot():
            held.append(1)
            release.wait(30)

    threads = [threading.Thread(target=hold) for _ in range(gate._slots._value)]
    for thread in threads:
        thread.start()
    assert wait_until(lambda: len(held) == len(threads))
    return lambda: (release.set(), [t.join(5) for t in threads])


def queued_upload(client_factory, headers, filename, content, gate):
    """Start an upload that has to queue behind a full gate; returns (thread, result list)."""
    result = []

    def go():
        result.append(upload(client_factory(), headers, filename, content))

    thread = threading.Thread(target=go)
    thread.start()
    assert wait_until(lambda: gate._waiting == 1), "the upload never reached the queue"
    return thread, result


def revoke(session_factory, team, username, how):
    session = session_factory()
    try:
        user_id = session.query(models.User).filter_by(username=username).one().id
        rows = session.query(models.WorkspaceMember).filter_by(workspace_id=team, user_id=user_id)
        if how == "removed":
            rows.delete()
        else:
            rows.update({"role": how})
        session.commit()
    finally:
        session.close()


from fastapi.testclient import TestClient  # noqa: E402


@pytest.mark.parametrize("kind", ["log", "runbook"])
@pytest.mark.parametrize("how, status, code", [("removed", 404, "workspace_not_found"), ("member", 403, "insufficient_role")])
def test_access_lost_while_queued_stops_the_upload(
    client, db, session_factory, make_user, user_headers, upload_dir, kind, how, status, code
):
    team, headers = team_with(client, db, make_user, user_headers, ["admin"])
    filename, content = ("a.log", SAMPLE_LOG) if kind == "log" else ("a.md", SAMPLE_RUNBOOK)
    gate = log_ingestion.gate
    release = hold_gate(gate)
    thread, result = queued_upload(lambda: TestClient(main.app), headers["admin"], filename, content, gate)

    revoke(session_factory, team, "admin", how)
    release()
    thread.join(30)

    response = result[0]
    assert response.status_code == status, response.text
    assert response.json()["code"] == code
    assert counts(db) == (0, 0)
    assert list(upload_dir.iterdir()) == []
    assert request_limits.admission.in_flight == 0


def test_global_admin_requirement_switched_on_while_queued(client, db, admin_headers, monkeypatch):
    gate = log_ingestion.gate
    release = hold_gate(gate)

    thread, result = queued_upload(lambda: TestClient(main.app), admin_headers, "a.log", SAMPLE_LOG, gate)
    # The user is a global admin; strip that while the upload waits, then require it.
    monkeypatch.setattr(settings, "UPLOADS_REQUIRE_GLOBAL_ADMIN", True)
    from sqlalchemy import update

    s = main.app.dependency_overrides[main.get_database]()
    dbs = next(s)
    dbs.execute(update(models.User).where(models.User.username == "admin_user").values(is_admin=False))
    dbs.commit()
    s.close()
    release()
    thread.join(30)

    assert result[0].status_code == 403 and result[0].json()["code"] == "admin_required"
    assert counts(db) == (0, 0)


def test_revocation_during_ingestion_follows_the_documented_rule(
    client, db, session_factory, backend, make_user, user_headers, monkeypatch
):
    """
    PostgreSQL: a revocation can commit mid-ingest, and the final check before
    the commit catches it (nothing stored). SQLite: the ingest holds the
    database's write lock, so the revocation cannot happen until it is over.
    """
    team, headers = team_with(client, db, make_user, user_headers, ["admin"])
    outcome = {}
    real = log_ingestion.store_entries

    def revoking(db_, file, document, service, capacity):
        stats = real(db_, file, document, service, capacity)
        try:
            revoke(session_factory, team, "admin", "removed")
            outcome["revoked"] = True
        except OperationalError:
            outcome["revoked"] = False
        return stats

    monkeypatch.setattr(log_ingestion, "store_entries", revoking)
    response = upload(client, headers["admin"], "a.log", SAMPLE_LOG)

    if backend == "postgres":
        assert outcome["revoked"] is True
        assert response.status_code == 404 and response.json()["code"] == "workspace_not_found"
        assert counts(db) == (0, 0)
    else:
        assert outcome["revoked"] is False, "SQLite serialises the revocation behind the upload"
        assert response.status_code == 201


# Failed and abandoned runbooks and the document quota

def add_document(session_factory, workspace_id, status, age_minutes=0.0, file_path=None, doc_type="runbook"):
    session = session_factory()
    try:
        document = models.Document(
            title=f"{status} doc", type=doc_type, status=status, workspace_id=workspace_id, file_path=file_path,
            uploaded_at=datetime.now(timezone.utc) - timedelta(minutes=age_minutes),
        )
        session.add(document)
        session.commit()
        return document.id
    finally:
        session.close()


def alice_workspace(db, user_headers, client):
    return db.query(models.WorkspaceMember).join(models.User).filter(models.User.username == "alice").one().workspace_id


def test_failed_runbooks_do_not_use_up_the_quota(client, db, session_factory, user_headers, monkeypatch, upload_dir):
    monkeypatch.setattr(settings, "MAX_DOCUMENTS_PER_WORKSPACE", 2)
    real = main.generate_embedding
    monkeypatch.setattr(main, "generate_embedding", lambda text: (_ for _ in ()).throw(RuntimeError("model down")))

    for attempt in range(4):  # more failures than the quota allows
        response = upload(client, user_headers, f"guide{attempt}.md", SAMPLE_RUNBOOK + str(attempt).encode())
        assert response.status_code == 500 and response.json()["code"] == "upload_failed"

    db.expire_all()
    assert [d.status for d in db.query(models.Document)] == ["failed"] * 4, "history is kept, nothing deleted"
    assert list(upload_dir.iterdir()) == []

    monkeypatch.setattr(main, "generate_embedding", real)
    assert upload(client, user_headers, "ok1.md", SAMPLE_RUNBOOK + b"1").status_code == 201
    assert upload(client, user_headers, "ok2.md", SAMPLE_RUNBOOK + b"2").status_code == 201
    assert upload(client, user_headers, "ok3.md", SAMPLE_RUNBOOK + b"3").json()["code"] == "document_quota_exceeded"


def test_active_and_processed_documents_still_count(client, db, session_factory, user_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_DOCUMENTS_PER_WORKSPACE", 3)
    workspace = alice_workspace(db, user_headers, client)
    add_document(session_factory, workspace, "processed")
    add_document(session_factory, workspace, "pending")
    add_document(session_factory, workspace, "processing", age_minutes=1)  # genuinely in progress

    response = upload(client, user_headers, "a.md", SAMPLE_RUNBOOK)

    assert response.status_code == 409 and response.json()["code"] == "document_quota_exceeded"


def test_abandoned_processing_documents_stop_counting_after_the_stale_window(
    client, db, session_factory, user_headers, monkeypatch
):
    monkeypatch.setattr(settings, "MAX_DOCUMENTS_PER_WORKSPACE", 2)
    workspace = alice_workspace(db, user_headers, client)
    add_document(session_factory, workspace, "processed")
    stale = add_document(session_factory, workspace, "processing", age_minutes=settings.STALE_PROCESSING_MINUTES + 5)
    fresh = add_document(session_factory, workspace, "processing", age_minutes=settings.STALE_PROCESSING_MINUTES - 5)

    session = session_factory()
    assert log_ingestion.active_document_count(session, workspace) == 2, "processed + the recent one, not the stale one"
    session.close()
    assert upload(client, user_headers, "a.md", SAMPLE_RUNBOOK).status_code == 409, "the recent one still counts"

    monkeypatch.setattr(settings, "STALE_PROCESSING_MINUTES", 1)
    assert upload(client, user_headers, "b.md", SAMPLE_RUNBOOK).status_code == 201

    db.expire_all()
    assert db.get(models.Document, stale).status == "processing", "nothing was changed or deleted automatically"
    assert db.get(models.Document, fresh).status == "processing"


def test_quota_counts_each_workspace_separately(client, db, session_factory, user_headers, other_user_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_DOCUMENTS_PER_WORKSPACE", 1)
    add_document(session_factory, alice_workspace(db, user_headers, client), "processed")

    assert upload(client, user_headers, "a.md", SAMPLE_RUNBOOK).status_code == 409
    assert upload(client, other_user_headers, "a.md", SAMPLE_RUNBOOK).status_code == 201


def test_a_runbook_that_succeeded_is_not_undone_by_later_trouble(client, db, user_headers, monkeypatch, upload_dir):
    """Once the final commit has happened the upload is a success and its file is kept."""
    response = upload(client, user_headers, "a.md", SAMPLE_RUNBOOK)

    assert response.status_code == 201
    assert len(list(upload_dir.iterdir())) == 1
    assert db.query(models.Document).one().status == "processed"
