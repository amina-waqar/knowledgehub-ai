"""
Migration 0004: two nullable columns and two indexes, no change to existing rows,
no loss of the SQLite workspace triggers, and a clean downgrade.
"""
import os

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text

from migrate import alembic_config, current_revision, missing_triggers
from migration_helpers import insert_rows, reset_postgres, schema_differences, sqlite_url

BEFORE, HEAD = "0003_log_ingestion", "0004_log_templates"
INDEXES = {"ix_log_entries_workspace_template", "ix_log_entries_workspace_correlation"}


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param("postgres", marks=pytest.mark.skipif(not os.environ.get("TEST_POSTGRES_URL"), reason="Set TEST_POSTGRES_URL to test Postgres.")),
    ]
)
def url(request, tmp_path):
    if request.param == "sqlite":
        target = sqlite_url(tmp_path / "templates.db")
    else:
        target = os.environ["TEST_POSTGRES_URL"]
        reset_postgres(target)
    command.upgrade(alembic_config(target), BEFORE)
    insert_rows(target, {
        "users": [{"id": 1, "username": "u", "email": "u@example.com", "hashed_password": "x", "is_admin": False}],
        "workspaces": [{"id": 1, "name": "w"}],
        "documents": [{"id": 1, "title": "t", "type": "log", "status": "processed", "workspace_id": 1, "content_sha256": "a" * 64}],
        "log_entries": [
            {"id": 1, "document_id": 1, "workspace_id": 1, "message": "Redis timeout after 30ms", "level": "ERROR", "parse_status": "parsed"},
            {"id": 2, "document_id": 1, "workspace_id": 1, "message": "ok", "level": "INFO", "parse_status": "parsed"},
        ],
    })
    return target


def columns(url):
    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        return ({c["name"] for c in inspector.get_columns("log_entries")}, {i["name"] for i in inspector.get_indexes("log_entries")})
    finally:
        engine.dispose()


def rows(url):
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return connection.execute(text("SELECT id, document_id, workspace_id, message, level FROM log_entries ORDER BY id")).all()
    finally:
        engine.dispose()


def revision(url):
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return current_revision(engine)
    finally:
        engine.dispose()


def test_upgrade_adds_the_columns_and_indexes_and_matches_the_models(url):
    command.upgrade(alembic_config(url), HEAD)

    names, indexes = columns(url)
    assert {"template_hash", "correlation_id"} <= names
    assert INDEXES <= indexes
    assert revision(url) == HEAD
    # 0005 (invitations) comes after this migration; it has its own test.
    assert [d for d in schema_differences(url) if "invitations" not in str(d)] == []


def test_existing_rows_are_unchanged_and_the_new_columns_are_null(url):
    before = rows(url)
    command.upgrade(alembic_config(url), HEAD)

    assert rows(url) == before
    engine = create_engine(url)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM log_entries WHERE template_hash IS NOT NULL OR correlation_id IS NOT NULL")).scalar() == 0
    engine.dispose()


def test_upgrading_twice_changes_nothing(url):
    command.upgrade(alembic_config(url), HEAD)
    before = rows(url)
    command.upgrade(alembic_config(url), HEAD)
    assert rows(url) == before and revision(url) == HEAD


def test_downgrade_removes_only_what_was_added_and_upgrade_restores_it(url):
    command.upgrade(alembic_config(url), HEAD)
    before = rows(url)

    command.downgrade(alembic_config(url), BEFORE)
    names, indexes = columns(url)
    assert not ({"template_hash", "correlation_id"} & names)
    assert not (INDEXES & indexes)
    assert rows(url) == before
    assert revision(url) == BEFORE

    command.upgrade(alembic_config(url), HEAD)
    assert INDEXES <= columns(url)[1]


def test_sqlite_workspace_triggers_survive_both_directions(tmp_path):
    target = sqlite_url(tmp_path / "triggers.db")
    command.upgrade(alembic_config(target), BEFORE)
    engine = create_engine(target)
    assert missing_triggers(engine) == []

    command.upgrade(alembic_config(target), HEAD)
    assert missing_triggers(engine) == []
    command.downgrade(alembic_config(target), BEFORE)
    assert missing_triggers(engine) == []
    engine.dispose()
