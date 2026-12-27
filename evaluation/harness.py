"""
Load a generated dataset into a throwaway workspace, through the real upload
endpoint, so evaluation and benchmarks measure the application as it runs.

Nothing here touches an existing database or upload folder: everything lives in
a temporary directory that the caller removes.
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# config.py reads the environment at import time, so these come first.
for key, value in {
    "SECRET_KEY": "evaluation-only-secret-key",
    "DATABASE_URL": "sqlite:///:memory:",
    "UPLOAD_DIR": "",
    "USE_PGVECTOR": "false",
    "LLM_PROVIDER": "mock",
    "LLM_MODEL": "",
    "LLM_BASE_URL": "",
    "LLM_API_KEY": "",
    "ENABLE_DEBUG_ENDPOINTS": "false",
    "BOOTSTRAP_ADMIN_USERNAME": "",
    "BOOTSTRAP_ADMIN_EMAIL": "",
    "BOOTSTRAP_ADMIN_PASSWORD": "",
    "DEMO_USERNAME": "",
    "DEMO_EMAIL": "",
    "DEMO_PASSWORD": "",
    "CORS_ORIGINS": "",
}.items():
    os.environ[key] = value

if os.environ.get("EVAL_USE_OLLAMA"):
    # The local model the application is already configured for; nothing leaves this machine.
    os.environ.update(LLM_PROVIDER="ollama", LLM_MODEL=os.environ.get("EVAL_OLLAMA_MODEL", "llama3.2:3b"),
                      LLM_BASE_URL="http://localhost:11434", LLM_TIMEOUT_SECONDS="400")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import main  # noqa: E402
import models  # noqa: E402
from database import Base, get_database  # noqa: E402
from workspaces import create_personal_workspace  # noqa: E402

PASSWORD = "evaluation-password"


class Loaded:
    def __init__(self, directory, database_url=None):
        self.directory = directory
        self.engine = create_engine(
            database_url or f"sqlite:///{os.path.join(directory, 'evaluation.db')}",
            connect_args={"check_same_thread": False} if not database_url else {},
        )
        if database_url:
            Base.metadata.drop_all(self.engine)  # the caller names a throwaway database
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, autoflush=False)
        uploads = os.path.join(directory, "uploads")
        os.makedirs(uploads, exist_ok=True)
        main.UPLOAD_DIR = uploads

        def database():
            session = self.sessions()
            try:
                yield session
            finally:
                session.close()

        main.app.dependency_overrides[get_database] = database
        self.client = TestClient(main.app)
        with self.sessions() as session:
            user = models.User(username="evaluator", email="evaluator@example.com",
                               hashed_password=main.get_password_hash(PASSWORD), is_admin=True)
            session.add(user)
            session.flush()
            create_personal_workspace(session, user)
            session.commit()
        reply = self.client.post("/auth/login", json={"username": "evaluator", "password": PASSWORD})
        self.headers = {"Authorization": f"Bearer {reply.json()['access_token']}"}

    def upload(self, root, manifest):
        for entry in manifest["files"]:
            with open(os.path.join(root, "inputs", entry["path"]), "rb") as handle:
                body = handle.read()
            reply = self.client.post(
                "/admin/upload", headers=self.headers,
                data={"title": entry["path"], "service": entry["service"]},
                files={"file": (entry["path"], body, "application/octet-stream")},
            )
            if reply.status_code != 201:
                raise RuntimeError(f"{entry['path']}: {reply.status_code} {reply.text[:200]}")

    def create_incident(self, title, description, started_at=None):
        payload = {"title": title, "description": description}
        if started_at:
            payload["started_at"] = started_at
        reply = self.client.post("/incidents", headers=self.headers, json=payload)
        if reply.status_code != 201:
            raise RuntimeError(reply.text[:200])
        return reply.json()["id"]

    def close(self):
        main.app.dependency_overrides.clear()
        self.engine.dispose()


def temporary_directory():
    return tempfile.mkdtemp(prefix="loglens-eval-")
