"""UPLOAD_DIR decides where uploads are written, deleted from and recovered."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import models
from conftest import SAMPLE_RUNBOOK, upload

ROOT = Path(__file__).resolve().parent.parent


def run_python(code: str, cwd: Path, **env) -> str:
    """A fresh interpreter, because the setting is read when the app is imported."""
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, capture_output=True, text=True, timeout=180,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "tests")]), **env},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize("value, expected", [
    ("", "uploaded_files"), ("   ", "uploaded_files"), ("manual_check_uploads", "manual_check_uploads"),
])
def test_setting_and_its_default(tmp_path, value, expected):
    output = run_python("from config import settings; print(settings.UPLOAD_DIR)", tmp_path, UPLOAD_DIR=value)

    assert output.strip() == expected


# Upload, recovery and delete in one process started with UPLOAD_DIR set, and
# nothing patched except the embedding model. It must not import conftest, which
# would overwrite UPLOAD_DIR and DATABASE_URL; the other test settings are
# already in the inherited environment.
LIFECYCLE = """
import os
from fastapi.testclient import TestClient
import main, models, recover_uploads
from config import settings
from database import Base, SessionLocal, engine

main.generate_embedding = lambda text: [1.0] * settings.EMBEDDING_DIM
Base.metadata.create_all(engine)
client = TestClient(main.app)
account = {"username": "alice", "email": "alice@example.com", "password": "correct-horse-battery"}
assert client.post("/auth/signup", json=account).status_code == 201
token = client.post("/auth/login", json=account).json()["access_token"]
headers = {"Authorization": f"Bearer {token}"}

created = client.post(
    "/admin/upload", headers=headers, data={"title": "Guide"},
    files={"file": ("guide.md", b"# Guide\\n\\nRestart the workers.\\n")},
)
assert created.status_code == 201, created.text
stored, = os.listdir("custom")
with SessionLocal() as db:
    assert os.path.dirname(db.query(models.Document).one().file_path) == "custom"

open(os.path.join("custom", "orphan.txt"), "w").close()
assert recover_uploads.main(["--apply", "--remove-unreferenced-files", "--older-than-minutes", "0"]) == 0
assert os.listdir("custom") == [stored], "only the unreferenced file is removed"

assert client.delete(f"/documents/{created.json()['id']}", headers=headers).status_code == 204
assert os.listdir("custom") == []
assert not os.path.exists("uploaded_files"), "the default directory is never touched"
print("ok")
"""


def test_upload_recovery_and_delete_use_the_configured_directory(tmp_path):
    output = run_python(
        LIFECYCLE, tmp_path, UPLOAD_DIR="custom", DATABASE_URL=f"sqlite:///{(tmp_path / 'app.db').as_posix()}"
    )

    assert output.strip().endswith("ok")


def test_delete_leaves_a_file_outside_the_configured_directory(client, db, admin_headers, tmp_path):
    """For example, a document stored before UPLOAD_DIR was changed."""
    document_id = upload(client, admin_headers, "guide.md", SAMPLE_RUNBOOK).json()["id"]
    elsewhere = tmp_path / "old-directory"
    elsewhere.mkdir()
    kept = elsewhere / "guide.md"
    kept.write_bytes(SAMPLE_RUNBOOK)
    db.get(models.Document, document_id).file_path = str(kept)
    db.commit()

    assert client.delete(f"/documents/{document_id}", headers=admin_headers).status_code == 204
    assert kept.exists()
