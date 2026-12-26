"""
Read-only endpoints for stored log files.

  GET /logs/{document_id}/summary   counts, time range, services, common messages
  GET /logs/{document_id}/entries   the entries themselves, filtered and paged

Both need the viewer role or higher in the current workspace. A document from
another workspace gets the same 404 as one that does not exist.

Everything returned is redacted again on the way out. Entries stored by the
current pipeline were already redacted; entries from before it were not, and
they are not rewritten in the database.
"""
import json
import re
from collections import Counter
from datetime import datetime, timezone
from itertools import islice
from typing import Annotated, Iterator, Optional

from fastapi import APIRouter, HTTPException, Path, Query, status
from sqlalchemy import Integer, case, func, select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.sql.functions import FunctionElement

import clustering
import models
import pseudonyms
from database import DbSessionDep
from log_parsing import LEVELS, clean_service, redact_text, redact_value
from workspaces import MembershipDep, require_role

router = APIRouter(prefix="/logs", tags=["logs"])

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MAX_OFFSET = 10_000_000
MAX_SEARCH_CHARS = 200
# A page stops early once its text reaches this size. One entry can hold 16,000
# characters in each of message, raw and attributes, so `limit` alone would let
# a page reach several megabytes.
MAX_PAGE_CHARS = 1_000_000
# Rows fetched from the database at a time while building a page.
FETCH_BATCH = 50
TOP_MESSAGES = 10
MAX_CLUSTER_MESSAGE_CHARS = 1_000
MAX_SERVICES = 50
MAX_CLUSTERS = 50
DEFAULT_CLUSTERS = 20
CLUSTER_CANDIDATES = 300   # groups examined before filtering and ranking
TEMPLATE_PATTERN = re.compile(r"^v\d{1,3}:[0-9a-f]{16}$")

# Larger numbers overflow the database driver and would become a 500.
DocumentId = Annotated[int, Path(ge=1, le=2**31 - 1)]

Entry = models.LogEntry


class _NoIndex(FunctionElement):
    """A column that SQLite must not use an index for."""

    type = Integer()
    inherit_cache = True


@compiles(_NoIndex)
def _plain_column(element, compiler, **kw):
    return compiler.process(element.clauses, **kw)


@compiles(_NoIndex, "sqlite")
def _sqlite_column(element, compiler, **kw):
    # SQLite's unary plus: same value, but no index can be chosen for it.
    return "+" + compiler.process(element.clauses, **kw)


def same_workspace(model, workspace_id: int):
    """
    The workspace filter for queries already narrowed to particular documents.

    SQLite has no table statistics here and would otherwise pick a
    (workspace_id, ...) index, reading every entry in the workspace to find
    those of one document. PostgreSQL gets the ordinary comparison. The rows
    returned are the same either way.
    """
    return _NoIndex(model.workspace_id) == workspace_id


def log_document(db: Session, document_id: int, membership: models.WorkspaceMember):
    """The log document's columns, or 404 (not yours, or missing) or 400 (not a log)."""
    require_role(membership, models.WorkspaceRole.VIEWER)
    document = db.execute(
        select(
            models.Document.id,
            models.Document.title,
            models.Document.type,
            models.Document.status,
            models.Document.uploaded_at,
            models.Document.original_filename,
            models.Document.size_bytes,
            models.Document.content_sha256,
            models.Document.ingest_stats,
        ).where(models.Document.id == document_id, models.Document.workspace_id == membership.workspace_id)
    ).first()
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    if document.type != models.DocumentType.LOG:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Document is not a log file.")
    return document


def as_utc(moment: Optional[datetime]) -> Optional[datetime]:
    """SQLite returns timestamps without a zone; they were stored as UTC."""
    if moment is None:
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return moment.isoformat() if moment else None


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def _bound(moment: Optional[datetime], name: str) -> Optional[datetime]:
    try:
        return as_utc(moment)
    except OverflowError:  # for example year 1 with a positive offset
        raise _unprocessable(f"{name} is out of range.") from None


def _present(row, include_raw: bool) -> dict:
    entry = {
        "id": row.id,
        "line_number": row.line_number,
        "timestamp": _iso(as_utc(row.timestamp)),
        "level": row.level,
        "original_level": row.original_level,
        "service": row.service,
        "message": redact_text(row.message)[0],
        "parse_status": row.parse_status,
        "attributes": redact_value(row.attributes)[0] if row.attributes is not None else None,
    }
    if include_raw:
        entry["raw"] = redact_text(row.raw)[0] if row.raw is not None else None
    return entry


def _size(entry: dict) -> int:
    attributes = entry["attributes"]
    return (
        len(entry["message"])
        + len(entry.get("raw") or "")
        + (len(json.dumps(attributes, ensure_ascii=False)) if attributes else 0)
    )


def _fill_page(entries: Iterator[dict], limit: int) -> tuple[list[dict], bool]:
    """
    Up to `limit` entries and at most MAX_PAGE_CHARS of text, but always at
    least one. The flag says whether another entry was waiting.
    """
    page: list[dict] = []
    chars = 0
    for entry in entries:
        size = _size(entry)
        if len(page) == limit or (page and chars + size > MAX_PAGE_CHARS):
            return page, True
        page.append(entry)
        chars += size
    return page, False


def _stream(db: Session, statement, include_raw: bool) -> Iterator[dict]:
    with db.execute(statement.execution_options(yield_per=FETCH_BATCH)) as rows:
        for row in rows:
            yield _present(row, include_raw)


@router.get("/{document_id}/entries")
def list_log_entries(
    document_id: DocumentId,
    db: DbSessionDep,
    membership: MembershipDep,
    level: Annotated[Optional[list[str]], Query()] = None,
    service: Optional[str] = None,
    q: Annotated[Optional[str], Query(max_length=MAX_SEARCH_CHARS)] = None,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    template: Annotated[Optional[str], Query(max_length=24)] = None,
    include_unparsed: bool = True,
    include_raw: bool = False,
    include_total: bool = False,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
):
    """
    One page of a log file's entries, in file order.

    - level: repeatable (level=ERROR&level=FATAL), case-insensitive.
    - q: case-insensitive substring of the message.
    - template: only entries of one recurring message, as given by /clusters.
    - start / end: inclusive; without a zone they are read as UTC. Entries that
      have no timestamp are left out when either is given.
    - next_offset: pass it as `offset` to get the following page. It is null on
      the last page. A page can hold fewer than `limit` entries without being
      the last one (see MAX_PAGE_CHARS).
    """
    document = log_document(db, document_id, membership)

    conditions = [Entry.document_id == document_id, same_workspace(Entry, membership.workspace_id)]

    if level:
        wanted = {value.strip().upper() for value in level}
        if not wanted <= set(LEVELS):
            raise _unprocessable(f"level must be one of {', '.join(LEVELS)}.")
        conditions.append(Entry.level.in_(sorted(wanted)))
    if service is not None:
        cleaned = clean_service(service)
        if cleaned is None:
            raise _unprocessable("service may only hold letters, digits, '.', '_' or '-'.")
        conditions.append(Entry.service == cleaned)
    start, end = _bound(start, "start"), _bound(end, "end")
    if start and end and start > end:
        raise _unprocessable("start must not be after end.")
    if start:
        conditions.append(Entry.timestamp >= start)
    if end:
        conditions.append(Entry.timestamp <= end)
    if template is not None:
        if not TEMPLATE_PATTERN.match(template):
            raise _unprocessable("template is not a message group identifier from /clusters.")
        conditions.append(Entry.template_hash == template)
    if not include_unparsed:
        conditions.append(Entry.parse_status != "unparsed")
    if q and "\x00" in q:
        raise _unprocessable("q must not contain NUL characters.")

    # Documents without a hash predate the redacting pipeline, so their stored
    # text may hold secrets. Searching it in SQL would let someone test guesses
    # against a secret that the response masks. Match the masked text instead.
    search_after_redaction = bool(q) and document.content_sha256 is None
    if q and not search_after_redaction:
        conditions.append(Entry.message.icontains(q, autoescape=True))

    columns = [
        Entry.id, Entry.line_number, Entry.timestamp, Entry.level, Entry.original_level,
        Entry.service, Entry.message, Entry.parse_status, Entry.attributes,
    ]
    if include_raw:
        columns.append(Entry.raw)
    statement = select(*columns).where(*conditions).order_by(Entry.line_number, Entry.id)

    total = None
    if search_after_redaction:
        # Reads the whole document, a batch at a time: slower, but only for
        # files stored before redaction at ingest.
        needle = q.lower()
        matches = (entry for entry in _stream(db, statement, include_raw) if needle in entry["message"].lower())
        skipped = sum(1 for _ in islice(matches, offset))
        page, has_more = _fill_page(matches, limit)
        if include_total:
            total = skipped + len(page) + int(has_more) + sum(1 for _ in matches)
        matches.close()
    else:
        entries = _stream(db, statement.offset(offset).limit(limit + 1), include_raw)
        page, has_more = _fill_page(entries, limit)
        entries.close()
        if include_total:
            total = db.scalar(select(func.count()).select_from(Entry).where(*conditions))

    result = {
        "document_id": document_id,
        "limit": limit,
        "offset": offset,
        "count": len(page),
        "next_offset": offset + len(page) if has_more else None,
        "entries": page,
    }
    if include_total:
        result["total"] = total
    return result


@router.get("/{document_id}/clusters")
def list_log_clusters(
    document_id: DocumentId,
    db: DbSessionDep,
    membership: MembershipDep,
    level: Annotated[Optional[list[str]], Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_CLUSTERS)] = DEFAULT_CLUSTERS,
    scope: Annotated[str, Query(pattern="^(problems|all)$")] = "problems",
):
    """
    The message groups of one log file. Messages that differ only in numbers, ids,
    times or addresses are one group (clustering.py).

    scope=problems (the default) lists only groups that look like failures or
    slowdowns and happened more than once, failures first, then by count: a
    successful request or a single event is not a recurring problem. scope=all
    lists every group. `omitted` says how many groups the default left out.
    `pattern` is the message with variable parts replaced by placeholders, safe
    to display; `example_message` is one real (masked) line.

    Each group has an example message, its level, how often and when it occurred,
    and `template`, which filters /entries to its entries. Entries stored before
    grouping existed are grouped by exact message and have `analysed: false`.
    """
    import investigation  # imported here: investigation imports rag, which imports this module
    log_document(db, document_id, membership)
    conditions = [Entry.document_id == document_id, same_workspace(Entry, membership.workspace_id)]
    if level:
        wanted = {value.strip().upper() for value in level}
        if not wanted <= set(LEVELS):
            raise _unprocessable(f"level must be one of {', '.join(LEVELS)}.")
        conditions.append(Entry.level.in_(sorted(wanted)))

    fallback = case((Entry.template_hash.is_(None), Entry.message), else_=None)
    occurrences = func.count(Entry.id)
    rows = db.execute(
        select(
            Entry.template_hash, Entry.level, occurrences.label("entries"),
            func.min(Entry.timestamp).label("first"), func.max(Entry.timestamp).label("last"),
            func.min(Entry.id).label("entry_id"), func.min(Entry.message).label("example"),
            func.min(Entry.service).label("service"),
        )
        .where(*conditions)
        .group_by(Entry.template_hash, fallback, Entry.level)
        .order_by(occurrences.desc(), func.min(Entry.id))
        .limit(CLUSTER_CANDIDATES + 1)
    ).all()
    clusters = []
    for row in rows[:CLUSTER_CANDIDATES]:
        message = redact_text(row.example)[0]
        condition = investigation.condition_of(message, row.level)
        recurring_problem = row.entries >= 2 and condition in ("failure", "degradation")
        if scope == "problems" and not recurring_problem:
            continue
        if len(message) > MAX_CLUSTER_MESSAGE_CHARS:
            message = message[:MAX_CLUSTER_MESSAGE_CHARS] + " [TRUNCATED]"
        if row.service:
            service, source = row.service, "recorded"
        elif clustering.is_access_line(message):
            service, source = "web or gateway access log", "inferred"
        else:
            service, source = None, None
        clusters.append({
            "template": row.template_hash,
            "analysed": row.template_hash is not None,
            "level": row.level,
            "condition": condition,
            "count": row.entries,
            "recurring": row.entries >= 2,
            "first_at": _iso(as_utc(row.first)),
            "last_at": _iso(as_utc(row.last)),
            "example_entry_id": row.entry_id,
            "example_message": pseudonyms.mask(message, membership.workspace_id),
            "pattern": pseudonyms.mask(clustering.template_of(message), membership.workspace_id),
            "service": service,
            "service_source": source,
        })
    order = {"failure": 0, "degradation": 1, "change": 2, "advisory": 3, "normal": 4}
    clusters.sort(key=lambda c: (order.get(c["condition"], 5), -c["count"], c["example_entry_id"]))
    shown = clusters[:limit]
    return {
        "document_id": document_id,
        "clusters": shown,
        "more": len(clusters) > limit or len(rows) > CLUSTER_CANDIDATES,
        "omitted": len(rows[:CLUSTER_CANDIDATES]) - len(clusters) if scope == "problems" else 0,
        "scope": scope,
    }


@router.get("/{document_id}/summary")
def get_log_summary(document_id: DocumentId, db: DbSessionDep, membership: MembershipDep):
    """
    Totals for one log file: entries per level, time range, services, unparsed
    lines and the ten most frequent messages.
    """
    document = log_document(db, document_id, membership)

    # Every query is scoped by the entry's own workspace as well as the document.
    in_document = (Entry.document_id == document_id, same_workspace(Entry, membership.workspace_id))
    occurrences = func.count()

    # One pass gives the total, the level counts, the time range and the unparsed count.
    by_level = db.execute(
        select(
            Entry.level,
            occurrences.label("entries"),
            func.min(Entry.timestamp).label("first"),
            func.max(Entry.timestamp).label("last"),
            func.count(case((Entry.parse_status == "unparsed", 1))).label("unparsed"),
        )
        .where(*in_document)
        .group_by(Entry.level)
        .order_by(occurrences.desc(), Entry.level)
    ).all()

    services = db.execute(
        select(Entry.service, occurrences)
        .where(*in_document, Entry.service.is_not(None))
        .group_by(Entry.service)
        .order_by(occurrences.desc(), Entry.service)
        .limit(MAX_SERVICES)
    ).all()

    messages = db.execute(
        select(Entry.message, occurrences)
        .where(*in_document)
        .group_by(Entry.message)
        .order_by(occurrences.desc(), Entry.message)
        .limit(TOP_MESSAGES)
    ).all()

    # Masking can make two stored messages identical, so merge before reporting.
    clusters: Counter = Counter()
    for message, count in messages:
        masked = redact_text(message)[0]
        if len(masked) > MAX_CLUSTER_MESSAGE_CHARS:
            masked = masked[:MAX_CLUSTER_MESSAGE_CHARS] + " [TRUNCATED]"
        clusters[masked] += count

    firsts = [as_utc(row.first) for row in by_level if row.first is not None]
    lasts = [as_utc(row.last) for row in by_level if row.last is not None]

    return {
        "document_id": document_id,
        # The file's own details, so a log opens the same way from the document
        # list and from an investigation's evidence, and in one request.
        "document": {
            "id": document.id,
            "title": document.title,
            "status": document.status,
            "uploaded_at": _iso(as_utc(document.uploaded_at)),
            "original_filename": document.original_filename,
            "size_bytes": document.size_bytes,
        },
        "total_log_entries": sum(row.entries for row in by_level),
        "first_log_entry_at": _iso(min(firsts, default=None)),
        "last_log_entry_at": _iso(max(lasts, default=None)),
        "level_counts": {row.level: row.entries for row in by_level},
        "services": {service: count for service, count in services},
        "unparsed_count": sum(row.unparsed for row in by_level),
        "top_message_clusters": [{"message": message, "count": count} for message, count in clusters.most_common()],
        "ingest_stats": document.ingest_stats,
    }
