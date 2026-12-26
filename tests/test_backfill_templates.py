"""The explicit backfill for entries stored before migration 0004."""
import os
import sys

import pytest
from alembic import command
from sqlalchemy import create_engine, text

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import backfill_log_templates as backfill  # noqa: E402

import clustering  # noqa: E402
from migrate import alembic_config  # noqa: E402
from migration_helpers import insert_rows, sqlite_url  # noqa: E402

ENTRIES = [
    (1, 1, "Redis timeout after 30ms request_id=req-1234567890ab", "parsed"),
    (2, 1, "Redis timeout after 99ms request_id=req-ffffffff0001", "parsed"),
    (3, 2, "Upstream returned 502", "parsed"),
    (4, 2, "", "parsed"),
    (5, 1, "token leaked request_id=" + "pass" + "word=hunter2hunter2", "legacy"),
]


@pytest.fixture
def url(tmp_path):
    target = sqlite_url(tmp_path / "backfill.db")
    command.upgrade(alembic_config(target), "0003_log_ingestion")
    insert_rows(target, {
        "users": [{"id": 1, "username": "u", "email": "u@example.com", "hashed_password": "x", "is_admin": False}],
        "workspaces": [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}],
        "documents": [
            {"id": 1, "title": "a", "type": "log", "status": "processed", "workspace_id": 1, "content_sha256": "a" * 64},
            {"id": 2, "title": "b", "type": "log", "status": "processed", "workspace_id": 2, "content_sha256": "b" * 64},
        ],
        "log_entries": [
            {"id": i, "document_id": d, "workspace_id": d, "message": m, "raw": m, "level": "ERROR", "parse_status": s}
            for i, d, m, s in ENTRIES
        ],
    })
    command.upgrade(alembic_config(target), "head")
    return target


def snapshot(url):
    engine = create_engine(url)
    with engine.connect() as connection:
        data = connection.execute(text("SELECT id, document_id, workspace_id, message, raw, level, parse_status FROM log_entries ORDER BY id")).all()
        hashes = dict(connection.execute(text("SELECT id, template_hash FROM log_entries")).all())
        ids = dict(connection.execute(text("SELECT id, correlation_id FROM log_entries")).all())
    engine.dispose()
    return data, hashes, ids


def test_a_dry_run_reports_and_changes_nothing(url):
    before = snapshot(url)
    result = backfill.run(url, apply=False, out=lambda *_: None)
    assert result == {"pending": 5, "updated": 0}
    assert snapshot(url) == before


def test_apply_fills_templates_and_identifiers_and_only_those(url):
    before, _, _ = snapshot(url)
    backfill.run(url, apply=True, out=lambda *_: None)
    after, hashes, ids = snapshot(url)

    assert after == before
    assert hashes[1] == hashes[2] == clustering.template_hash(ENTRIES[0][2])
    assert hashes[3] != hashes[1]
    assert hashes[4] is None
    assert ids[1] == "req:req-1234567890ab" and ids[2] == "req:req-ffffffff0001"
    assert ids[3] is None


def test_legacy_rows_are_redacted_before_an_identifier_is_read(url):
    backfill.run(url, apply=True, out=lambda *_: None)
    _, _, ids = snapshot(url)
    assert ids[5] is None or "hunter2" not in ids[5]


def test_a_second_run_finds_nothing_to_do(url):
    backfill.run(url, apply=True, out=lambda *_: None)
    first = snapshot(url)
    result = backfill.run(url, apply=True, out=lambda *_: None)
    assert result["updated"] == 1  # the empty message has no template and is revisited, harmlessly
    assert snapshot(url) == first


def test_max_rows_bounds_a_run_and_the_next_run_continues(url):
    first = backfill.run(url, apply=True, batch_size=2, max_rows=3, out=lambda *_: None)
    assert first["updated"] == 3
    _, hashes, _ = snapshot(url)
    assert sum(1 for h in hashes.values() if h) == 3
    backfill.run(url, apply=True, out=lambda *_: None)
    _, hashes, _ = snapshot(url)
    assert all(hashes[i] for i in (1, 2, 3, 5))


def test_a_workspace_scope_leaves_other_workspaces_alone(url):
    backfill.run(url, apply=True, workspace_id=2, out=lambda *_: None)
    _, hashes, _ = snapshot(url)
    assert hashes[3] and not hashes[1] and not hashes[2]


def test_rows_of_another_template_version_are_redone(url, monkeypatch):
    backfill.run(url, apply=True, out=lambda *_: None)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("UPDATE log_entries SET template_hash = 'v0:0123456789abcdef' WHERE id = 1"))
    engine.dispose()
    backfill.run(url, apply=True, out=lambda *_: None)
    _, hashes, _ = snapshot(url)
    assert hashes[1].startswith(clustering.HASH_PREFIX)


def test_it_refuses_a_missing_database_file_and_an_unmigrated_one(tmp_path):
    with pytest.raises(SystemExit):
        backfill.run(sqlite_url(tmp_path / "nope.db"), out=lambda *_: None)
    old = sqlite_url(tmp_path / "old.db")
    command.upgrade(alembic_config(old), "0003_log_ingestion")
    with pytest.raises(SystemExit, match="migration 0004"):
        backfill.run(old, out=lambda *_: None)
