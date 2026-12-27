import os

import pytest
from alembic import command
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

import logs
import main
import models
from migrate import alembic_config, current_revision, missing_triggers
from migrations.sqlite_triggers import sqlite_triggers_suspended
from migration_helpers import insert_rows, reset_postgres, sqlite_url
from migration_helpers import schema_differences as all_schema_differences

BEFORE, AFTER = "0002_workspaces", "0003_log_ingestion"
# What 0004 and 0005 add. These tests stop at 0003, where the models are two revisions ahead.
ADDED_BY_0004 = ("template_hash", "correlation_id", "ix_log_entries_workspace_template", "ix_log_entries_workspace_correlation",
                 "invitations")


def schema_differences(url):
    return [diff for diff in all_schema_differences(url) if not any(name in str(diff) for name in ADDED_BY_0004)]
ALICE_WS, BOB_WS = 1, 2
TRIGGERS = {
    "trg_log_entries_workspace_insert",
    "trg_log_entries_workspace_update",
    "trg_documents_workspace_update",
    "trg_documents_delete_with_children",
    "trg_document_chunks_workspace_insert",
    "trg_document_chunks_workspace_update",
    "trg_documents_id_update",
    "trg_documents_id_reuse",
}

# Built at runtime so the repository never holds secret-looking literals.
SECRET_LOOKING_MESSAGE = "login ok " + "pass" + "word=" + "example-not-real"

# id -> (level as stored before 0003, level after 0003)
LEGACY_LEVELS = {
    100: ("ERROR", "ERROR"),
    101: ("warning", "WARN"),
    102: ("WARNING", "WARN"),
    103: ("warn", "WARN"),
    104: ("Err", "ERROR"),
    105: (None, "UNKNOWN"),
    106: ("NOTE", "UNKNOWN"),
    107: ("[INFO]", "INFO"),
    108: ("critical", "FATAL"),
    109: ("", "UNKNOWN"),
    110: (" info ", "INFO"),
    111: ("30", "UNKNOWN"),
    112: ("UNKNOWN", "UNKNOWN"),
    113: ("debug:", "DEBUG"),
    120: ("ERROR", "ERROR"),
    121: (None, "UNKNOWN"),
}

TABLE_COLUMNS_AT_0002 = {
    "users": ["id", "username", "email", "hashed_password", "is_admin", "created_at"],
    "workspaces": ["id", "name", "created_by", "created_at"],
    "workspace_members": ["id", "workspace_id", "user_id", "role", "created_at"],
    "incidents": ["id", "title", "description", "status", "severity", "creator_id", "workspace_id", "created_at"],
    "documents": ["id", "title", "file_path", "type", "status", "uploader_id", "uploaded_at", "workspace_id"],
    "document_chunks": ["id", "document_id", "chunk_text", "chunk_order", "embedding", "embedding_model"],
    "log_entries": [
        "id", "document_id", "incident_id", "timestamp", "level", "message", "raw", "numeric_value", "created_at",
    ],
    "question_logs": ["id", "incident_id", "user_id", "question", "ai_answer", "workspace_id", "answered_at"],
    "answer_feedback": ["id", "incident_id", "user_id", "question", "answer", "is_helpful", "workspace_id"],
}


def seed_rows() -> dict[str, list[dict]]:
    """Alice's workspace has two log documents and a runbook; Bob's has one log."""
    def entry(entry_id, document_id, **extra):
        return {
            "id": entry_id,
            "document_id": document_id,
            "level": LEGACY_LEVELS[entry_id][0],
            "message": f"message {entry_id}",
            "raw": f"raw line {entry_id}",
            **extra,
        }

    entries = [entry(entry_id, 20) for entry_id in range(100, 114)]
    entries[0].update(incident_id=10, numeric_value=1.5, timestamp="2024-06-01 10:44:03")
    entries[1].update(message=SECRET_LOOKING_MESSAGE, raw=SECRET_LOOKING_MESSAGE)
    entries += [entry(120, 21), entry(121, 23)]

    return {
        "users": [
            {"id": 1, "username": "alice", "email": "alice@example.com", "hashed_password": "x", "is_admin": True},
            {"id": 2, "username": "bob", "email": "bob@example.com", "hashed_password": "x", "is_admin": False},
        ],
        "workspaces": [
            {"id": ALICE_WS, "name": "alice's workspace", "created_by": 1},
            {"id": BOB_WS, "name": "bob's workspace", "created_by": 2},
        ],
        "workspace_members": [
            {"id": 1, "workspace_id": ALICE_WS, "user_id": 1, "role": "owner"},
            {"id": 2, "workspace_id": BOB_WS, "user_id": 2, "role": "owner"},
        ],
        "incidents": [{"id": 10, "title": "Checkout outage", "status": "open", "creator_id": 1, "workspace_id": ALICE_WS}],
        "documents": [
            {"id": 20, "title": "app.log", "file_path": "a.log", "type": "log", "status": "processed", "uploader_id": 1, "workspace_id": ALICE_WS},
            {"id": 21, "title": "bob.log", "file_path": "b.log", "type": "log", "status": "processed", "uploader_id": 2, "workspace_id": BOB_WS},
            {"id": 22, "title": "runbook", "file_path": "r.md", "type": "runbook", "status": "processed", "uploader_id": 1, "workspace_id": ALICE_WS},
            {"id": 23, "title": "worker.log", "file_path": "w.log", "type": "log", "status": "processed", "uploader_id": 1, "workspace_id": ALICE_WS},
        ],
        "document_chunks": [{"id": 30, "document_id": 22, "chunk_text": "restart workers", "chunk_order": 0}],
        "log_entries": entries,
        "question_logs": [{"id": 50, "incident_id": 10, "user_id": 1, "question": "why?", "ai_answer": "pool", "workspace_id": ALICE_WS}],
        "answer_feedback": [
            {"id": 60, "incident_id": 10, "user_id": 1, "question": "why?", "answer": "pool", "is_helpful": True, "workspace_id": ALICE_WS},
        ],
    }


def database_kinds():
    yield pytest.param("sqlite", id="sqlite")
    yield pytest.param(
        "postgres",
        id="postgres",
        marks=pytest.mark.skipif(not os.environ.get("TEST_POSTGRES_URL"), reason="Set TEST_POSTGRES_URL to test Postgres."),
    )


@pytest.fixture(params=database_kinds())
def empty_url(request, tmp_path):
    """A database at revision 0002 with no rows."""
    if request.param == "sqlite":
        url = sqlite_url(tmp_path / "logs.db")
    else:
        url = os.environ["TEST_POSTGRES_URL"]
        reset_postgres(url)
    command.upgrade(alembic_config(url), BEFORE)
    return url


@pytest.fixture
def seeded_url(empty_url):
    """A database at revision 0002 holding the seed rows."""
    insert_rows(empty_url, seed_rows())
    return empty_url


@pytest.fixture
def sqlite_seeded_url(tmp_path):
    url = sqlite_url(tmp_path / "logs.db")
    command.upgrade(alembic_config(url), BEFORE)
    insert_rows(url, seed_rows())
    return url


def upgrade(url, revision=AFTER):
    command.upgrade(alembic_config(url), revision)


def downgrade(url, revision=BEFORE):
    command.downgrade(alembic_config(url), revision)


def query(url: str, sql: str, **params) -> list[tuple]:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(sql), params)]
    finally:
        engine.dispose()


def execute(url: str, sql: str, **params) -> None:
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text(sql), params)
    finally:
        engine.dispose()


def revision_of(url: str) -> str | None:
    engine = create_engine(url)
    try:
        return current_revision(engine)
    finally:
        engine.dispose()


def snapshot_at_0002(url: str, skip: dict[str, set[str]] | None = None) -> dict[str, list[tuple]]:
    skip = skip or {}
    return {
        table: query(url, f"SELECT {', '.join(c for c in columns if c not in skip.get(table, set()))} FROM {table} ORDER BY id")
        for table, columns in TABLE_COLUMNS_AT_0002.items()
    }


def sqlite_triggers(url: str) -> dict[str, str]:
    return dict(query(url, "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"))


def new_entry(url: str, entry_id: int, document_id: int, workspace_id: int) -> None:
    execute(
        url,
        "INSERT INTO log_entries (id, document_id, workspace_id, message) VALUES (:id, :document_id, :workspace_id, 'm')",
        id=entry_id, document_id=document_id, workspace_id=workspace_id,
    )


def new_document(url: str, document_id: int, workspace_id: int, sha256: str | None) -> None:
    execute(
        url,
        "INSERT INTO documents (id, title, type, status, workspace_id, content_sha256) "
        "VALUES (:id, 'upload', 'log', 'processed', :workspace_id, :sha256)",
        id=document_id, workspace_id=workspace_id, sha256=sha256,
    )


# Upgrade

def test_empty_database_upgrades_to_a_schema_matching_the_models(empty_url):
    upgrade(empty_url)

    assert revision_of(empty_url) == AFTER
    assert schema_differences(empty_url) == []


def test_upgrade_keeps_every_record_and_relationship(seeded_url):
    before = snapshot_at_0002(seeded_url, skip={"log_entries": {"level"}})

    upgrade(seeded_url)

    assert snapshot_at_0002(seeded_url, skip={"log_entries": {"level"}}) == before
    assert schema_differences(seeded_url) == []


def test_upgrade_does_not_touch_messages_or_raw_lines(seeded_url):
    before = query(seeded_url, "SELECT id, message, raw FROM log_entries ORDER BY id")

    upgrade(seeded_url)

    assert query(seeded_url, "SELECT id, message, raw FROM log_entries ORDER BY id") == before
    assert (SECRET_LOOKING_MESSAGE, SECRET_LOOKING_MESSAGE) in {
        (message, raw) for _, message, raw in before
    }


def test_log_entries_take_their_documents_workspace(seeded_url):
    upgrade(seeded_url)

    mismatched = query(
        seeded_url,
        "SELECT count(*) FROM log_entries e JOIN documents d ON d.id = e.document_id "
        "WHERE e.workspace_id IS NULL OR e.workspace_id <> d.workspace_id",
    )
    by_document = dict(query(seeded_url, "SELECT DISTINCT document_id, workspace_id FROM log_entries"))

    assert mismatched == [(0,)]
    assert by_document == {20: ALICE_WS, 21: BOB_WS, 23: ALICE_WS}


def test_levels_are_normalised_and_originals_kept(seeded_url):
    upgrade(seeded_url)

    rows = query(seeded_url, "SELECT id, level, original_level, parse_status FROM log_entries ORDER BY id")

    assert {row[0]: row[1] for row in rows} == {entry_id: after for entry_id, (_, after) in LEGACY_LEVELS.items()}
    assert {row[0]: row[2] for row in rows} == {entry_id: before for entry_id, (before, _) in LEGACY_LEVELS.items()}
    assert {row[3] for row in rows} == {"legacy"}


def test_new_columns_start_empty_for_existing_rows(seeded_url):
    upgrade(seeded_url)

    documents = query(
        seeded_url,
        "SELECT count(*) FROM documents WHERE original_filename IS NOT NULL OR content_sha256 IS NOT NULL "
        "OR size_bytes IS NOT NULL OR ingest_stats IS NOT NULL",
    )
    entries = query(
        seeded_url,
        "SELECT count(*) FROM log_entries WHERE line_number IS NOT NULL OR service IS NOT NULL OR attributes IS NOT NULL",
    )

    assert documents == [(0,)]
    assert entries == [(0,)]


def test_new_entries_get_column_defaults(seeded_url):
    upgrade(seeded_url)

    new_entry(seeded_url, 900, 20, ALICE_WS)

    assert query(seeded_url, "SELECT level, parse_status FROM log_entries WHERE id = 900") == [("UNKNOWN", "parsed")]


def test_upgrade_twice_changes_nothing(seeded_url):
    upgrade(seeded_url)
    after_first = snapshot_at_0002(seeded_url)

    upgrade(seeded_url)

    assert snapshot_at_0002(seeded_url) == after_first


def test_upgrade_refuses_log_entries_without_a_document(sqlite_seeded_url):
    # Possible on SQLite, which does not enforce foreign keys by default.
    execute(sqlite_seeded_url, "INSERT INTO log_entries (id, document_id, message) VALUES (999, 404, 'orphan')")
    before = snapshot_at_0002(sqlite_seeded_url)

    with pytest.raises(RuntimeError, match="1 log entries point at documents that no longer exist"):
        upgrade(sqlite_seeded_url)

    assert revision_of(sqlite_seeded_url) == BEFORE
    assert snapshot_at_0002(sqlite_seeded_url) == before
    engine = create_engine(sqlite_seeded_url)
    assert "content_sha256" not in {c["name"] for c in inspect(engine).get_columns("documents")}
    engine.dispose()


# Downgrade

def test_downgrade_restores_exact_original_levels_including_null(seeded_url):
    before = snapshot_at_0002(seeded_url)
    upgrade(seeded_url)

    downgrade(seeded_url)

    assert revision_of(seeded_url) == BEFORE
    assert snapshot_at_0002(seeded_url) == before
    levels = dict(query(seeded_url, "SELECT id, level FROM log_entries"))
    assert levels[105] is None and levels[121] is None
    assert levels[109] == "" and levels[110] == " info "


def test_downgrade_removes_new_schema_and_upgrade_again_restores_it(seeded_url):
    upgrade(seeded_url)
    after_first = snapshot_at_0002(seeded_url)
    downgrade(seeded_url)

    engine = create_engine(seeded_url)
    inspector = inspect(engine)
    entry_columns = {c["name"] for c in inspector.get_columns("log_entries")}
    document_columns = {c["name"]: c for c in inspector.get_columns("documents")}
    entry_indexes = {i["name"] for i in inspector.get_indexes("log_entries")}
    engine.dispose()
    assert entry_columns == set(TABLE_COLUMNS_AT_0002["log_entries"])
    assert set(document_columns) == set(TABLE_COLUMNS_AT_0002["documents"])
    assert document_columns["file_path"]["nullable"] is False
    assert "ix_log_entries_level" in entry_indexes

    upgrade(seeded_url)

    assert snapshot_at_0002(seeded_url) == after_first
    assert schema_differences(seeded_url) == []


def test_downgrade_keeps_the_level_of_entries_ingested_after_upgrade(seeded_url):
    upgrade(seeded_url)
    execute(
        seeded_url,
        "INSERT INTO log_entries (id, document_id, workspace_id, message, level, original_level) "
        "VALUES (900, 20, :workspace_id, 'slow', 'WARN', 'warning'), "
        "(901, 20, :workspace_id, '502', 'ERROR', NULL)",
        workspace_id=ALICE_WS,
    )

    downgrade(seeded_url)

    assert dict(query(seeded_url, "SELECT id, level FROM log_entries WHERE id >= 900")) == {900: "WARN", 901: "ERROR"}


def test_downgrade_is_refused_when_a_document_has_no_file(seeded_url):
    upgrade(seeded_url)
    new_document(seeded_url, 40, ALICE_WS, "a" * 64)
    before = snapshot_at_0002(seeded_url)

    with pytest.raises(RuntimeError, match="1 documents have no stored file"):
        downgrade(seeded_url)

    assert revision_of(seeded_url) == AFTER
    assert snapshot_at_0002(seeded_url) == before
    assert schema_differences(seeded_url) == []


# Workspace consistency

def test_log_entry_in_another_workspace_than_its_document_is_rejected(seeded_url):
    upgrade(seeded_url)

    with pytest.raises(IntegrityError):
        new_entry(seeded_url, 900, 21, ALICE_WS)
    with pytest.raises(IntegrityError):
        new_entry(seeded_url, 901, 404, ALICE_WS)

    new_entry(seeded_url, 902, 21, BOB_WS)
    assert query(seeded_url, "SELECT count(*) FROM log_entries WHERE id >= 900") == [(1,)]


def test_moving_a_log_entry_across_workspaces_is_rejected(seeded_url):
    upgrade(seeded_url)

    with pytest.raises(IntegrityError):
        execute(seeded_url, "UPDATE log_entries SET workspace_id = :ws WHERE id = 100", ws=BOB_WS)
    with pytest.raises(IntegrityError):
        execute(seeded_url, "UPDATE log_entries SET document_id = 21 WHERE id = 100")

    execute(seeded_url, "UPDATE log_entries SET document_id = 23 WHERE id = 100")
    assert query(seeded_url, "SELECT document_id, workspace_id FROM log_entries WHERE id = 100") == [(23, ALICE_WS)]


def test_document_with_log_entries_cannot_change_workspace(seeded_url):
    upgrade(seeded_url)

    with pytest.raises(IntegrityError):
        execute(seeded_url, "UPDATE documents SET workspace_id = :ws WHERE id = 20", ws=BOB_WS)

    new_document(seeded_url, 40, ALICE_WS, None)  # no entries or chunks, so it may move
    execute(seeded_url, "UPDATE documents SET workspace_id = :ws WHERE id = 40", ws=BOB_WS)
    assert query(seeded_url, "SELECT workspace_id FROM documents WHERE id = 20") == [(ALICE_WS,)]


@pytest.mark.parametrize("foreign_keys", ["OFF", "ON"])
def test_sqlite_enforces_workspace_consistency_whatever_the_foreign_keys_pragma(sqlite_seeded_url, foreign_keys):
    upgrade(sqlite_seeded_url)
    engine = create_engine(sqlite_seeded_url)
    event.listen(engine, "connect", lambda connection, _: connection.execute(f"PRAGMA foreign_keys={foreign_keys}"))
    try:
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == (foreign_keys == "ON")
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(text(
                    "INSERT INTO log_entries (document_id, workspace_id, message) VALUES (21, :ws, 'm')"
                ), {"ws": ALICE_WS})
    finally:
        engine.dispose()


def test_sqlite_foreign_key_check_finds_no_log_entry_violations(sqlite_seeded_url):
    upgrade(sqlite_seeded_url)

    assert query(sqlite_seeded_url, "PRAGMA foreign_key_check(log_entries)") == []


def test_sqlite_triggers_exist_at_head(sqlite_seeded_url):
    upgrade(sqlite_seeded_url)

    assert set(sqlite_triggers(sqlite_seeded_url)) == TRIGGERS


def test_sqlite_triggers_are_removed_by_downgrade(sqlite_seeded_url):
    upgrade(sqlite_seeded_url)

    downgrade(sqlite_seeded_url)

    assert sqlite_triggers(sqlite_seeded_url) == {}


def test_create_all_builds_the_same_triggers_as_the_migration(tmp_path):
    migrated = sqlite_url(tmp_path / "migrated.db")
    upgrade(migrated, "head")
    created = sqlite_url(tmp_path / "created.db")
    engine = create_engine(created)
    models.Base.metadata.create_all(engine)
    engine.dispose()

    def normalised(url):
        return {name: " ".join(sql.split()) for name, sql in sqlite_triggers(url).items()}

    assert normalised(created) == normalised(migrated)
    assert set(normalised(created)) == TRIGGERS


def test_orm_relationship_fills_in_the_workspace(db):
    workspace = models.Workspace(name="team")
    db.add(workspace)
    db.flush()
    document = models.Document(title="app.log", type="log", status="processed", workspace_id=workspace.id)
    document.log_entries.append(models.LogEntry(message="boom", level="ERROR"))
    db.add(document)
    db.commit()

    entry = db.query(models.LogEntry).one()
    assert entry.workspace_id == workspace.id
    assert entry.document is document


def test_orm_rejects_a_mismatched_workspace(db):
    first, second = models.Workspace(name="one"), models.Workspace(name="two")
    db.add_all([first, second])
    db.flush()
    document = models.Document(title="app.log", type="log", status="processed", workspace_id=first.id)
    db.add(document)
    db.flush()

    db.add(models.LogEntry(document_id=document.id, workspace_id=second.id, message="boom"))
    with pytest.raises(IntegrityError):
        db.commit()


# Duplicate files

def test_same_file_twice_in_one_workspace_is_rejected(seeded_url):
    upgrade(seeded_url)
    new_document(seeded_url, 40, ALICE_WS, "a" * 64)

    with pytest.raises(IntegrityError, match="uq_documents_workspace_sha256|documents.workspace_id, documents.content_sha256"):
        new_document(seeded_url, 41, ALICE_WS, "a" * 64)


def test_same_file_in_different_workspaces_is_allowed(seeded_url):
    upgrade(seeded_url)

    new_document(seeded_url, 40, ALICE_WS, "a" * 64)
    new_document(seeded_url, 41, BOB_WS, "a" * 64)

    assert query(seeded_url, "SELECT count(*) FROM documents WHERE content_sha256 = :h", h="a" * 64) == [(2,)]


def test_documents_without_a_hash_never_conflict(seeded_url):
    upgrade(seeded_url)

    new_document(seeded_url, 40, ALICE_WS, None)
    new_document(seeded_url, 41, ALICE_WS, None)

    assert query(
        seeded_url, "SELECT count(*) FROM documents WHERE workspace_id = :ws AND content_sha256 IS NULL", ws=ALICE_WS
    ) == [(5,)]


# Deleting documents and changing ids. Postgres refuses these through its foreign
# keys; SQLite through triggers. The same tests run against both.

@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM documents WHERE id = 20", "UPDATE documents SET id = 900 WHERE id = 20",
        "DELETE FROM documents WHERE id = 22", "UPDATE documents SET id = 900 WHERE id = 22",
    ],
    ids=["delete-log", "change-id-log", "delete-runbook", "change-id-runbook"],
)
def test_document_with_log_entries_cannot_be_deleted_or_renumbered(seeded_url, statement):
    upgrade(seeded_url)
    before = query(seeded_url, "SELECT id, document_id FROM log_entries ORDER BY id")

    with pytest.raises(IntegrityError):
        execute(seeded_url, statement)

    assert query(seeded_url, "SELECT id, document_id FROM log_entries ORDER BY id") == before
    assert query(seeded_url, "SELECT count(*) FROM documents WHERE id = 20") == [(1,)]


def test_document_without_log_entries_can_be_deleted_and_renumbered(seeded_url):
    upgrade(seeded_url)
    new_document(seeded_url, 40, ALICE_WS, None)

    execute(seeded_url, "UPDATE documents SET id = 41 WHERE id = 40")
    execute(seeded_url, "DELETE FROM documents WHERE id = 41")

    assert query(seeded_url, "SELECT count(*) FROM documents WHERE id IN (40, 41)") == [(0,)]


def test_orm_delete_still_removes_a_document_and_its_entries(seeded_url):
    upgrade(seeded_url, "head")
    engine = create_engine(seeded_url)
    with Session(engine) as session:
        session.delete(session.get(models.Document, 20))
        session.commit()
    engine.dispose()

    assert query(seeded_url, "SELECT count(*) FROM documents WHERE id = 20") == [(0,)]
    assert query(seeded_url, "SELECT id FROM log_entries ORDER BY id") == [(120,), (121,)]


def test_new_document_cannot_adopt_orphaned_entries(sqlite_seeded_url):
    upgrade(sqlite_seeded_url)
    # Orphans can only appear if the delete guard was bypassed.
    execute(sqlite_seeded_url, "DROP TRIGGER trg_documents_delete_with_children")
    execute(sqlite_seeded_url, "DELETE FROM documents WHERE id = 20")

    with pytest.raises(IntegrityError, match="cannot adopt existing log entries"):
        new_document(sqlite_seeded_url, 20, BOB_WS, None)

    assert query(sqlite_seeded_url, "SELECT count(*) FROM documents WHERE id = 20") == [(0,)]


def test_workspace_scoped_log_queries_run_on_each_database(seeded_url):
    upgrade(seeded_url)

    class AliceMembership:
        workspace_id = ALICE_WS
        role = "owner"

    engine = create_engine(seeded_url)
    with Session(engine) as session:
        summary = logs.get_log_summary(20, session, AliceMembership())
        analytics = main.analytics_summary(session, AliceMembership())
        incident = session.get(models.Incident, 10)
        patterns = main.retrieve_relevant_log_patterns(session, "message", incident, top_k=50)
    engine.dispose()

    assert summary["total_log_entries"] == 14
    assert sum(summary["level_counts"].values()) == 14
    assert analytics["total_log_entries"] == 15
    assert {pattern["document_id"] for pattern in patterns} == {20, 23}


# Startup validation

def start_app(url, monkeypatch):
    engine = create_engine(url)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "wait_for_database", lambda: None)
    try:
        with TestClient(main.app):
            pass
    finally:
        engine.dispose()


@pytest.mark.parametrize("trigger", sorted(TRIGGERS))
def test_app_refuses_to_start_when_a_trigger_is_missing(sqlite_seeded_url, monkeypatch, trigger):
    upgrade(sqlite_seeded_url, "head")
    execute(sqlite_seeded_url, f"DROP TRIGGER {trigger}")
    before = snapshot_at_0002(sqlite_seeded_url)

    with pytest.raises(RuntimeError, match=f"missing required triggers: {trigger}.*docs/sqlite-migrations.md"):
        start_app(sqlite_seeded_url, monkeypatch)

    # Nothing is repaired or removed behind the operator's back.
    assert trigger not in sqlite_triggers(sqlite_seeded_url)
    assert snapshot_at_0002(sqlite_seeded_url) == before


def test_migrated_database_has_every_required_trigger(empty_url):
    upgrade(empty_url)

    engine = create_engine(empty_url)
    assert missing_triggers(engine) == []
    engine.dispose()


# Rebuilding tables in later migrations

def rebuild(url, table, keep_triggers):
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            op = Operations(MigrationContext.configure(connection))
            if keep_triggers:
                with sqlite_triggers_suspended(op):
                    with op.batch_alter_table(table, recreate="always"):
                        pass
            else:
                with op.batch_alter_table(table, recreate="always"):
                    pass
            connection.commit()
    finally:
        engine.dispose()


@pytest.mark.parametrize("table", ["documents", "log_entries", "document_chunks"])
def test_table_rebuild_with_the_helper_keeps_rows_and_triggers(sqlite_seeded_url, table):
    upgrade(sqlite_seeded_url)
    rows, triggers = snapshot_at_0002(sqlite_seeded_url), sqlite_triggers(sqlite_seeded_url)

    rebuild(sqlite_seeded_url, table, keep_triggers=True)

    assert snapshot_at_0002(sqlite_seeded_url) == rows
    assert sqlite_triggers(sqlite_seeded_url) == triggers
    assert schema_differences(sqlite_seeded_url) == []
    with pytest.raises(IntegrityError):
        new_entry(sqlite_seeded_url, 900, 21, ALICE_WS)
    with pytest.raises(IntegrityError):
        execute(sqlite_seeded_url, "DELETE FROM documents WHERE id = 20")


@pytest.mark.parametrize("table", ["documents", "log_entries", "document_chunks"])
def test_table_rebuild_without_the_helper_fails(sqlite_seeded_url, table):
    # Why the helper exists. If this stops failing, the helper can be revisited.
    upgrade(sqlite_seeded_url)

    with pytest.raises(OperationalError, match="error in trigger"):
        rebuild(sqlite_seeded_url, table, keep_triggers=False)


# Runbook chunks follow the same rules as log entries

def new_chunk(url: str, chunk_id: int, document_id: int, workspace_id: int) -> None:
    execute(
        url,
        "INSERT INTO document_chunks (id, document_id, workspace_id, chunk_text, chunk_order) "
        "VALUES (:id, :document_id, :workspace_id, 'c', 0)",
        id=chunk_id, document_id=document_id, workspace_id=workspace_id,
    )


def test_chunks_take_their_documents_workspace_and_content_is_untouched(seeded_url):
    upgrade(seeded_url)

    assert query(seeded_url, "SELECT id, document_id, workspace_id, chunk_text FROM document_chunks") == [
        (30, 22, ALICE_WS, "restart workers")
    ]


def test_chunk_in_another_workspace_than_its_document_is_rejected(seeded_url):
    upgrade(seeded_url)

    with pytest.raises(IntegrityError):
        new_chunk(seeded_url, 31, 22, BOB_WS)
    with pytest.raises(IntegrityError):
        new_chunk(seeded_url, 32, 404, ALICE_WS)
    with pytest.raises(IntegrityError):
        execute(seeded_url, "UPDATE document_chunks SET workspace_id = :ws WHERE id = 30", ws=BOB_WS)
    with pytest.raises(IntegrityError):
        execute(seeded_url, "UPDATE document_chunks SET document_id = 21 WHERE id = 30")

    new_chunk(seeded_url, 33, 22, ALICE_WS)
    assert query(seeded_url, "SELECT count(*) FROM document_chunks") == [(2,)]


def test_document_with_chunks_cannot_change_workspace(seeded_url):
    upgrade(seeded_url)

    with pytest.raises(IntegrityError):
        execute(seeded_url, "UPDATE documents SET workspace_id = :ws WHERE id = 22", ws=BOB_WS)


def test_orm_delete_removes_a_runbook_and_its_chunks(seeded_url):
    upgrade(seeded_url, "head")
    engine = create_engine(seeded_url)
    with Session(engine) as session:
        session.delete(session.get(models.Document, 22))
        session.commit()
    engine.dispose()

    assert query(seeded_url, "SELECT count(*) FROM document_chunks") == [(0,)]
    assert query(seeded_url, "SELECT count(*) FROM documents WHERE id = 22") == [(0,)]


def test_new_document_cannot_adopt_orphaned_chunks(sqlite_seeded_url):
    upgrade(sqlite_seeded_url)
    execute(sqlite_seeded_url, "DROP TRIGGER trg_documents_delete_with_children")
    execute(sqlite_seeded_url, "DELETE FROM documents WHERE id = 22")

    with pytest.raises(IntegrityError, match="cannot adopt existing log entries or chunks"):
        new_document(sqlite_seeded_url, 22, BOB_WS, None)


def test_upgrade_refuses_chunks_without_a_document(sqlite_seeded_url):
    execute(sqlite_seeded_url, "INSERT INTO document_chunks (id, document_id, chunk_text, chunk_order) VALUES (99, 404, 'x', 0)")
    before = snapshot_at_0002(sqlite_seeded_url)

    with pytest.raises(RuntimeError, match="1 runbook chunks point at documents that no longer exist"):
        upgrade(sqlite_seeded_url)

    assert revision_of(sqlite_seeded_url) == BEFORE
    assert snapshot_at_0002(sqlite_seeded_url) == before


def test_downgrade_removes_the_chunk_workspace_column(seeded_url):
    before = snapshot_at_0002(seeded_url)
    upgrade(seeded_url)

    downgrade(seeded_url)

    assert snapshot_at_0002(seeded_url) == before
    engine = create_engine(seeded_url)
    assert {c["name"] for c in inspect(engine).get_columns("document_chunks")} == set(TABLE_COLUMNS_AT_0002["document_chunks"])
    engine.dispose()
