"""
Runbook search with a real pgvector column and its HNSW index.

The rest of the suite stores embeddings as text (USE_PGVECTOR=false), and the
column type is fixed when the app is imported, so this runs in its own process
against a database built by the migrations.
"""
import os
import subprocess
import sys

import pytest

from migration_helpers import reset_postgres

POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = """
import main, models
from database import SessionLocal, engine
from sqlalchemy import text

def vector(first, second):
    return [first, second] + [0.0] * 382

main.generate_embedding = lambda query: vector(1.0, 0.0)
with SessionLocal() as db:
    ids = []
    for name, count, stored in (("mine", 3, vector(0.6, 0.8)), ("theirs", 2000, vector(1.0, 0.0))):
        workspace = models.Workspace(name=name)
        db.add(workspace)
        db.flush()
        document = models.Document(title=name, type="runbook", status="processed", file_path="x",
                                   workspace_id=workspace.id)
        db.add(document)
        db.flush()
        db.add_all(models.DocumentChunk(document_id=document.id, workspace_id=workspace.id, chunk_order=n,
                                        chunk_text=f"{name} {n}", embedding=stored) for n in range(count))
        ids.append(workspace.id)
    db.commit()
    db.execute(text("ANALYZE document_chunks"))
    # Makes the planner prefer the vector index whenever it is usable.
    db.execute(text("SET enable_seqscan = off"))
    db.execute(text("SET enable_bitmapscan = off"))
    db.execute(text("SET enable_sort = off"))
    found = main.retrieve_relevant_chunks(db, "q", ids[0], top_k=5, threshold=0.0)
    assert [item["chunk_text"] for item in found] == ["mine 0", "mine 1", "mine 2"], found
engine.dispose()
"""


@pytest.mark.skipif(not POSTGRES_URL, reason="Set TEST_POSTGRES_URL to test Postgres.")
def test_other_workspaces_vectors_cannot_crowd_out_mine(tmp_path):
    reset_postgres(POSTGRES_URL)
    env = {**os.environ, "DATABASE_URL": POSTGRES_URL, "USE_PGVECTOR": "true", "PYTHONPATH": ROOT}

    for command in ([os.path.join(ROOT, "migrate.py")], ["-c", SCRIPT]):
        done = subprocess.run([sys.executable, *command], cwd=ROOT, env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr
    reset_postgres(POSTGRES_URL)
