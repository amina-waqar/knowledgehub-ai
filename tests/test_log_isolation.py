"""
Log entries stay inside their workspace even when the database has been damaged.

On SQLite a deleted document's id can be handed to the next document. If its
entries were left behind, they used to show up in that document's summary,
whichever workspace it was in. Triggers now prevent that; these tests remove
them to check that the queries are safe on their own as well.
"""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

import models
from conftest import ask, create_incident, upload

ALICE_LOG = b"2024-06-01T10:00:00Z ERROR alice private database outage\n"
BOB_LOG = b"2024-06-01T11:00:00Z WARN bob database slow\n"


def drop_triggers(db):
    for name in models.WORKSPACE_SQLITE_TRIGGERS:
        db.execute(text(f"DROP TRIGGER {name}"))
    db.commit()


def bulk_delete(db, document_id):
    """A delete that skips the ORM cascade, as raw SQL would."""
    db.query(models.Document).filter(models.Document.id == document_id).delete()
    db.commit()


def _owner(client, db, headers):
    """Uploading still needs a global admin until Step 3."""
    db.query(models.User).filter(models.User.username == client.get("/me", headers=headers).json()["username"]).update(
        {"is_admin": True}
    )
    db.commit()
    return headers


def test_bulk_delete_of_a_log_document_is_refused(client, db, user_headers):
    document_id = upload(client, _owner(client, db, user_headers), "a.log", ALICE_LOG).json()["id"]

    with pytest.raises(IntegrityError):
        bulk_delete(db, document_id)
    db.rollback()

    assert db.query(models.LogEntry).count() == 1
    assert db.get(models.Document, document_id) is not None


def test_orphaned_entries_never_appear_in_another_workspace(client, db, user_headers, other_user_headers):
    alice, bob = _owner(client, db, user_headers), _owner(client, db, other_user_headers)
    alice_document = upload(client, alice, "a.log", ALICE_LOG).json()["id"]
    drop_triggers(db)
    bulk_delete(db, alice_document)
    db.expunge_all()

    bob_document = upload(client, bob, "b.log", BOB_LOG).json()["id"]
    assert bob_document == alice_document, "the reused id is what made the leak possible"
    assert db.query(models.LogEntry).count() == 2

    summary = client.get(f"/logs/{bob_document}/summary", headers=bob).json()
    assert summary["total_log_entries"] == 1
    assert summary["level_counts"] == {"WARN": 1}
    assert summary["top_message_clusters"] == [{"message": "bob database slow", "count": 1}]
    assert summary["first_log_entry_at"] == summary["last_log_entry_at"]
    assert summary["first_log_entry_at"].startswith("2024-06-01T11:00:00")

    assert client.get("/analytics/summary", headers=bob).json()["total_log_entries"] == 1

    incident = create_incident(client, bob, title="database outage", description="database")
    patterns = ask(client, bob, incident["id"], "database outage").json()["historical_log_patterns"]
    assert [pattern["message"] for pattern in patterns] == ["bob database slow"]
