"""
Runbook chunks stay inside their workspace even when the database has been damaged.

On SQLite a deleted document's id can be handed to the next document. Chunks
left behind used to be returned as that document's text, whichever workspace it
was in. Triggers now prevent that; these tests remove them to check that the
queries are safe on their own as well.
"""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

import models
from conftest import ask, upload

ALICE_RUNBOOK = b"# Alice\n\nSecret alice restart procedure for the payments cluster.\n"
BOB_RUNBOOK = b"# Bob\n\nBob restart procedure for the cache.\n"
QUERY = "restart procedure"


def as_admin(client, db, headers):
    username = client.get("/me", headers=headers).json()["username"]
    db.query(models.User).filter(models.User.username == username).update({"is_admin": True})
    db.commit()
    return headers


def drop_triggers(db):
    for name in models.WORKSPACE_SQLITE_TRIGGERS:
        db.execute(text(f"DROP TRIGGER {name}"))
    db.commit()


def bulk_delete(db, document_id):
    """A delete that skips the ORM cascade, as raw SQL would."""
    db.query(models.Document).filter(models.Document.id == document_id).delete()
    db.commit()


def texts(response):
    return [result["chunk_text"] for result in response.json()["results"]]


def test_bulk_delete_and_renumbering_of_a_runbook_are_refused(client, db, user_headers):
    alice = as_admin(client, db, user_headers)
    document_id = upload(client, alice, "a.md", ALICE_RUNBOOK).json()["id"]

    with pytest.raises(IntegrityError):
        bulk_delete(db, document_id)
    db.rollback()
    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE documents SET id = 900 WHERE id = :id"), {"id": document_id})
    db.rollback()

    assert db.query(models.DocumentChunk).count() == 1
    assert texts(client.get("/search/runbooks", headers=alice, params={"query": QUERY, "threshold": 0}))


def test_orphaned_chunks_never_appear_in_another_workspace(client, db, user_headers, other_user_headers):
    alice, bob = as_admin(client, db, user_headers), as_admin(client, db, other_user_headers)
    alice_document = upload(client, alice, "a.md", ALICE_RUNBOOK).json()["id"]
    drop_triggers(db)
    bulk_delete(db, alice_document)
    db.expunge_all()

    bob_document = upload(client, bob, "b.md", BOB_RUNBOOK).json()["id"]
    assert bob_document == alice_document, "the reused id is what made the leak possible"
    assert db.query(models.DocumentChunk).count() == 2

    found = texts(client.get("/search/runbooks", headers=bob, params={"query": QUERY, "threshold": 0}))
    assert found and all("alice" not in chunk.lower() for chunk in found)

    assert client.get("/analytics/summary", headers=bob).json()["total_chunks"] == 1
    documents = client.get("/documents", headers=bob).json()["documents"]
    assert [d["chunk_count"] for d in documents] == [1]

    incident = client.post("/incidents", headers=bob, json={"title": "cache", "description": QUERY}).json()
    answer = ask(client, bob, incident["id"], QUERY).json()
    bobs_chunks = {chunk.id for chunk in db.query(models.DocumentChunk).filter(models.DocumentChunk.chunk_text.contains("Bob"))}
    assert answer["citations"] and {citation["chunk_id"] for citation in answer["citations"]} <= bobs_chunks
    assert "alice" not in answer["answer"].lower()


def test_chunk_in_the_wrong_workspace_is_refused_by_the_database(client, db, user_headers, other_user_headers):
    alice, bob = as_admin(client, db, user_headers), as_admin(client, db, other_user_headers)
    alice_document = upload(client, alice, "a.md", ALICE_RUNBOOK).json()["id"]
    bob_workspace = db.query(models.WorkspaceMember).filter(models.WorkspaceMember.user_id == 2).one().workspace_id

    db.add(models.DocumentChunk(document_id=alice_document, workspace_id=bob_workspace, chunk_text="x", chunk_order=9))
    with pytest.raises(IntegrityError):
        db.commit()
