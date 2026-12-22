"""
Everything that protects the server before an upload's body is parsed.

A pure ASGI middleware, so it sits in front of Starlette's multipart parser,
which otherwise writes a file part of any size to a temporary file. For
POST /admin/upload, in this order:

 1. A Content-Length over the limit gets a 413 without reading a byte; an
    invalid or conflicting one gets a 400.
 2. Admission: at most MAX_INFLIGHT_UPLOADS uploads are in flight, counted
    from here until the work has finished. More get a 503 with Retry-After
    before anything is read. The count is per process (see docs/upload-limits.md).
 3. Authentication and authorisation (upload_access.preflight), so a client
    that may not upload never gets its body parsed or spooled.
 4. The body is read with a size limit (counted as it arrives, so chunked
    requests and understated Content-Lengths are caught), an idle timeout and
    a total timeout, so a slow client cannot hold a slot indefinitely.

Every other route only gets the small size limit.

The size, timeout and disconnect errors subclass FastAPI's HTTPException:
FastAPI turns any other error raised while it reads a body into a 400.

Temporary files: Starlette spools each uploaded file part to a
SpooledTemporaryFile (memory up to 1 MB, then a file on disk) and closes it
explicitly only for two kinds of error. install_multipart_cleanup() makes the
parser close them for every kind: size and timeout rejections, malformed
bodies, disconnects, cancellation. Nothing depends on garbage collection.
"""
import asyncio
import logging
import threading
import time
from typing import Optional

import starlette.formparsers
import starlette.requests
from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from config import settings

logger = logging.getLogger("loglens.upload")

UPLOAD_PATH = "/admin/upload"
SCOPE_SLOT = "loglens.upload_slot"
RETRY_AFTER_SECONDS = "10"


class RequestRejected(HTTPException):
    """An HTTPException that also carries a machine-readable code."""

    def __init__(self, status_code: int, detail: str, code: str, headers: Optional[dict] = None):
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code


class RequestTooLarge(RequestRejected):
    def __init__(self, limit: int):
        super().__init__(413, f"Request is too large. The limit is {limit // 1024} KB.", "request_too_large")


class BadContentLength(RequestRejected):
    def __init__(self, detail: str = "Content-Length does not match the request body."):
        super().__init__(400, detail, "bad_content_length")


class RequestTimeout(RequestRejected):
    def __init__(self, detail: str):
        super().__init__(408, detail, "request_timeout", headers={"Connection": "close"})


class ClientGone(RequestRejected):
    def __init__(self):
        super().__init__(400, "The client disconnected before the request was complete.", "client_disconnected")


# Admission control

class UploadSlot:
    """One admitted upload. Released exactly once, by whoever owns it at the end."""

    def __init__(self, admission: "UploadAdmission"):
        self._admission = admission
        self._lock = threading.Lock()
        self._released = False
        # Set when the endpoint hands the work to a worker thread: from then on the
        # worker releases the slot, when the work actually finishes, even if the
        # request itself is cancelled.
        self.handed_off = False

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._admission.release()


class UploadAdmission:
    def __init__(self, limit: int):
        self._limit = max(1, limit)
        self._lock = threading.Lock()
        self._in_flight = 0

    @property
    def in_flight(self) -> int:
        return self._in_flight

    def try_acquire(self) -> Optional[UploadSlot]:
        with self._lock:
            if self._in_flight >= self._limit:
                return None
            self._in_flight += 1
        return UploadSlot(self)

    def release(self) -> None:
        with self._lock:
            self._in_flight -= 1


admission = UploadAdmission(settings.MAX_INFLIGHT_UPLOADS)


# Temporary file cleanup

class ClosingMultiPartParser(starlette.formparsers.MultiPartParser):
    """Closes every spooled file if parsing stops for any reason at all."""

    async def parse(self):
        try:
            return await super().parse()
        except BaseException:
            for spooled in self._files_to_close_on_error:
                try:
                    spooled.close()
                except Exception:  # pragma: no cover - closing a temp file should not fail
                    pass
            raise


def install_multipart_cleanup() -> None:
    starlette.requests.MultiPartParser = ClosingMultiPartParser


def multipart_cleanup_installed() -> bool:
    return starlette.requests.MultiPartParser is ClosingMultiPartParser


# Preflight

async def _preflight(scope):
    """Authenticate and authorise before the body is read. Returns an error response or None."""
    import database
    import upload_access
    from log_ingestion import IngestError

    headers = {name: value for name, value in scope["headers"]}
    authorization = headers.get(b"authorization", b"").decode("latin-1") or None
    workspace = headers.get(b"x-workspace-id")
    workspace = workspace.decode("latin-1") if workspace is not None else None

    # The same session provider the request dependencies use, overrides included.
    app = scope.get("app")
    provider = getattr(app, "dependency_overrides", {}).get(database.get_database, database.get_database)

    def check():
        generator = provider()
        try:
            db = next(generator)
            try:
                upload_access.preflight(db, authorization, workspace)
            finally:
                db.rollback()
        finally:
            generator.close()

    try:
        await run_in_threadpool(check)
    except IngestError as error:
        return error
    return None


# The middleware

class RequestSizeLimitMiddleware:
    def __init__(self, app, upload_path: str = UPLOAD_PATH):
        self.app = app
        self.upload_path = upload_path

    def limit_for(self, path: str) -> int:
        if path == self.upload_path:
            return int(settings.MAX_UPLOAD_REQUEST_MB * 1024 * 1024)
        return int(settings.MAX_REQUEST_KB * 1024)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        is_upload = scope["path"] == self.upload_path and scope.get("method", "POST") == "POST"
        limit = self.limit_for(scope["path"])
        try:
            declared = self._declared_length(scope)
            if declared is not None and declared > limit:
                raise RequestTooLarge(limit)
        except RequestRejected as error:
            await self._refuse(error, scope, receive, send)
            return

        slot = None
        if is_upload:
            slot = admission.try_acquire()
            if slot is None:
                await self._refuse(
                    RequestRejected(
                        503,
                        "The server is busy with other uploads. Try again in a few seconds.",
                        "upload_capacity",
                        headers={"Retry-After": RETRY_AFTER_SECONDS},
                    ),
                    scope, receive, send,
                )
                return
            scope[SCOPE_SLOT] = slot

        try:
            if is_upload:
                refused = await _preflight(scope)
                if refused is not None:
                    await JSONResponse(
                        {"detail": refused.detail, "code": refused.code, **refused.extra},
                        status_code=refused.status_code,
                        headers=refused.headers,
                    )(scope, receive, send)
                    return
            await self._run(scope, receive, send, limit, declared, is_upload)
        finally:
            if slot is not None and not slot.handed_off:
                slot.release()

    async def _run(self, scope, receive, send, limit, declared, timed):
        received = 0
        started = False
        body_done = False
        began = time.monotonic()

        async def limited_receive():
            nonlocal received, body_done
            if body_done:
                # Whatever the app asks for after the body (e.g. a disconnect) is not ours to police.
                return await receive()
            if timed:
                remaining = settings.UPLOAD_BODY_TOTAL_TIMEOUT_SECONDS - (time.monotonic() - began)
                wait = min(settings.UPLOAD_BODY_IDLE_TIMEOUT_SECONDS, remaining)
                if wait <= 0:
                    raise RequestTimeout("The upload took too long to arrive.")
                try:
                    message = await asyncio.wait_for(receive(), timeout=wait)
                except asyncio.TimeoutError:
                    raise RequestTimeout("The upload stopped arriving or took too long.") from None
            else:
                message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise RequestTooLarge(limit)
                if declared is not None and received > declared:
                    raise BadContentLength()
                body_done = not message.get("more_body", False)
            elif message["type"] == "http.disconnect" and timed:
                raise ClientGone()
            return message

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except RequestRejected as error:
            # Only reached if the app did not turn the error into a response itself.
            if started:
                raise
            await self._refuse(error, scope, receive, send)

    @staticmethod
    def _declared_length(scope):
        values = {value for name, value in scope["headers"] if name == b"content-length"}
        if not values:
            return None
        if len(values) > 1:
            raise BadContentLength("Conflicting Content-Length headers.")
        (value,) = values
        if not value.isdigit():
            raise BadContentLength("Invalid Content-Length header.")
        return int(value)

    @staticmethod
    async def _refuse(error: RequestRejected, scope, receive, send):
        await JSONResponse(
            {"detail": error.detail, "code": error.code}, status_code=error.status_code, headers=error.headers
        )(scope, receive, send)
