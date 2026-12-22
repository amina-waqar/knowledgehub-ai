"""
The log API: entries, summary, document list and deletion.

Every test runs on SQLite, and on PostgreSQL too when TEST_POSTGRES_URL is set.
"""
from contextlib import contextmanager

import pytest
from sqlalchemy import event

import log_ingestion
import logs
import main
import models
from config import settings
from conftest import SAMPLE_RUNBOOK, login, upload
from ingest_fixtures import (  # noqa: F401  (fixtures)
    backend,
    entries,
    jsonl,
    session_factory,
    team_with,
)

# Built at runtime so the repository holds nothing that looks like a secret.
SECRET = "hunter2-" + "not-real-value"

LOG = jsonl(
    {"ts": "2024-06-01T10:00:00Z", "level": "info", "service": "checkout", "msg": "request started"},
    {"ts": "2024-06-01T10:05:00Z", "level": "error", "service": "checkout", "msg": "payment gateway timeout"},
    {"ts": "2024-06-01T10:10:00Z", "level": "warn", "service": "cart", "msg": "slow response from redis"},
    {"ts": "2024-06-01T10:15:00Z", "level": "fatal", "service": "payments-api", "msg": "100% of workers_down"},
    {"ts": "2024-06-01T10:20:00Z", "level": "error", "service": "checkout", "msg": "payment gateway timeout"},
) + b"complete garbage line\n"


def add_log(client, headers, content=LOG, name="app.jsonl", title="App log"):
    response = upload(client, headers, name, content, title)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def fetch(client, headers, document_id, **params):
    response = client.get(f"/logs/{document_id}/entries", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def messages(page):
    return [entry["message"] for entry in page["entries"]]


def legacy_log(db, username, rows, title="Old log"):
    """A log stored before the pipeline: no hash, and nothing was redacted."""
    member = db.query(models.WorkspaceMember).join(models.User).filter(models.User.username == username).first()
    document = models.Document(
        title=title, type=models.DocumentType.LOG, status="processed",
        workspace_id=member.workspace_id, uploader_id=member.user_id,
    )
    db.add(document)
    db.flush()
    for row in rows:
        db.add(models.LogEntry(
            document_id=document.id, workspace_id=document.workspace_id, parse_status="legacy",
            level="ERROR", message=row, raw=row,
        ))
    db.commit()
    return document.id


@contextmanager
def statements(session_factory):
    """The SQL statements run while the block is active."""
    engine = session_factory.kw["bind"]
    seen = []

    def record(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


# Entries


def test_entries_are_returned_in_file_order_with_every_field(client, user_headers):
    document_id = add_log(client, user_headers)

    page = fetch(client, user_headers, document_id)

    assert page["document_id"] == document_id
    assert (page["limit"], page["offset"], page["count"], page["next_offset"]) == (50, 0, 6, None)
    assert "total" not in page
    assert [entry["line_number"] for entry in page["entries"]] == [1, 2, 3, 4, 5, 6]
    second = page["entries"][1]
    assert set(second) == {
        "id", "line_number", "timestamp", "level", "original_level", "service",
        "message", "parse_status", "attributes",
    }
    assert second["timestamp"] == "2024-06-01T10:05:00+00:00"
    assert (second["level"], second["original_level"], second["service"]) == ("ERROR", "error", "checkout")
    assert page["entries"][5]["parse_status"] == "unparsed"
    assert page["entries"][5]["timestamp"] is None


def test_raw_is_only_returned_when_asked_for(client, user_headers):
    document_id = add_log(client, user_headers)

    entry = fetch(client, user_headers, document_id, include_raw=True, limit=1)["entries"][0]

    assert '"request started"' in entry["raw"]


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"level": "ERROR"}, [2, 5]),
        ({"level": "error"}, [2, 5]),
        ({"level": ["ERROR", "FATAL"]}, [2, 4, 5]),
        ({"level": "UNKNOWN"}, [6]),
        ({"service": "checkout"}, [1, 2, 5]),
        ({"service": "Checkout"}, [1, 2, 5]),
        ({"service": "nothing"}, []),
        ({"q": "GATEWAY"}, [2, 5]),
        ({"q": "100%"}, [4]),
        ({"q": "workers_down"}, [4]),
        ({"q": "%"}, [4]),
        ({"q": "_"}, [4]),
        ({"q": "no such text"}, []),
        ({"start": "2024-06-01T10:05:00Z"}, [2, 3, 4, 5]),
        ({"end": "2024-06-01T10:05:00Z"}, [1, 2]),
        ({"start": "2024-06-01T10:05:00Z", "end": "2024-06-01T10:05:00Z"}, [2]),
        ({"start": "2024-06-01T12:10:00+02:00"}, [3, 4, 5]),
        ({"start": "2024-06-01T10:10:00"}, [3, 4, 5]),
        ({"include_unparsed": False}, [1, 2, 3, 4, 5]),
        ({"level": "ERROR", "service": "checkout", "q": "timeout", "start": "2024-06-01T10:10:00Z"}, [5]),
    ],
)
def test_filters(client, user_headers, params, expected):
    document_id = add_log(client, user_headers)

    page = fetch(client, user_headers, document_id, include_total=True, **params)

    assert [entry["line_number"] for entry in page["entries"]] == expected
    assert page["total"] == len(expected)


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 201},
        {"limit": "many"},
        {"offset": -1},
        {"offset": 10**20},
        {"level": "LOUD"},
        {"level": ["ERROR", ""]},
        {"service": "has space"},
        {"service": ""},
        {"q": "x" * 201},
        {"q": "a\x00b"},
        {"start": "yesterday"},
        {"start": "0001-01-01T00:00:00+05:00"},
        {"end": "9999-12-31T23:59:59-05:00"},
        {"start": "2024-06-02T00:00:00Z", "end": "2024-06-01T00:00:00Z"},
    ],
)
def test_bad_parameters_get_422(client, user_headers, params):
    document_id = add_log(client, user_headers)

    response = client.get(f"/logs/{document_id}/entries", headers=user_headers, params=params)

    assert response.status_code == 422, response.text


@pytest.mark.parametrize("document_id", ["0", "-1", "abc", str(2**63)])
def test_impossible_document_ids_get_422_not_500(client, user_headers, document_id):
    for method, path in (("GET", "/logs/{}/entries"), ("GET", "/logs/{}/summary"), ("DELETE", "/documents/{}")):
        response = client.request(method, path.format(document_id), headers=user_headers)
        assert response.status_code == 422, (path, response.text)


# Pagination


def numbered(count):
    return jsonl(*({"level": "info", "msg": f"event {number}"} for number in range(count)))


def test_following_next_offset_visits_every_entry_once(client, user_headers):
    document_id = add_log(client, user_headers, numbered(23))
    seen, offset = [], 0

    while offset is not None:
        page = fetch(client, user_headers, document_id, limit=5, offset=offset)
        assert page["count"] <= 5
        seen += messages(page)
        offset = page["next_offset"]

    assert seen == [f"event {number}" for number in range(23)]


def test_exactly_one_full_page_has_no_next_offset(client, user_headers):
    document_id = add_log(client, user_headers, numbered(5))

    assert fetch(client, user_headers, document_id, limit=5)["next_offset"] is None


def test_offset_past_the_end_is_an_empty_page(client, user_headers):
    document_id = add_log(client, user_headers, numbered(3))

    page = fetch(client, user_headers, document_id, offset=100, include_total=True)

    assert (page["entries"], page["next_offset"], page["total"]) == ([], None, 3)


def test_a_page_stops_early_at_the_size_limit_and_loses_nothing(client, user_headers, monkeypatch):
    monkeypatch.setattr(logs, "MAX_PAGE_CHARS", 250)
    document_id = add_log(client, user_headers, jsonl(*({"msg": f"{n} " + "x" * 98, "level": "info"} for n in range(5))))

    pages, offset = [], 0
    while offset is not None:
        page = fetch(client, user_headers, document_id, offset=offset)
        pages.append(page["count"])
        offset = page["next_offset"]

    assert pages == [2, 2, 1]


def test_one_entry_larger_than_the_size_limit_is_still_returned(client, user_headers, monkeypatch):
    monkeypatch.setattr(logs, "MAX_PAGE_CHARS", 10)
    document_id = add_log(client, user_headers, numbered(2))

    page = fetch(client, user_headers, document_id)

    assert (page["count"], page["next_offset"]) == (1, 1)


# Summary


def test_summary(client, user_headers):
    document_id = add_log(client, user_headers)

    summary = client.get(f"/logs/{document_id}/summary", headers=user_headers).json()

    assert summary["total_log_entries"] == 6
    assert summary["level_counts"] == {"ERROR": 2, "FATAL": 1, "INFO": 1, "UNKNOWN": 1, "WARN": 1}
    assert summary["first_log_entry_at"] == "2024-06-01T10:00:00+00:00"
    assert summary["last_log_entry_at"] == "2024-06-01T10:20:00+00:00"
    assert summary["services"] == {"checkout": 3, "cart": 1, "payments-api": 1}
    assert summary["unparsed_count"] == 1
    assert summary["top_message_clusters"][0] == {"message": "payment gateway timeout", "count": 2}
    assert summary["ingest_stats"]["records"] == 6


def test_summary_describes_its_own_document(client, user_headers):
    """So the explorer shows the same details however it was opened."""
    document_id = add_log(client, user_headers)

    summary = client.get(f"/logs/{document_id}/summary", headers=user_headers).json()
    listed = next(item for item in client.get("/documents", headers=user_headers).json()["documents"] if item["id"] == document_id)

    document = summary["document"]
    assert {key: document[key] for key in ("id", "title", "status", "original_filename", "size_bytes")} == {
        key: listed[key] for key in ("id", "title", "status", "original_filename", "size_bytes")
    }
    # Always an explicit UTC offset, which SQLite's stored value lacks.
    assert document["uploaded_at"].endswith("+00:00")


def test_summary_of_a_log_without_timestamps_or_services(client, user_headers):
    document_id = add_log(client, user_headers, b"just words\n", "a.log")

    summary = client.get(f"/logs/{document_id}/summary", headers=user_headers).json()

    assert summary["first_log_entry_at"] is None and summary["last_log_entry_at"] is None
    assert summary["services"] == {}
    assert summary["unparsed_count"] == 1


def test_summary_shortens_long_messages(client, user_headers):
    document_id = add_log(client, user_headers, jsonl({"level": "error", "msg": "x" * 5000}))

    message = client.get(f"/logs/{document_id}/summary", headers=user_headers).json()["top_message_clusters"][0]["message"]

    assert len(message) < 1100 and message.endswith("[TRUNCATED]")


# Query counts: the number of statements must not grow with the data.


@pytest.mark.parametrize(
    "path, expected",
    [
        ("/logs/{}/entries", 4),
        ("/logs/{}/entries?include_total=true", 5),
        ("/logs/{}/summary", 6),
    ],
)
def test_statement_count_does_not_depend_on_the_number_of_entries(
    client, session_factory, user_headers, path, expected
):
    small = add_log(client, user_headers, numbered(2))
    large = add_log(client, user_headers, numbered(120))

    for document_id in (small, large):
        with statements(session_factory) as seen:
            assert client.get(path.format(document_id), headers=user_headers).status_code == 200
        # user, membership and document, then the endpoint's own queries
        assert len(seen) == expected, seen


def test_document_list_statements_do_not_grow_with_documents(client, session_factory, db, user_headers):
    def listing():
        with statements(session_factory) as seen:
            response = client.get("/documents", headers=user_headers)
        assert response.status_code == 200
        return len(seen), response.json()["documents"]

    add_log(client, user_headers, numbered(1))
    upload(client, user_headers, "one.md", SAMPLE_RUNBOOK)
    legacy_log(db, "alice", ["a"])
    before, _ = listing()
    for number in range(2, 6):
        add_log(client, user_headers, numbered(number))
        upload(client, user_headers, f"{number}.md", SAMPLE_RUNBOOK + str(number).encode())
        legacy_log(db, "alice", ["a"] * number)

    after, documents = listing()

    assert after == before
    assert len(documents) == 15


def test_document_list_counts_and_metadata(client, db, user_headers):
    new = add_log(client, user_headers)
    old = legacy_log(db, "alice", ["a", "b", "c"])
    runbook = upload(client, user_headers, "guide.md", SAMPLE_RUNBOOK).json()

    listed = {d["id"]: d for d in client.get("/documents", headers=user_headers).json()["documents"]}

    assert (listed[new]["entry_count"], listed[new]["chunk_count"]) == (6, None)
    assert (listed[new]["original_filename"], listed[new]["size_bytes"]) == ("app.jsonl", len(LOG))
    assert (listed[old]["entry_count"], listed[old]["original_filename"]) == (3, None)
    assert (listed[runbook["id"]]["chunk_count"], listed[runbook["id"]]["entry_count"]) == (runbook["chunk_count"], None)


@pytest.mark.parametrize(
    "path",
    [
        "/logs/{}/entries?include_total=true&level=ERROR",
        "/logs/{}/entries?start=2000-01-01T00:00:00Z",
        "/logs/{}/summary",
        "/documents",
    ],
)
def test_sqlite_reads_only_the_documents_own_entries(backend, client, db, session_factory, user_headers, path):
    """Without statistics SQLite would pick a workspace index and read the whole workspace."""
    if backend != "sqlite":
        pytest.skip("PostgreSQL chooses its plans from table statistics.")
    document_id = legacy_log(db, "alice", ["a", "b"])
    engine = session_factory.kw["bind"]
    ran = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if "FROM log_entries" in statement:
            ran.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", record)
    assert client.get(path.format(document_id), headers=user_headers).status_code == 200
    event.remove(engine, "before_cursor_execute", record)

    assert ran
    with engine.connect() as connection:
        for statement, parameters in ran:
            plan = " ".join(row[-1] for row in connection.exec_driver_sql("EXPLAIN QUERY PLAN " + statement, parameters))
            assert "ix_log_entries_document_line" in plan and "ix_log_entries_workspace" not in plan, (statement, plan)


# Redaction on read, including entries stored before redaction at ingest


def test_legacy_secrets_are_masked_in_every_response_but_not_rewritten(client, db, user_headers):
    document_id = legacy_log(db, "alice", [f"login failed password={SECRET}"])

    for path in (f"/logs/{document_id}/entries?include_raw=true", f"/logs/{document_id}/summary"):
        response = client.get(path, headers=user_headers)
        assert response.status_code == 200
        assert SECRET not in response.text
        assert "[REDACTED:key_value]" in response.text

    db.expire_all()
    assert SECRET in entries(db, document_id)[0].message


def test_search_cannot_be_used_to_guess_a_masked_legacy_secret(client, db, user_headers):
    document_id = legacy_log(db, "alice", [f"login failed password={SECRET}", "login ok", "other"])

    for guess in (SECRET, SECRET[:3], f"password={SECRET[0]}"):
        page = fetch(client, user_headers, document_id, q=guess, include_total=True)
        assert (page["entries"], page["total"], page["next_offset"]) == ([], 0, None), guess


def test_search_of_a_legacy_log_still_finds_and_pages_ordinary_text(client, db, user_headers):
    document_id = legacy_log(db, "alice", [f"Login {n}" if n % 2 else f"other {n}" for n in range(10)])

    page = fetch(client, user_headers, document_id, q="LOGIN", limit=2, offset=2, include_total=True)

    assert messages(page) == ["Login 5", "Login 7"]
    assert (page["total"], page["next_offset"]) == (5, 4)
    last = fetch(client, user_headers, document_id, q="login", limit=2, offset=4, include_total=True)
    assert (messages(last), last["total"], last["next_offset"]) == (["Login 9"], 5, None)


def test_messages_that_differ_only_by_a_secret_are_one_cluster(client, db, user_headers):
    document_id = legacy_log(db, "alice", ["token=aaaaaaaa rejected", "token=bbbbbbbb rejected"])

    summary = client.get(f"/logs/{document_id}/summary", headers=user_headers).json()

    assert summary["top_message_clusters"] == [{"message": "token=[REDACTED:key_value] rejected", "count": 2}]


def test_redacting_again_on_read_changes_nothing_already_masked(client, db, user_headers):
    log = jsonl({"level": "error", "msg": f"auth failed password={SECRET}", "api_key": SECRET, "note": "plain"})
    log += f"2024-06-01T10:00:00Z ERROR Authorization: Bearer {SECRET}\n".encode()
    document_id = add_log(client, user_headers, log)

    returned = fetch(client, user_headers, document_id, include_raw=True)["entries"]

    for stored, shown in zip(entries(db, document_id), returned):
        assert (shown["message"], shown["raw"], shown["attributes"]) == (stored.message, stored.raw, stored.attributes)


# Access control


ENDPOINTS = [
    ("GET", "/logs/{}/entries"),
    ("GET", "/logs/{}/summary"),
    ("DELETE", "/documents/{}"),
]


@pytest.mark.parametrize("method, path", ENDPOINTS)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer not-a-token"}, {"Authorization": "Basic abc"}])
def test_authentication_is_required(client, db, user_headers, method, path, headers):
    document_id = add_log(client, user_headers)

    response = client.request(method, path.format(document_id), headers=headers)

    assert response.status_code == 401
    assert db.get(models.Document, document_id) is not None


@pytest.mark.parametrize("method, path", ENDPOINTS)
def test_another_workspaces_document_looks_like_a_missing_one(
    client, db, user_headers, other_user_headers, method, path
):
    document_id = add_log(client, user_headers)

    theirs = client.request(method, path.format(document_id), headers=other_user_headers)
    missing = client.request(method, path.format(document_id + 999), headers=other_user_headers)

    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    assert db.query(models.LogEntry).count() == 6


@pytest.mark.parametrize("method, path", ENDPOINTS)
def test_naming_a_workspace_you_are_not_in_is_refused(client, db, user_headers, other_user_headers, method, path):
    document_id = add_log(client, user_headers)
    alices = db.get(models.Document, document_id).workspace_id

    response = client.request(
        method, path.format(document_id), headers={**other_user_headers, "X-Workspace-Id": str(alices)}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Workspace not found."


def test_a_document_is_only_visible_from_its_own_workspace(client, db, user_headers):
    """The same user, pointing at another of their workspaces."""
    document_id = add_log(client, user_headers)
    other = client.post("/workspaces", headers=user_headers, json={"name": "Other"}).json()["id"]
    headers = {**user_headers, "X-Workspace-Id": str(other)}

    for method, path in ENDPOINTS:
        assert client.request(method, path.format(document_id), headers=headers).status_code == 404


def test_global_admins_get_no_way_into_other_workspaces(client, user_headers, admin_headers):
    document_id = add_log(client, user_headers)

    for method, path in ENDPOINTS:
        assert client.request(method, path.format(document_id), headers=admin_headers).status_code == 404


def test_roles(client, db, make_user, user_headers):
    _, headers = team_with(client, db, make_user, user_headers, ["viewer", "member", "admin"])
    document_id = add_log(client, headers["owner"])

    for role in ("viewer", "member", "admin", "owner"):
        fetch(client, headers[role], document_id)
        assert client.get(f"/logs/{document_id}/summary", headers=headers[role]).status_code == 200

    for role in ("viewer", "member"):
        response = client.delete(f"/documents/{document_id}", headers=headers[role])
        assert response.status_code == 403
    assert db.query(models.LogEntry).count() == 6

    assert client.delete(f"/documents/{document_id}", headers=headers["admin"]).status_code == 204


def test_a_removed_member_loses_access_at_once(client, db, make_user, user_headers):
    team, headers = team_with(client, db, make_user, user_headers, ["admin"])
    document_id = add_log(client, headers["owner"])
    user_id = client.get("/me", headers=headers["admin"]).json()["id"]
    client.delete(f"/workspaces/{team}/members/{user_id}", headers=headers["owner"])

    for method, path in ENDPOINTS:
        assert client.request(method, path.format(document_id), headers=headers["admin"]).status_code == 404


def test_a_runbook_is_not_a_log(client, user_headers):
    document_id = upload(client, user_headers, "guide.md", SAMPLE_RUNBOOK).json()["id"]

    for path in (f"/logs/{document_id}/entries", f"/logs/{document_id}/summary"):
        assert client.get(path, headers=user_headers).status_code == 400


# Deletion


def test_deleting_a_log_removes_only_its_own_entries_and_allows_a_new_upload(client, db, user_headers):
    first = add_log(client, user_headers)
    second = add_log(client, user_headers, numbered(3))

    response = client.delete(f"/documents/{first}", headers=user_headers)

    assert (response.status_code, response.content) == (204, b"")
    db.expire_all()
    assert db.get(models.Document, first) is None
    assert entries(db, first) == []
    assert len(entries(db, second)) == 3
    assert client.delete(f"/documents/{first}", headers=user_headers).status_code == 404
    add_log(client, user_headers)


def test_deleting_a_runbook_removes_its_chunks_and_file(client, db, user_headers, upload_dir):
    document_id = upload(client, user_headers, "guide.md", SAMPLE_RUNBOOK).json()["id"]
    assert len(list(upload_dir.iterdir())) == 1

    assert client.delete(f"/documents/{document_id}", headers=user_headers).status_code == 204

    assert db.query(models.DocumentChunk).count() == 0
    assert list(upload_dir.iterdir()) == []


def test_delete_leaves_files_that_are_shared_or_outside_the_upload_directory(client, db, user_headers, upload_dir, tmp_path):
    shared, outside = upload_dir / "shared.md", tmp_path / "keep.md"
    shared.write_text("x")
    outside.write_text("x")
    ids = []
    for path in (shared, shared, outside):
        document_id = legacy_log(db, "alice", ["a"])
        db.get(models.Document, document_id).file_path = str(path)
        db.commit()
        ids.append(document_id)

    assert client.delete(f"/documents/{ids[0]}", headers=user_headers).status_code == 204
    assert shared.exists()
    assert client.delete(f"/documents/{ids[2]}", headers=user_headers).status_code == 204
    assert outside.exists()
    assert client.delete(f"/documents/{ids[1]}", headers=user_headers).status_code == 204
    assert not shared.exists()


def test_a_document_still_being_processed_cannot_be_deleted(client, db, user_headers):
    document_id = legacy_log(db, "alice", ["a"])
    db.get(models.Document, document_id).status = "processing"
    db.commit()

    response = client.delete(f"/documents/{document_id}", headers=user_headers)

    assert (response.status_code, response.json()["code"]) == (409, "document_processing")
    assert len(entries(db, document_id)) == 1


def test_an_abandoned_processing_document_can_be_deleted(client, db, user_headers, monkeypatch):
    document_id = legacy_log(db, "alice", ["a"])
    db.get(models.Document, document_id).status = "processing"
    db.commit()
    monkeypatch.setattr(settings, "STALE_PROCESSING_MINUTES", -1)

    assert client.delete(f"/documents/{document_id}", headers=user_headers).status_code == 204


def test_delete_follows_the_global_admin_upload_switch(client, db, user_headers, monkeypatch):
    document_id = add_log(client, user_headers)
    monkeypatch.setattr(settings, "UPLOADS_REQUIRE_GLOBAL_ADMIN", True)

    assert client.delete(f"/documents/{document_id}", headers=user_headers).status_code == 403
    fetch(client, user_headers, document_id)

    db.query(models.User).filter(models.User.username == "alice").update({"is_admin": True})
    db.commit()
    assert client.delete(f"/documents/{document_id}", headers=user_headers).status_code == 204


def test_a_failed_delete_changes_nothing(client, db, user_headers, monkeypatch):
    document_id = add_log(client, user_headers)

    def fail(*args, **kwargs):
        raise RuntimeError("boom")

    real = main.delete
    monkeypatch.setattr(main, "delete", lambda model: fail() if model is models.Document else real(model))

    with pytest.raises(RuntimeError):
        client.delete(f"/documents/{document_id}", headers=user_headers)

    db.expire_all()
    assert db.get(models.Document, document_id) is not None
    assert len(entries(db, document_id)) == 6


def test_delete_gives_up_with_a_503_while_the_workspace_is_locked(client, db, session_factory, user_headers):
    document_id = add_log(client, user_headers)
    workspace_id = db.get(models.Document, document_id).workspace_id
    db.rollback()
    holder = session_factory()
    log_ingestion.lock_workspace(holder, workspace_id)  # what an upload in progress holds
    try:
        response = client.delete(f"/documents/{document_id}", headers=user_headers)
    finally:
        holder.rollback()
        holder.close()

    assert (response.status_code, response.json()["code"]) == (503, "busy")
    assert response.headers["retry-after"]
    db.expire_all()
    assert len(entries(db, document_id)) == 6


@pytest.mark.parametrize("requires_global_admin", [False, True])
def test_the_document_list_says_who_may_manage_it(
    client, db, make_user, user_headers, monkeypatch, requires_global_admin
):
    """`can_manage` must agree with what upload and delete actually allow."""
    monkeypatch.setattr(settings, "UPLOADS_REQUIRE_GLOBAL_ADMIN", requires_global_admin)
    _, headers = team_with(client, db, make_user, user_headers, ["admin", "member", "viewer"])

    allowed = {
        role: client.get("/documents", headers=headers[role]).json()["can_manage"] for role in headers
    }

    expected = not requires_global_admin
    assert allowed == {"owner": expected, "admin": expected, "member": False, "viewer": False}
    for role, may in allowed.items():
        status = client.delete("/documents/999999", headers=headers[role]).status_code
        assert status == (404 if may else 403), role
