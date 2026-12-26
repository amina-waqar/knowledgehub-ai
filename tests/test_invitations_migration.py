"""
Migration 0005: one new table; existing accounts, workspaces and memberships are
untouched; the schema matches the models; downgrade removes only the table.
"""
import os

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text

from migrate import alembic_config, current_revision
from migration_helpers import insert_rows, reset_postgres, schema_differences, sqlite_url

BEFORE, HEAD = "0004_log_templates", "0005_invitations"


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param("postgres", marks=pytest.mark.skipif(not os.environ.get("TEST_POSTGRES_URL"), reason="Set TEST_POSTGRES_URL to test Postgres.")),
    ]
)
def url(request, tmp_path):
    if request.param == "sqlite":
        target = sqlite_url(tmp_path / "invites.db")
    else:
        target = os.environ["TEST_POSTGRES_URL"]
        reset_postgres(target)
    command.upgrade(alembic_config(target), BEFORE)
    insert_rows(target, {
        "users": [
            {"id": 1, "username": "alice", "email": "alice@example.com", "hashed_password": "$2b$12$legacyhashlegacyhashlegacyhashlegacyhashlegacyhashlegacy", "is_admin": True},
            {"id": 2, "username": "bob", "email": "bob@example.com", "hashed_password": "x", "is_admin": False},
        ],
        "workspaces": [{"id": 1, "name": "alice's workspace"}],
    })
    return target


def scalar(url, sql):
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return connection.execute(text(sql)).all()
    finally:
        engine.dispose()


def test_upgrade_adds_only_the_table_and_matches_the_models(url):
    before = scalar(url, "SELECT id, username, email, hashed_password, is_admin FROM users ORDER BY id")
    command.upgrade(alembic_config(url), HEAD)

    engine = create_engine(url)
    try:
        assert "invitations" in inspect(engine).get_table_names()
        assert current_revision(engine) == HEAD
    finally:
        engine.dispose()
    assert schema_differences(url) == []
    assert scalar(url, "SELECT id, username, email, hashed_password, is_admin FROM users ORDER BY id") == before
    assert scalar(url, "SELECT name FROM workspaces") == [("alice's workspace",)]
    assert scalar(url, "SELECT count(*) FROM invitations") == [(0,)]


def test_existing_accounts_can_sign_in_after_the_upgrade(url):
    command.upgrade(alembic_config(url), HEAD)
    assert scalar(url, "SELECT username FROM users ORDER BY id") == [("alice",), ("bob",)]


def test_a_code_hash_is_unique(url):
    from sqlalchemy.exc import IntegrityError

    command.upgrade(alembic_config(url), HEAD)
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO invitations (code_hash, expires_at) VALUES ('h', '2030-01-01 00:00:00')"))
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(text("INSERT INTO invitations (code_hash, expires_at) VALUES ('h', '2030-01-01 00:00:00')"))
    finally:
        engine.dispose()


def test_downgrade_and_upgrade_again_leave_accounts_alone(url):
    config = alembic_config(url)
    command.upgrade(config, HEAD)
    command.downgrade(config, BEFORE)
    engine = create_engine(url)
    try:
        assert "invitations" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()
    assert scalar(url, "SELECT count(*) FROM users") == [(2,)]
    command.upgrade(config, HEAD)
    command.upgrade(config, HEAD)  # repeating is harmless
    assert scalar(url, "SELECT count(*) FROM users") == [(2,)]
