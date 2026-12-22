"""
Uploads through the real application: admission control, authentication before
the body is read, size limits, and temporary file cleanup on every way a
request can end (including real disk rollover, which needs bodies over 1 MB).
"""
import asyncio
from contextlib import suppress

import pytest

import main
import request_limits
from config import settings
from conftest import SAMPLE_LOG, upload
from ingest_fixtures import (  # noqa: F401  (fixtures are picked up by name)
    BOUNDARY, auth_headers, drive, multipart_chunks, spool_spy, team_with, temp_dir,
)
from request_limits import UploadAdmission


# Through the real application: authentication comes before the body

@pytest.fixture
def app_limits(monkeypatch):
    """The real preflight and the normal limits, with a fresh admission counter."""
    monkeypatch.setattr(request_limits, "admission", UploadAdmission(5))
    monkeypatch.setattr(settings, "MAX_UPLOAD_REQUEST_MB", 25)


def drive_app(chunks, headers=None, **kw):
    return asyncio.run(drive(main.app, chunks, headers=headers, **kw))


@pytest.mark.parametrize("who", ["anonymous", "bad_token", "non_member", "member", "viewer"])
def test_a_client_that_may_not_upload_is_refused_before_its_body_is_read(
    app_limits, client, db, make_user, user_headers, other_user_headers, spool_spy, temp_dir, who
):
    team, headers = team_with(client, db, make_user, user_headers, ["member", "viewer"])
    chosen = {
        "anonymous": {},
        "bad_token": {"Authorization": "Bearer not-a-token"},
        "non_member": {**other_user_headers, "X-Workspace-Id": str(team)},
        "member": headers["member"],
        "viewer": headers["viewer"],
    }[who]
    expected = {"anonymous": 401, "bad_token": 401, "non_member": 404, "member": 403, "viewer": 403}[who]

    outcome = drive_app(multipart_chunks(5), auth_headers(chosen))

    assert outcome.status == expected, outcome.body
    assert outcome.fed == 0, "not one byte of the upload was consumed"
    assert spool_spy.files == [] and list(temp_dir.iterdir()) == []
    assert request_limits.admission.in_flight == 0
    assert "code" in outcome.json()


def test_the_global_admin_switch_is_enforced_before_the_body_is_read(app_limits, client, user_headers, monkeypatch):
    monkeypatch.setattr(settings, "UPLOADS_REQUIRE_GLOBAL_ADMIN", True)

    outcome = drive_app(multipart_chunks(2), auth_headers(user_headers))

    assert outcome.status == 403 and outcome.fed == 0
    assert outcome.json()["code"] == "admin_required"


def test_an_invalid_workspace_header_is_refused_early(app_limits, client, user_headers):
    outcome = drive_app(multipart_chunks(1), {**auth_headers(user_headers), "X-Workspace-Id": "abc"})

    assert outcome.status == 422 and outcome.fed == 0


def test_an_authorised_upload_goes_through(app_limits, client, db, admin_headers):
    outcome = drive_app(multipart_chunks(0.05), auth_headers(admin_headers))

    assert outcome.status == 201, outcome.body
    assert request_limits.admission.in_flight == 0


def test_every_outcome_releases_the_admission_slot(app_limits, client, admin_headers):
    assert upload(client, admin_headers, "a.log", SAMPLE_LOG).status_code == 201
    assert upload(client, admin_headers, "a.log", SAMPLE_LOG).status_code == 409
    assert upload(client, admin_headers, "b.log", b"\x00\x01" * 100).status_code == 422
    assert upload(client, {}, "c.log", SAMPLE_LOG).status_code == 401
    assert request_limits.admission.in_flight == 0


def test_capacity_refusals_carry_retry_after_and_cors_headers(app_limits, client, admin_headers, monkeypatch):
    monkeypatch.setattr(request_limits, "admission", UploadAdmission(1))
    held = request_limits.admission.try_acquire()
    try:
        response = client.post(
            "/admin/upload",
            headers={**admin_headers, "Origin": "http://localhost:5173"},
            data={"title": "t"},
            files={"file": ("a.log", SAMPLE_LOG, "text/plain")},
        )
    finally:
        held.release()

    assert response.status_code == 503
    assert response.headers["retry-after"]
    assert response.json()["code"] == "upload_capacity"
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_early_refusals_carry_cors_headers(app_limits, client):
    response = client.post(
        "/admin/upload",
        headers={"Origin": "http://localhost:5173"},
        data={"title": "t"},
        files={"file": ("a.log", SAMPLE_LOG, "text/plain")},
    )

    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


# Size limits through the real application

def test_oversized_upload_never_reaches_the_endpoint(app_limits, client, admin_headers, temp_dir, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_REQUEST_MB", 0.01)
    called = []
    monkeypatch.setattr(main, "_worker", lambda *a, **k: called.append(1))

    response = upload(client, admin_headers, "a.log", b"2024-06-01T10:00:00Z INFO x\n" * 1000)

    assert response.status_code == 413
    assert response.json()["code"] == "request_too_large"
    assert called == [] and list(temp_dir.iterdir()) == []


def test_json_routes_have_the_small_limit(app_limits, client, user_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_REQUEST_KB", 1)

    response = client.post("/incidents", headers=user_headers, json={"title": "t", "description": "d" * 5000})

    assert response.status_code == 413 and response.json()["code"] == "request_too_large"


def test_refusals_carry_cors_headers(app_limits, client, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_REQUEST_MB", 0.01)
    response = client.post(
        "/admin/upload",
        headers={**admin_headers, "Origin": "http://localhost:5173"},
        data={"title": "t"},
        files={"file": ("a.log", b"x" * 20000, "text/plain")},
    )

    assert response.status_code == 413
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


# Temporary files: closed deterministically, on disk, on every way a request can end

@pytest.fixture
def streaming(app_limits, client, admin_headers, spool_spy, temp_dir):
    class Ctx:
        headers = auth_headers(admin_headers)
        spy = spool_spy
        directory = temp_dir

        def assert_clean(self, rolled=True):
            if rolled:
                assert self.spy.rolled >= 1, "the upload really did reach the disk"
            assert self.spy.files, "an upload file was created"
            assert self.spy.all_closed, "closed at once, not left for the garbage collector"
            assert list(self.directory.iterdir()) == []
            assert request_limits.admission.in_flight == 0

    return Ctx()


def test_installed_cleanup_is_in_effect():
    assert request_limits.multipart_cleanup_installed()


def test_declared_oversize_spools_nothing(streaming, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_REQUEST_MB", 3)

    outcome = drive_app(multipart_chunks(8), streaming.headers, declare=True)

    assert outcome.status == 413 and outcome.fed == 0
    assert streaming.spy.files == []


def test_streaming_oversize_closes_the_spooled_file_that_reached_the_disk(streaming, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_REQUEST_MB", 3)

    outcome = drive_app(multipart_chunks(8), streaming.headers)

    assert outcome.status == 413 and outcome.json()["code"] == "request_too_large"
    assert 3e6 < outcome.fed < 4e6, "reading stopped at the limit"
    streaming.assert_clean()


def test_malformed_multipart_after_a_large_part_is_cleaned_up(streaming):
    bad_part = f"\r\n--{BOUNDARY}\r\nContent-Disposition: form-data\r\n\r\nx\r\n--{BOUNDARY}--\r\n".encode()
    chunks = multipart_chunks(2)[:-1] + [bad_part]

    outcome = drive_app(chunks, streaming.headers)

    assert outcome.status == 400
    streaming.assert_clean()


def test_a_transport_failure_mid_upload_is_cleaned_up(streaming):
    outcome = drive_app(multipart_chunks(2)[:-1], streaming.headers, ending="raise")

    assert outcome.status in (400, 500) or outcome.error is not None
    streaming.assert_clean()


def test_a_disconnect_mid_upload_is_cleaned_up(streaming):
    outcome = drive_app(multipart_chunks(2)[:-1], streaming.headers, ending="disconnect")

    assert outcome.status == 400
    streaming.assert_clean()


def test_cancellation_mid_upload_is_cleaned_up(streaming):
    async def scenario():
        task = asyncio.create_task(drive(main.app, multipart_chunks(2)[:-1], headers=streaming.headers, ending="hang"))
        for _ in range(500):
            if streaming.spy.rolled:
                break
            await asyncio.sleep(0.02)
        assert streaming.spy.rolled, "upload reached the disk before it was cancelled"
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    streaming.assert_clean()


def test_an_idle_client_is_cut_off_and_cleaned_up(streaming, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_BODY_IDLE_TIMEOUT_SECONDS", 0.3)

    outcome = drive_app(multipart_chunks(2)[:-1], streaming.headers, ending="hang")

    assert outcome.status == 408
    streaming.assert_clean()


def test_a_trickling_client_is_cut_off_and_cleaned_up(streaming, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_BODY_TOTAL_TIMEOUT_SECONDS", 1.0)

    async def slowly(outcome):
        await asyncio.sleep(0.12)

    outcome = drive_app(multipart_chunks(2), streaming.headers, on_chunk=slowly)

    assert outcome.status == 408
    streaming.assert_clean()


def test_a_successful_large_upload_leaves_no_temp_file(streaming):
    outcome = drive_app(multipart_chunks(1.5), streaming.headers)

    assert outcome.status == 201, outcome.body
    streaming.assert_clean()
