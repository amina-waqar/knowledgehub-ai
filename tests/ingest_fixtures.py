"""Fixtures and helpers shared by the upload tests. Import what you need into the test module."""
import asyncio
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import main
import models
from config import settings
from conftest import login
from database import Base
from migration_helpers import reset_postgres

POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL")


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(not POSTGRES_URL, reason="Set TEST_POSTGRES_URL to test Postgres."),
        ),
    ]
)
def backend(request):
    return request.param


@pytest.fixture
def session_factory(backend, tmp_path, monkeypatch):
    """Overrides the SQLite-only fixture from conftest."""
    monkeypatch.setattr(settings, "INGEST_LOCK_TIMEOUT_SECONDS", 1)
    if backend == "sqlite":
        engine = create_engine(
            f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False, "timeout": 0.5}
        )
    else:
        reset_postgres(POSTGRES_URL)
        engine = create_engine(POSTGRES_URL, pool_size=10)
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False)
    engine.dispose()


@pytest.fixture
def temp_dir(tmp_path, monkeypatch):
    """Where spooled uploads go, so leftovers can be counted."""
    path = tmp_path / "spool"
    path.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(path))
    return path


def jsonl(*events):
    return ("\n".join(json.dumps(event) for event in events) + "\n").encode()


def entries(db, document_id=None):
    query = db.query(models.LogEntry)
    if document_id is not None:
        query = query.filter(models.LogEntry.document_id == document_id)
    return query.order_by(models.LogEntry.line_number).all()


def counts(db):
    db.expire_all()
    return db.query(models.Document).count(), db.query(models.LogEntry).count()


def workspace_id_of(db, username):
    return db.query(models.WorkspaceMember).join(models.User).filter(models.User.username == username).first().workspace_id


def extra_client(session_factory):
    """A separate TestClient (own event loop) for use from another thread."""
    return TestClient(main.app)




def run_concurrently(session_factory, jobs):
    """Run each job (a callable taking a TestClient) at the same moment."""
    barrier = threading.Barrier(len(jobs))

    def run(job):
        client = TestClient(main.app)
        barrier.wait()
        return job(client)

    with ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(run, jobs))


def team_with(client, db, make_user, user_headers, roles):
    """A team workspace owned by alice, with one member per given role."""
    team = client.post("/workspaces", headers=user_headers, json={"name": "Team"}).json()["id"]
    headers = {}
    for role in roles:
        make_user(role)
        client.post(f"/workspaces/{team}/members", headers=user_headers, json={"username": role, "role": role})
        headers[role] = {**login(client, role), "X-Workspace-Id": str(team)}
    return team, {**headers, "owner": {**user_headers, "X-Workspace-Id": str(team)}}




# Driving the real ASGI app directly, so a test controls exactly what the "client" sends and when.

BOUNDARY = "xxBOUNDARYxx"
MULTIPART_HEAD = (
    f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="title"\r\n\r\nt\r\n'
    f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="a.log"\r\n'
    "Content-Type: text/plain\r\n\r\n"
).encode()
MULTIPART_TAIL = f"\r\n--{BOUNDARY}--\r\n".encode()
LOG_LINE = b"2024-06-01T10:00:00Z INFO " + b"x" * 996 + b"\n"  # 1 KiB


def multipart_chunks(megabytes: float, piece: int = 256 * 1024) -> list[bytes]:
    """A complete multipart body whose file part is `megabytes` of log lines, in pieces."""
    data = LOG_LINE * int(megabytes * 1024)
    return [MULTIPART_HEAD] + [data[i:i + piece] for i in range(0, len(data), piece)] + [MULTIPART_TAIL]


class Outcome:
    def __init__(self):
        self.status = None
        self.body = b""
        self.headers = {}
        self.fed = 0
        self.error = None

    def json(self):
        return json.loads(self.body)


async def drive(app, chunks, *, headers=None, ending="end", path="/admin/upload", declare=False, on_chunk=None):
    """
    Send `chunks` to the app as a request body, then `ending`:
      end         the body completes normally
      hang        nothing more ever arrives
      disconnect  the client goes away
      raise       the transport fails
    Returns an Outcome with the response status and how many body bytes the app consumed.
    """
    outcome = Outcome()
    merged = {"host": "t", "content-type": f"multipart/form-data; boundary={BOUNDARY}"}
    merged.update({k.lower(): v for k, v in (headers or {}).items()})
    head = [(k.encode(), v.encode()) for k, v in merged.items()]
    if declare:
        head.append((b"content-length", str(sum(map(len, chunks))).encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": path,
        "raw_path": path.encode(), "query_string": b"", "headers": head, "server": ("t", 80), "client": ("c", 1),
        "scheme": "http",
    }
    queue = list(chunks)

    async def receive():
        if queue:
            chunk = queue.pop(0)
            outcome.fed += len(chunk)
            if on_chunk:
                await on_chunk(outcome)
            return {"type": "http.request", "body": chunk, "more_body": bool(queue) or ending != "end"}
        if ending == "end":
            return {"type": "http.request", "body": b"", "more_body": False}
        if ending == "disconnect":
            return {"type": "http.disconnect"}
        if ending == "raise":
            raise ConnectionResetError("transport failed")
        await asyncio.sleep(3600)

    async def send(message):
        if message["type"] == "http.response.start":
            outcome.status = message["status"]
            outcome.headers = {k.decode().lower(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            outcome.body += message.get("body", b"")

    try:
        await app(scope, receive, send)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # the app re-raises after sending a 500
        outcome.error = exc
    return outcome


class SpoolSpy:
    """Records every spooled upload file Starlette creates, and whether it reached the disk."""

    def __init__(self):
        self.files = []
        self.rolled = 0

    @property
    def all_closed(self):
        return all(f.closed for f in self.files)


@pytest.fixture
def spool_spy(monkeypatch):
    import tempfile

    import starlette.formparsers as formparsers

    spy = SpoolSpy()

    class Spying(tempfile.SpooledTemporaryFile):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            spy.files.append(self)

        def rollover(self):
            super().rollover()
            spy.rolled += 1

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", Spying)
    return spy


def auth_headers(headers: dict) -> dict:
    """Only the headers a real client would send for authentication and workspace choice."""
    return {k: v for k, v in headers.items() if k.lower() in ("authorization", "x-workspace-id", "origin")}
