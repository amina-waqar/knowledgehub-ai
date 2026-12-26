"""
Log upload pipeline: validate, hash, parse, store.

Everything here is blocking and runs in a worker thread, never on the event
loop (see main.upload_document). The steps for a log file:

 1. inspect   Stream the file once: size and line limits, SHA-256 of the
              original bytes, "is this text?" checks. No database yet.
 2. pre-check Refuse an obvious duplicate before spending time parsing.
 3. lock      Take a write lock for the workspace (see lock_workspace).
 4. re-check  Duplicate and quotas again, now that nobody else can change them.
 5. store     Insert the document, then stream the file through log_parsing and
              insert the entries in batches, all in ONE transaction.
 6. commit    Or roll everything back: no document and no entries on failure.

The original file is never kept. Starlette hands us a spooled temporary file
(memory up to 1 MB, then an OS temp file that is deleted when closed); the
caller closes it on every path. A killed process skips that cleanup: the
database is still safe (nothing was committed), but on Windows a hard crash can
leave one temp file in %TEMP%; on Linux the file is unlinked at creation.
"""
import codecs
import hashlib
import logging
import os
import re
import threading
import traceback
from collections import Counter
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from dataclasses import dataclass
from typing import BinaryIO, Callable, Iterator, Optional

from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError, OperationalError
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

import models
from config import settings
import clustering
from log_parsing import clean_service, parse_lines, redact_text

logger = logging.getLogger("loglens.ingest")

CHUNK_BYTES = 1024 * 1024
TEXT_CHECK_BYTES = 64 * 1024
MAX_UNDECODABLE_RATIO = 0.05
DOMINANT_FORMAT_SAMPLE = 50
DUPLICATE_CONSTRAINT = "uq_documents_workspace_sha256"
SQLITE_DUPLICATE_MESSAGE = "UNIQUE constraint failed: documents.workspace_id, documents.content_sha256"
RETRY_AFTER_SECONDS = "10"

# Files that start like these are not logs or runbooks, whatever they are called.
BINARY_SIGNATURES = (
    b"%PDF-", b"PK\x03\x04", b"\x89PNG", b"\x7fELF", b"GIF8", b"\xff\xd8\xff", b"\x1f\x8b", b"SQLite format 3\x00",
)

NOT_TEXT = "The file is not a text file."
BUSY = "The server is busy. Try again in a few seconds."
DUPLICATE = "This exact file was already uploaded to this workspace."
GENERIC_FAILURE = "The upload could not be processed."


class IngestError(Exception):
    """An expected failure with a message that is safe to show to the client."""

    def __init__(self, status_code: int, detail: str, headers: Optional[dict] = None, code: str = "error", **extra):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.headers = headers
        self.code = code
        self.extra = extra

    def response(self) -> JSONResponse:
        return JSONResponse(
            status_code=self.status_code,
            content={"detail": self.detail, "code": self.code, **self.extra},
            headers=self.headers,
        )


def busy_error() -> IngestError:
    return IngestError(503, BUSY, headers={"Retry-After": RETRY_AFTER_SECONDS}, code="busy")


# Concurrency limit

class IngestionGate:
    """
    At most `running` uploads are parsed at once; up to `waiting` more queue for
    a turn and the rest get a 503 straight away. Parsing a large file takes
    seconds of CPU and holds a database transaction, so unbounded concurrency
    would exhaust threads, memory and database connections.
    """

    def __init__(self, running: int, waiting: int, timeout: float):
        self._slots = threading.BoundedSemaphore(max(1, running))
        self._lock = threading.Lock()
        self._waiting = 0
        self._max_waiting = max(0, waiting)
        self._timeout = timeout

    @contextmanager
    def slot(self):
        if not self._slots.acquire(blocking=False):
            # All slots are busy: queue, if there is room in the queue.
            with self._lock:
                if self._waiting >= self._max_waiting:
                    raise busy_error()
                self._waiting += 1
            try:
                acquired = self._slots.acquire(timeout=self._timeout)
            finally:
                with self._lock:
                    self._waiting -= 1
            if not acquired:
                raise busy_error()
        try:
            yield
        finally:
            self._slots.release()


gate = IngestionGate(
    settings.MAX_CONCURRENT_INGESTIONS, settings.MAX_QUEUED_INGESTIONS, settings.INGEST_QUEUE_TIMEOUT_SECONDS
)


# Metadata the user types or the browser sends

CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def clean_title(title: str) -> str:
    value = CONTROL_CHARS.sub(" ", title or "").strip()
    if not 1 <= len(value) <= 200:
        raise IngestError(422, "The title must be 1 to 200 characters.", code="invalid_title")
    return redact_text(value)[0][:200]


def clean_filename(filename: str) -> str:
    """The file's own name without any folders, with secrets masked."""
    name = CONTROL_CHARS.sub("", re.split(r"[\\/]", filename or "")[-1]).strip()
    return redact_text(name)[0][:255]


def clean_upload_service(service: Optional[str]) -> Optional[str]:
    if service is None or not service.strip():
        return None
    # Masked first, so a secret typed here can never become a valid service name.
    cleaned = clean_service(redact_text(service.strip()[:200])[0])
    if cleaned is None:
        raise IngestError(422, "The service must be 1 to 100 characters: letters, digits, '.', '_' or '-'.", code="invalid_service")
    return cleaned


# Looking at the bytes

@dataclass
class UploadInfo:
    sha256: str
    size: int
    lines: int


def inspect_text_upload(file: BinaryIO, max_bytes: Optional[int] = None, max_lines: Optional[int] = None) -> UploadInfo:
    """
    One streaming pass over the original bytes. Never trusts the file name or
    the content type the client sent: the content has to look like text.
    """
    file.seek(0)
    digest = hashlib.sha256()
    decoder = codecs.getincrementaldecoder("utf-8-sig")("replace")
    size = newlines = decoded = replaced = 0
    has_content = False
    last = b""
    first = True

    while chunk := file.read(CHUNK_BYTES):
        if first:
            first = False
            if b"\x00" in chunk[:TEXT_CHECK_BYTES] or chunk.startswith(BINARY_SIGNATURES):
                raise IngestError(422, NOT_TEXT, code="not_text")
        size += len(chunk)
        if max_bytes is not None and size > max_bytes:
            raise IngestError(413, f"The file is too large. The limit is {max_bytes // (1024 * 1024)} MB.", code="file_too_large")
        digest.update(chunk)
        newlines += chunk.count(b"\n")
        if max_lines is not None and newlines > max_lines:
            raise IngestError(413, f"The file has too many lines. The limit is {max_lines}.", code="too_many_lines")
        has_content = has_content or bool(chunk.strip())
        last = chunk[-1:]
        decoded_text = decoder.decode(chunk)
        decoded += len(decoded_text)
        replaced += decoded_text.count("�")

    if not has_content:
        raise IngestError(422, "The file is empty.", code="empty_file")
    if decoded and replaced / decoded > MAX_UNDECODABLE_RATIO:
        raise IngestError(422, NOT_TEXT, code="not_text")
    lines = newlines + (0 if last == b"\n" else 1)
    if max_lines is not None and lines > max_lines:
        raise IngestError(413, f"The file has too many lines. The limit is {max_lines}.", code="too_many_lines")
    return UploadInfo(digest.hexdigest(), size, lines)


def check_runbook_content(file: BinaryIO, extension: str) -> None:
    """A runbook's content has to match what its extension says it is."""
    file.seek(0)
    if extension.lower() == ".pdf":
        if b"%PDF-" not in file.read(1024):
            raise IngestError(422, "The file is not a PDF.", code="not_pdf")
    else:
        inspect_text_upload(file)
    file.seek(0)


def iter_lines(file: BinaryIO) -> Iterator[str]:
    """Decoded lines, one at a time. Splits on \\n only, like the parser expects."""
    file.seek(0)
    decoder = codecs.getincrementaldecoder("utf-8-sig")("replace")
    pending = ""
    while chunk := file.read(CHUNK_BYTES):
        parts = (pending + decoder.decode(chunk)).split("\n")
        pending = parts.pop()
        yield from parts
    pending += decoder.decode(b"", final=True)
    if pending:
        yield pending


# Locks, quotas and duplicates

def lock_workspace(db: Session, workspace_id: int) -> None:
    """
    Serialise writers for one workspace, so the duplicate and quota checks that
    follow cannot be made stale by a concurrent upload. Must be the first
    statement of the transaction. The lock lasts until commit or rollback.

    PostgreSQL: lock the workspace's row with FOR NO KEY UPDATE. Other workspaces
    are unaffected, and inserts that merely reference the row (a new incident in
    the same workspace) do not conflict with it. Waiting is bounded by
    lock_timeout.

    SQLite: BEGIN IMMEDIATE takes the database's single write lock up front.
    Without it two uploads could both read "no duplicate" and "under quota",
    and the second would then fail on its first write with "database is
    locked" instead of waiting. Waiting is bounded by the busy timeout.
    """
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    elif dialect == "postgresql":
        milliseconds = max(1, int(settings.INGEST_LOCK_TIMEOUT_SECONDS * 1000))
        db.execute(text(f"SET LOCAL lock_timeout = {milliseconds}"))
        db.execute(
            select(models.Workspace.id).where(models.Workspace.id == workspace_id).with_for_update(key_share=True)
        ).first()


def find_duplicate(db: Session, workspace_id: int, sha256: str) -> Optional[int]:
    return db.scalar(
        select(models.Document.id).where(
            models.Document.workspace_id == workspace_id, models.Document.content_sha256 == sha256
        )
    )


def is_stale(uploaded_at: Optional[datetime], now: Optional[datetime] = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if uploaded_at is None:
        return False
    if uploaded_at.tzinfo is None:  # SQLite stores UTC without a zone
        uploaded_at = uploaded_at.replace(tzinfo=timezone.utc)
    return now - uploaded_at > timedelta(minutes=settings.STALE_PROCESSING_MINUTES)


def active_document_count(db: Session, workspace_id: int, now: Optional[datetime] = None) -> int:
    """
    Documents that count toward the quota: every document except

      - failed ones (a failed upload must not use up the quota for good), and
      - ones stuck in "processing" for longer than STALE_PROCESSING_MINUTES,
        which means the process died mid-upload. Nothing is deleted; see
        recover_uploads.py for tidying those up.

    A document that is genuinely still processing does count, so concurrent
    uploads cannot overshoot the limit.
    """
    now = now or datetime.now(timezone.utc)
    in_workspace = models.Document.workspace_id == workspace_id
    settled = db.scalar(
        select(func.count()).select_from(models.Document).where(in_workspace, models.Document.status.notin_(("failed", "processing")))
    )
    processing = db.scalars(select(models.Document.uploaded_at).where(in_workspace, models.Document.status == "processing")).all()
    return settled + sum(1 for uploaded_at in processing if not is_stale(uploaded_at, now))


def check_document_quota(db: Session, workspace_id: int) -> None:
    if active_document_count(db, workspace_id) >= settings.MAX_DOCUMENTS_PER_WORKSPACE:
        raise IngestError(
            409,
            f"This workspace has reached its limit of {settings.MAX_DOCUMENTS_PER_WORKSPACE} documents.",
            code="document_quota_exceeded",
        )


def entries_in_workspace(db: Session, workspace_id: int) -> int:
    return db.scalar(select(func.count()).select_from(models.LogEntry).where(models.LogEntry.workspace_id == workspace_id))


def lock_and_check_documents(
    db: Session, workspace_id: int, sha256: Optional[str] = None, recheck: Optional[Callable[[Session], None]] = None
) -> None:
    """
    Take the workspace lock, then check permission, duplicate and document quota under it.
    `recheck` re-verifies that the uploader may still upload, after any time spent queueing.
    """
    lock_workspace(db, workspace_id)
    if recheck is not None:
        recheck(db)
    if sha256 is not None and (existing := find_duplicate(db, workspace_id, sha256)) is not None:
        raise IngestError(409, DUPLICATE, code="duplicate_file", existing_document_id=existing)
    check_document_quota(db, workspace_id)


# Storing

# Distinct templates remembered per file while ingesting, to notice hash collisions.
MAX_TRACKED_TEMPLATES = 100_000


def insert_batch(db: Session, rows: list[dict]) -> None:
    db.execute(insert(models.LogEntry.__table__), rows)


def store_entries(db: Session, file: BinaryIO, document: models.Document, service: Optional[str], capacity: int) -> dict:
    """Parse the file and insert its entries in batches. Returns the ingest stats."""
    parser_stats: Counter = Counter()
    levels, statuses, flags, redactions, sample = Counter(), Counter(), Counter(), Counter(), Counter()
    records = 0
    templates: dict[str, str] = {}
    collisions = 0
    batch: list[dict] = []
    batch_size = max(1, settings.INGEST_BATCH_SIZE)

    for record in parse_lines(iter_lines(file), default_service=service, stats=parser_stats):
        if records >= capacity:
            raise IngestError(
                409,
                f"This upload would exceed the workspace limit of {settings.MAX_LOG_ENTRIES_PER_WORKSPACE} log entries.",
                code="entry_quota_exceeded",
            )
        records += 1
        levels[record.level] += 1
        statuses[record.parse_status] += 1
        flags.update(record.flags)
        redactions.update(record.redactions)
        if records <= DOMINANT_FORMAT_SAMPLE:
            sample[record.format] += 1
        template = clustering.template_of(record.message)
        digest = clustering.hash_template(template) if template else None
        if digest and len(templates) < MAX_TRACKED_TEMPLATES:
            if templates.setdefault(digest, template) != template:
                collisions += 1
        batch.append({
            "document_id": document.id,
            "workspace_id": document.workspace_id,
            "line_number": record.line_number,
            "timestamp": record.timestamp,
            "level": record.level,
            "original_level": record.original_level,
            "service": record.service,
            "message": record.message,
            "raw": record.raw,
            "attributes": record.attributes,
            "parse_status": record.parse_status,
            "template_hash": digest,
            "correlation_id": clustering.correlation_id(record.raw),
        })
        if len(batch) >= batch_size:
            insert_batch(db, batch)
            batch = []
    if batch:
        insert_batch(db, batch)
    if records == 0:
        raise IngestError(422, "The file has no log lines.", code="no_log_lines")

    known = Counter({name: count for name, count in sample.items() if name != "unparsed"})
    dominant = (known or sample).most_common(1)[0][0]
    return {
        "format": dominant,
        "records": records,
        "physical_lines": parser_stats["physical_lines"],
        "blank_lines": parser_stats["blank_lines"],
        "merged_lines": parser_stats["merged_lines"],
        "overflow_records": parser_stats["overflow_records"],
        "oversized_lines": parser_stats["oversized_lines"],
        "levels": dict(levels),
        "parse_status": dict(statuses),
        "flags": dict(flags),
        "redactions": dict(redactions),
        "redactions_total": sum(redactions.values()),
        # What clustering saw in this file; collisions are two different
        # templates with one hash, which should stay at zero.
        "templates": {
            "version": clustering.TEMPLATE_VERSION,
            "distinct": len(templates),
            "collisions": collisions,
            "tracking_limit_reached": len(templates) >= MAX_TRACKED_TEMPLATES,
        },
    }


def ingest_log(
    db: Session,
    *,
    file: BinaryIO,
    workspace_id: int,
    uploader_id: int,
    title: str,
    original_filename: str,
    service: Optional[str],
    recheck: Optional[Callable[[Session], None]] = None,
) -> dict:
    """
    Validate, deduplicate and store one log file. Raises IngestError for expected failures.

    `recheck(db)` is called inside the transaction right after the workspace lock is
    taken and again just before the commit, and raises if the uploader has lost access.
    """
    info = inspect_text_upload(
        file, max_bytes=int(settings.MAX_LOG_UPLOAD_MB * 1024 * 1024), max_lines=settings.MAX_LOG_LINES
    )

    # Quick refusal before any parsing. Not authoritative: it is repeated under the lock.
    if (existing := find_duplicate(db, workspace_id, info.sha256)) is not None:
        db.rollback()
        raise IngestError(409, DUPLICATE, code="duplicate_file", existing_document_id=existing)
    db.rollback()

    try:
        lock_and_check_documents(db, workspace_id, info.sha256, recheck)
        document = models.Document(
            title=title,
            file_path=None,
            type=models.DocumentType.LOG,
            status="processing",
            uploader_id=uploader_id,
            workspace_id=workspace_id,
            original_filename=original_filename,
            content_sha256=info.sha256,
            size_bytes=info.size,
        )
        db.add(document)
        db.flush()
        capacity = settings.MAX_LOG_ENTRIES_PER_WORKSPACE - entries_in_workspace(db, workspace_id)
        stats = store_entries(db, file, document, service, capacity)
        document.ingest_stats = stats
        document.status = "processed"
        if recheck is not None:
            recheck(db)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # Only the duplicate-file constraint means "duplicate". It is the final
        # authority if two uploads get past the checks above.
        if is_duplicate_file_violation(exc):
            raise IngestError(
                409, DUPLICATE, code="duplicate_file", existing_document_id=find_duplicate(db, workspace_id, info.sha256)
            ) from None
        raise
    except BaseException:
        db.rollback()
        raise

    return {
        "id": document.id,
        "title": document.title,
        "type": document.type,
        "status": document.status,
        "log_entries_created": stats["records"],
        "format": stats["format"],
        "ingest_stats": stats,
        "content_sha256": info.sha256,
        "original_filename": original_filename,
        "size_bytes": info.size,
    }


# Turning failures into safe responses

def is_duplicate_file_violation(exc: IntegrityError) -> bool:
    orig = exc.orig
    constraint = getattr(getattr(orig, "diag", None), "constraint_name", None)
    if constraint:
        return constraint == DUPLICATE_CONSTRAINT
    return SQLITE_DUPLICATE_MESSAGE in str(orig)


def is_lock_contention(exc: Exception) -> bool:
    """SQLite 'database is locked', or PostgreSQL lock timeout, deadlock or serialisation failure."""
    if not isinstance(exc, OperationalError):
        return False
    orig = getattr(exc, "orig", None)
    message = str(orig).lower()
    if "database is locked" in message or "database table is locked" in message:
        return True
    return getattr(orig, "sqlstate", None) in {"55P03", "40P01", "40001"}


SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _token(value) -> Optional[str]:
    """A short identifier safe to log, or None. Never free text."""
    return value if isinstance(value, str) and SAFE_TOKEN.fullmatch(value) else None


def failure_category(exc: BaseException) -> str:
    if is_lock_contention(exc):
        return "lock_contention"
    if isinstance(exc, IntegrityError):
        return "integrity_violation"
    if isinstance(exc, DataError):
        return "data_error"
    if isinstance(exc, OperationalError):
        return "database_unavailable"
    if isinstance(exc, DBAPIError):
        return "database_error"
    if isinstance(exc, OSError):
        return "disk_error"
    if isinstance(exc, MemoryError):
        return "out_of_memory"
    return "unexpected"


def safe_summary(exc: BaseException) -> str:
    """
    One line for the server log that can never contain upload content.

    Driver messages, SQL text and parameters are left out on purpose: for a
    constraint or encoding error they can quote the failing row, which here is
    log content. What is kept is enough to diagnose: a category, the exception
    class, the SQLSTATE or SQLite error name, the constraint name (a schema
    identifier), an OS errno, and the file:line of the last few frames.
    """
    orig = getattr(exc, "orig", None)
    parts = [f"category={failure_category(exc)}", f"class={type(exc).__name__}"]
    if orig is not None:
        parts.append(f"driver={type(orig).__name__}")
        for label, value in (
            ("sqlstate", getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)),
            ("sqlite", getattr(orig, "sqlite_errorname", None)),
            ("constraint", getattr(getattr(orig, "diag", None), "constraint_name", None)),
        ):
            if (token := _token(value)) is not None:
                parts.append(f"{label}={token}")
    if isinstance(exc, OSError) and isinstance(exc.errno, int):
        parts.append(f"errno={exc.errno}")
    frames = " <- ".join(f"{os.path.basename(f.filename)}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)[-4:])
    parts.append(f"at={frames}")
    return " ".join(parts)


def error_response(exc: BaseException) -> JSONResponse:
    """The response for any failure. Nothing from the exception reaches the client."""
    if isinstance(exc, IngestError):
        return exc.response()
    if is_lock_contention(exc):
        logger.warning("upload hit database lock contention: %s", safe_summary(exc))
        return busy_error().response()
    logger.error("upload failed: %s", safe_summary(exc))
    return JSONResponse(status_code=500, content={"detail": GENERIC_FAILURE, "code": "upload_failed"})


db_logger = logging.getLogger("loglens.db")


def database_error_response(exc: DBAPIError) -> JSONResponse:
    """For any route: contention is a 503 to retry, anything else a generic 500. Never the driver's message."""
    if is_lock_contention(exc):
        db_logger.warning("request hit database lock contention: %s", safe_summary(exc))
        return busy_error().response()
    db_logger.error("database error: %s", safe_summary(exc))
    return JSONResponse(status_code=500, content={"detail": "Internal server error.", "code": "internal_error"})
