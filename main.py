from fastapi import FastAPI, Request, Response, UploadFile, File, Form, Depends, HTTPException, Path, Query, status
from fastapi.responses import JSONResponse, FileResponse
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager, contextmanager
from typing import Annotated, Optional
from fastapi.middleware.cors import CORSMiddleware #to connect origins (react , Fastapi)
import os
import uuid
import re
import shutil
import logging
import heapq
import grounding
import investigation
import invitations
import passwords
import pseudonyms
import rate_limit
import time
import tempfile

from auth import (
    create_access_token,
    get_current_admin,
    get_current_user,
    get_password_hash,
    get_user_by_username,
    verify_password,
    waste_a_check,
)
from database import (
    DbSessionDep,
    get_database,
    engine,
    SessionLocal,
    wait_for_database,
)
from migrate import is_up_to_date, missing_triggers
from workspaces import ROLE_RANK, MembershipDep, create_personal_workspace, find_membership, require_role
from workspaces import router as workspaces_router
from logs import router as logs_router, same_workspace
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
import models

from pypdf import PdfReader  # for PDF parsing

from sentence_transformers import SentenceTransformer
import json
import asyncio

from datetime import timedelta, datetime, timezone

from pydantic import BaseModel, EmailStr, Field, field_validator

from config import settings
import llm
import log_ingestion
import log_privacy
import rag
from rag import retrieve_relevant_log_patterns  # noqa: F401 (used by tests)
import safety
import upload_access
from request_limits import (
    SCOPE_SLOT,
    RequestRejected,
    RequestSizeLimitMiddleware,
    install_multipart_cleanup,
)


def _bootstrap_account(username: str, email: str, password: str, is_admin: bool, label: str) -> None:
    """
    Create one account from environment settings, once, without ever changing an
    account that exists. A username or email that is already taken is reported and
    skipped (no secrets in the message); nothing is overwritten, and the app still
    starts.
    """
    if not (username and password):
        return
    email = email or f"{username}@loglens.local"
    db = SessionLocal()
    try:
        same_name = db.query(models.User).filter(models.User.username == username).first()
        if same_name:
            note = "" if same_name.is_admin == is_admin else f" (it is {'' if same_name.is_admin else 'not '}an admin; left as it is)"
            print(f"[bootstrap] {label} '{username}' already exists{note}; not changed.")
            return
        taken = db.query(models.User).filter(models.User.email == email).first()
        if taken:
            print(
                f"[bootstrap] {label} '{username}' was not created: the email address is already used by "
                f"account '{taken.username}'. Set a different email in the environment. Nothing was changed."
            )
            return
        account = models.User(
            username=username, email=email, hashed_password=get_password_hash(password), is_admin=is_admin,
        )
        db.add(account)
        try:
            db.flush()
            create_personal_workspace(db, account)
            db.commit()
        except Exception:
            db.rollback()
            print(f"[bootstrap] {label} '{username}' could not be created; nothing was changed.")
            return
        print(f"[bootstrap] Created {label} '{username}'.")
    finally:
        db.close()


def bootstrap_admin() -> None:
    """The first admin from BOOTSTRAP_ADMIN_* (replaces the old /debug/create-user)."""
    _bootstrap_account(
        settings.BOOTSTRAP_ADMIN_USERNAME, settings.BOOTSTRAP_ADMIN_EMAIL,
        settings.BOOTSTRAP_ADMIN_PASSWORD, True, "admin user",
    )


def bootstrap_demo_user() -> None:
    """A standard demo account from DEMO_*."""
    _bootstrap_account(
        settings.DEMO_USERNAME, settings.DEMO_EMAIL, settings.DEMO_PASSWORD, False, "demo user",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Startup work, in the order it has to happen.

    In Docker the app container starts before Postgres is ready, so we wait.
    Tables are created and upgraded by migrate.py, which runs before the app.
    """
    wait_for_database()
    if not is_up_to_date(engine):
        raise RuntimeError("Database schema is out of date. Run: python migrate.py")
    missing = missing_triggers(engine)
    if missing:
        raise RuntimeError(
            f"Database is missing required triggers: {', '.join(missing)}. Without them log "
            "entries are not protected between workspaces. Running migrate.py again will not "
            "recreate them; follow docs/sqlite-migrations.md."
        )
    bootstrap_admin()
    bootstrap_demo_user()

    # Warm the embedding model so the first upload is not slow.
    await asyncio.to_thread(get_embedding_model)

    print(f"[startup] DB: {settings.DATABASE_URL.split('@')[-1]}")
    print(f"[startup] pgvector: {settings.use_pgvector}")
    print(f"[startup] LLM provider: {settings.LLM_PROVIDER}")
    yield


app = FastAPI(
    title="LogLens AI",
    description="AI-powered incident investigation and log analysis assistant.",
    version="0.2.0",
    lifespan=lifespan,
)
app.include_router(workspaces_router)
app.include_router(logs_router)

# Uvicorn's access log would otherwise record search text.
log_privacy.install()

# Starlette closes spooled upload files only for some errors; this makes it close them for all.
install_multipart_cleanup()

# Added first so it sits inside the CORS middleware: a refused request still gets CORS headers.
app.add_middleware(RequestSizeLimitMiddleware)

app.add_middleware( 
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],  #allowing React development 
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if settings.cors_origin_list:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

# ensuring upload directory exists
UPLOAD_DIR = settings.UPLOAD_DIR
os.makedirs(UPLOAD_DIR, exist_ok=True)


#Pydantic Schemas (for requests/responses)

USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,39}$")


class UserCreate(BaseModel):
    username: str = Field(..., max_length=40)
    email: EmailStr
    password: str = Field(..., max_length=1024)
    invite_code: Optional[str] = Field(default=None, max_length=200)


class UserLogin(BaseModel):
    username: str = Field(..., max_length=200)
    password: str = Field(..., max_length=1024)


class InvitationCreate(BaseModel):
    expires_in_hours: Optional[int] = Field(default=None, ge=1)
    note: Optional[str] = Field(default=None, max_length=200)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

class AnswerFeedbackSubmit(BaseModel):
    question_log_id: int
    is_helpful: bool
    feedback_text: Optional[str] = None


class IncidentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    description: Optional[str] = None
    severity: Optional[str] = None
    status: str = "open"
    # When the problem began, if known. It narrows the logs searched for evidence.
    started_at: Optional[datetime] = None

    @field_validator("started_at")
    @classmethod
    def _not_in_the_future(cls, value):
        if value is not None:
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            if value > now + timedelta(days=1):
                raise ValueError("started_at cannot be in the future.")
            if value.year < 2000:
                raise ValueError("started_at is not a plausible date.")
        return value


@app.get("/health")
def health_check():
    """Liveness probe. Cheap, no external calls."""
    return {
        "status": "ok",
        "database": "postgres" if settings.is_postgres else "sqlite",
        "pgvector": settings.use_pgvector,
        "llm_provider": settings.LLM_PROVIDER,
        "embedding_model": settings.EMBEDDING_MODEL,
    }


@app.get("/health/llm")
async def health_check_llm():
    """
    Can the LLM provider be reached and is the model there? Runs no model, so it
    is safe to leave open: the API can be healthy while the model endpoint is
    down, and you want to know which one is broken.
    """
    return await llm.availability()


@app.post("/health/llm/inference")
async def health_check_llm_inference(
    current_admin: Annotated[models.User, Depends(get_current_admin)],
):
    """Run the model once, end to end. Global admins only: it costs real compute."""
    return await llm.inference_check()

@app.get("/hello")
def hello(name: str = "there"):
    """
    Adding a simple example endpoint.
    Query Param: name, response: "there" by default.
    Returns a JSON greeting.
    """
    message = f"Hello, {name}! Welcome to the LogLens AI API."
    return JSONResponse(content={"message": message})

# SECTION: Auth Endpoints
GENERIC_SIGNUP_FAILURE = "We could not create that account. If you already have one, sign in instead."
CLOSED_MESSAGE = "New accounts are not being created right now."
logger = logging.getLogger("loglens.auth")


def _too_many(wait: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many attempts. Please wait a little and try again.",
        headers={"Retry-After": str(wait)},
    )


@app.get("/auth/config")
def auth_config():
    """What the sign-in screen needs: whether and how people may register. No secrets."""
    mode = settings.REGISTRATION_MODE
    return {
        "registration": mode,
        "signup_available": mode in ("open", "invite"),
        "invite_required": mode == "invite",
        "password_requirements": passwords.requirements(),
        "username_requirements": "3 to 40 characters: letters, digits, dot, dash or underscore; start with a letter or digit.",
    }


@app.post("/auth/signup", status_code=status.HTTP_201_CREATED)
def signup(user_data: UserCreate, request: Request, db: DbSessionDep):
    """
    Create an account and its private personal workspace.

    Who may register is decided here, on the server, by REGISTRATION_MODE
    (closed by default). In invite mode a valid invitation is redeemed in the
    same transaction as the account: if anything fails the invitation is still
    usable. Existing usernames or emails get the same answer as any other
    failure that is not about the form, which makes enumeration harder but does
    not prevent it (a timing or a retry pattern can still differ, and only email
    verification truly closes it; see docs/authentication.md).
    """
    mode = settings.REGISTRATION_MODE
    address = rate_limit.client_address(request)
    wait = rate_limit.blocked_for("signup", address)
    if wait:
        raise _too_many(wait)
    rate_limit.record("signup", address)

    if mode == "closed":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=CLOSED_MESSAGE)

    username = user_data.username.strip()
    email = str(user_data.email).strip()
    errors = []
    if not USERNAME_PATTERN.match(username):
        errors.append("Username must be 3 to 40 characters: letters, digits, dot, dash or underscore, starting with a letter or digit.")
    errors += passwords.problems(user_data.password, username, email)
    if errors:
        raise HTTPException(status_code=422, detail=" ".join(errors))

    if mode == "invite" and not (user_data.invite_code or "").strip():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="An invitation code is required to create an account.")

    exists = (
        db.query(models.User.id)
        .filter(
            (func.lower(models.User.username) == username.lower())
            | (func.lower(models.User.email) == email.lower())
        )
        .first()
    )
    hashed = get_password_hash(user_data.password)  # the same work whether or not the account exists
    if exists:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=GENERIC_SIGNUP_FAILURE)

    new_user = models.User(username=username, email=email, hashed_password=hashed, is_admin=False)
    try:
        db.add(new_user)
        db.flush()
        if mode == "invite" and not invitations.redeem(db, user_data.invite_code, new_user.id):
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="That invitation code is not valid. It may have expired or been used. Ask for a new one.",
            )
        create_personal_workspace(db, new_user)
        db.commit()
    except HTTPException:
        raise
    except IntegrityError:
        db.rollback()  # a simultaneous signup took the name or email; the invitation is released too
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=GENERIC_SIGNUP_FAILURE)
    except Exception:
        db.rollback()
        logger.exception("signup failed")  # no request body is logged
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="We could not create the account. Please try again.")
    db.refresh(new_user)

    return {
        "id": new_user.id,
        "username": new_user.username,
        "email": new_user.email,
        "is_admin": new_user.is_admin,
        "message": "User created successfully.",
    }


@app.post("/auth/login", response_model=TokenResponse)
def login(form_data: UserLogin, request: Request, db: DbSessionDep):
    """
    Log in a user and return a JWT access token.

    Failed attempts are counted per address, per account and per account+address
    (rate_limit.py). A wrong username and a wrong password get the same answer and
    about the same work.
    """
    address = rate_limit.client_address(request)
    username = form_data.username.strip()
    wait = rate_limit.blocked_for("login", address, username)
    if wait:
        raise _too_many(wait)

    user = get_user_by_username(db, username)
    valid = False
    if user is None:
        waste_a_check(form_data.password)
    else:
        valid = verify_password(form_data.password, user.hashed_password)
    if not valid:
        rate_limit.record("login", address, username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password.",
        )
    rate_limit.forgive("login", address, username)

    token_data = {
        "sub": user.username,
        "user_id": user.id,
        "is_admin": user.is_admin,
    }

    access_token = create_access_token(data=token_data)

    return TokenResponse(access_token=access_token)


# SECTION: Invitations (global administrators only)
def _invitation_view(invitation: models.Invitation) -> dict:
    return {
        "id": invitation.id,
        "note": invitation.note,
        "status": invitations.status_of(invitation),
        "created_at": invitation.created_at,
        "expires_at": invitation.expires_at,
        "redeemed_at": invitation.redeemed_at,
        "revoked_at": invitation.revoked_at,
    }


@app.post("/admin/invitations", status_code=status.HTTP_201_CREATED)
def create_invitation(
    body: InvitationCreate,
    current_admin: Annotated[models.User, Depends(get_current_admin)],
    db: DbSessionDep,
):
    """Create a single-use invitation. The code is returned here once and never again."""
    invitation, code = invitations.create(db, current_admin.id, body.expires_in_hours, body.note)
    db.commit()
    db.refresh(invitation)
    return {**_invitation_view(invitation), "code": code}


@app.get("/admin/invitations")
def list_invitations(
    current_admin: Annotated[models.User, Depends(get_current_admin)],
    db: DbSessionDep,
):
    rows = db.query(models.Invitation).order_by(models.Invitation.id.desc()).limit(200).all()
    return {"invitations": [_invitation_view(row) for row in rows]}


@app.delete("/admin/invitations/{invitation_id}")
def revoke_invitation(
    invitation_id: int,
    current_admin: Annotated[models.User, Depends(get_current_admin)],
    db: DbSessionDep,
):
    """Revoke an unused invitation. A redeemed one cannot be revoked (the account exists)."""
    invitation = db.get(models.Invitation, invitation_id)
    if invitation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found.")
    if invitation.redeemed_at is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="That invitation has already been used.")
    if invitation.revoked_at is None:
        invitation.revoked_at = invitations.utcnow()
        db.commit()
    return _invitation_view(invitation)


# SECTION: Current user + Incident endpoints
@app.get("/me")
def read_current_user(
    current_user: Annotated[models.User, Depends(get_current_user)],
):
    """Who am I? Used by the front end to decide whether to show admin controls."""
    return {
        "id": current_user.id,
        "username": current_user.username,
        "email": current_user.email,
        "is_admin": current_user.is_admin,
    }


@app.post("/incidents", status_code=status.HTTP_201_CREATED)
def create_incident(
    payload: IncidentCreate,
    db: DbSessionDep,
    membership: MembershipDep,
):
    """Create an incident in the current workspace."""
    require_role(membership, models.WorkspaceRole.MEMBER)
    incident = models.Incident(
        title=payload.title,
        description=payload.description,
        severity=payload.severity,
        status=payload.status or models.IncidentStatus.OPEN,
        started_at=payload.started_at,
        creator_id=membership.user_id,
        workspace_id=membership.workspace_id,
    )
    db.add(incident)
    db.commit()
    db.refresh(incident)
    return _incident_to_dict(incident)


@app.get("/incidents")
def list_incidents(
    db: DbSessionDep,
    membership: MembershipDep,
    limit: int = 50,
):
    incidents = (
        db.query(models.Incident)
        .filter(models.Incident.workspace_id == membership.workspace_id)
        .order_by(models.Incident.created_at.desc())
        .limit(min(limit, 200))
        .all()
    )
    return {"count": len(incidents), "incidents": [_incident_to_dict(i) for i in incidents]}


@app.get("/incidents/{incident_id}")
def get_incident(
    incident_id: int,
    db: DbSessionDep,
    membership: MembershipDep,
):
    return _incident_to_dict(_incident_in_workspace_or_404(db, incident_id, membership.workspace_id))


@app.get("/incidents/{incident_id}/evidence")
def get_incident_evidence(
    incident_id: int,
    db: DbSessionDep,
    membership: MembershipDep,
):
    """
    The log evidence most relevant to an incident, without asking a model.

    It is the retrieval the AI answer uses, so what is shown here is what the
    answer would be built from. Any member of the workspace may read it, as they
    may read the logs.
    """
    incident = _incident_in_workspace_or_404(db, incident_id, membership.workspace_id)
    found = investigation.investigate(db, incident, "", rag.MAX_LOG_PATTERNS)
    items, _ = rag.select_log_evidence(found.items)
    return {"incident_id": incident.id, "investigation": found.summary(), "log_evidence": items}


def _incident_in_workspace_or_404(db: Session, incident_id: int, workspace_id: int) -> models.Incident:
    incident = (
        db.query(models.Incident)
        .filter(models.Incident.id == incident_id, models.Incident.workspace_id == workspace_id)
        .first()
    )
    if not incident:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found.")
    return incident


def _incident_to_dict(i: models.Incident) -> dict:
    return {
        "id": i.id,
        "title": i.title,
        "description": i.description,
        "status": i.status,
        "severity": i.severity,
        "created_at": i.created_at.isoformat() if i.created_at else None,
        "started_at": i.started_at.isoformat() if i.started_at else None,
        "creator_id": i.creator_id,
        "workspace_id": i.workspace_id,
    }


@app.get("/documents")
def list_documents(
    db: DbSessionDep,
    membership: MembershipDep,
    current_user: Annotated[models.User, Depends(get_current_user)],
    type: Optional[str] = None,
):
    """List the current workspace's documents, optionally filtered by type (log / runbook)."""
    q = db.query(models.Document).filter(models.Document.workspace_id == membership.workspace_id)
    if type:
        q = q.filter(models.Document.type == type)
    docs = q.order_by(models.Document.uploaded_at.desc(), models.Document.id.desc()).limit(200).all()

    # Counted in one grouped query per kind, instead of loading each document's rows.
    def counts_for(model, ids: list[int]) -> dict:
        if not ids:
            return {}
        rows = db.execute(
            select(model.document_id, func.count())
            .where(same_workspace(model, membership.workspace_id), model.document_id.in_(ids))
            .group_by(model.document_id)
        )
        return dict(rows.all())

    chunk_counts = counts_for(models.DocumentChunk, [d.id for d in docs if d.type == models.DocumentType.RUNBOOK])
    # The ingest stats already hold the number of entries, which never changes
    # afterwards. Only logs stored before there were stats need counting.
    logs = [d for d in docs if d.type == models.DocumentType.LOG]
    entry_counts = counts_for(models.LogEntry, [d.id for d in logs if not d.ingest_stats])
    entry_counts.update({d.id: d.ingest_stats["records"] for d in logs if d.ingest_stats})

    # So the UI offers upload and delete to exactly the people the server lets do them.
    can_manage = ROLE_RANK.get(membership.role, -1) >= ROLE_RANK[models.WorkspaceRole.ADMIN] and (
        current_user.is_admin or not settings.UPLOADS_REQUIRE_GLOBAL_ADMIN
    )

    return {
        "count": len(docs),
        "can_manage": can_manage,
        "documents": [
            {
                "id": d.id,
                "title": d.title,
                "type": d.type,
                "status": d.status,
                "uploaded_at": d.uploaded_at.isoformat() if d.uploaded_at else None,
                "chunk_count": chunk_counts.get(d.id, 0) if d.type == models.DocumentType.RUNBOOK else None,
                "entry_count": entry_counts.get(d.id, 0) if d.type == models.DocumentType.LOG else None,
                "original_filename": d.original_filename,
                "size_bytes": d.size_bytes,
            }
            for d in docs
        ],
    }


def _remove_stored_file(db: Session, path: str) -> None:
    """
    Delete a runbook's file once its document is gone. Left alone if it is
    outside the upload directory or another document still refers to it.
    """
    directory, target = os.path.realpath(UPLOAD_DIR), os.path.realpath(path)
    if os.path.dirname(target) != directory:
        return
    if db.scalar(select(models.Document.id).where(models.Document.file_path == path).limit(1)) is None:
        _remove_file(target)


@app.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    document_id: Annotated[int, Path(ge=1, le=2**31 - 1)],
    db: DbSessionDep,
    membership: MembershipDep,
):
    """
    Delete a log or runbook together with its entries and chunks.

    Allowed for the same people as uploading: workspace owners and admins, and
    only global admins among them when UPLOADS_REQUIRE_GLOBAL_ADMIN is set.
    """
    require_role(membership, models.WorkspaceRole.ADMIN)
    user_id, workspace_id = membership.user_id, membership.workspace_id

    # The workspace lock has to open the transaction, so end the one the
    # membership lookup started. Uploads take the same lock.
    db.rollback()
    try:
        log_ingestion.lock_workspace(db, workspace_id)
        # Checked again under the lock: access may have been withdrawn while waiting.
        upload_access.check_workspace_access(db, user_id, workspace_id)

        document = db.execute(
            select(models.Document.status, models.Document.uploaded_at, models.Document.file_path).where(
                models.Document.id == document_id, models.Document.workspace_id == workspace_id
            )
        ).first()
        if document is None:
            raise log_ingestion.IngestError(404, "Document not found.", code="document_not_found")
        if document.status == "processing" and not log_ingestion.is_stale(document.uploaded_at):
            raise log_ingestion.IngestError(
                409, "The document is still being processed. Try again shortly.", code="document_processing"
            )

        # Set-based deletes: the ORM cascade would load every entry into memory first.
        # Children go first, which both the foreign keys and the SQLite triggers require.
        for child in (models.LogEntry, models.DocumentChunk):
            db.execute(
                delete(child).where(child.document_id == document_id, same_workspace(child, workspace_id)),
                # Nothing is loaded in this session, so there is nothing to synchronise.
                execution_options={"synchronize_session": False},
            )
        db.execute(
            delete(models.Document).where(
                models.Document.id == document_id, models.Document.workspace_id == workspace_id
            )
        )
        db.commit()
    except log_ingestion.IngestError as exc:
        db.rollback()
        return exc.response()

    if document.file_path:
        _remove_stored_file(db, document.file_path)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# SECTION: Debug endpoints (disabled unless ENABLE_DEBUG_ENDPOINTS=true)
if settings.ENABLE_DEBUG_ENDPOINTS:

    @app.post("/debug/create-incident", status_code=status.HTTP_201_CREATED)
    def create_debug_incident(
        db: DbSessionDep,
        current_admin: Annotated[models.User, Depends(get_current_admin)],
        membership: MembershipDep,
    ):
        """Local testing helper. Requires an admin token even when enabled."""
        incident = models.Incident(
            title="Debug Test Incident",
            description="A temporary incident for RAG feature testing.",
            status=models.IncidentStatus.OPEN,
            severity="SEV-3",
            creator_id=current_admin.id,
            workspace_id=membership.workspace_id,
        )
        db.add(incident)
        db.commit()
        db.refresh(incident)
        return {"message": "Debug incident created.", "incident_id": incident.id}

# helper to detect file type
def detect_document_type(file: UploadFile) -> str:
    """
    File detection based on file extension.
    In a real system, we'd also inspect content signatures (magic numbers).
    """
    filename = file.filename or ""
    lower_name = filename.lower()

    # Common log extensions
    if lower_name.endswith((".log", ".jsonl", ".ndjson")):
        return models.DocumentType.LOG
    if lower_name.endswith(".pdf"):
        return models.DocumentType.RUNBOOK
    if lower_name.endswith(".txt") or lower_name.endswith(".md"):
        return models.DocumentType.RUNBOOK

    return models.DocumentType.OTHER


# SECTION: Embedding Model Initialization
# Global variable to hold the embedding model
embedding_model: Optional[SentenceTransformer] = None


def get_embedding_model() -> SentenceTransformer:
    """
    Lazy-load the SentenceTransformer model.
    We only load it once and reuse it to avoid expensive reloads.
    """
    global embedding_model
    if embedding_model is None:
        # Load a small, fast model suitable for CPU and local development.
        # This model is good for general-purpose sentence embeddings.
        print(f"Loading SentenceTransformer model: {settings.EMBEDDING_MODEL} ...")
        embedding_model = SentenceTransformer(settings.EMBEDDING_MODEL)
        print("Model loaded.")
    return embedding_model


def generate_embedding(text: str) -> list[float]:
    """
    Generates an embedding vector (list of floats) for a given text.
    """
    model = get_embedding_model()
    # Encode the text to get its embedding
    embedding = model.encode(text)
    # Convert numpy array to list for JSON serialization and database storage
    return embedding.tolist()

# SECTION: Cosine similarity helper for vector search
#phase 3 function
def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """
    Computes cosine similarity between two vectors.

    Cosine similarity measures how close two vectors are in direction.
    1.0 -> identical direction (very similar)
    0.0 -> orthogonal (unrelated)
    -1.0 -> opposite direction

    We assume both vectors are non-empty and of the same length.
    """
    if not vec_a or not vec_b:
        return 0.0

    # Compute dot product and magnitudes
    dot = 0.0
    mag_a = 0.0
    mag_b = 0.0
    for a, b in zip(vec_a, vec_b):
        dot += a * b
        mag_a += a * a
        mag_b += b * b

    if mag_a == 0.0 or mag_b == 0.0:
        return 0.0

    return dot / ((mag_a ** 0.5) * (mag_b ** 0.5))


# SECTION: Chunking
def chunk_text(
    text: str,
    max_chars: int = None,
    overlap: int = None,
) -> list[str]:
    """
    Split document text into overlapping chunks.

    The old approach split on blank lines and truncated anything over 2000
    characters with an ellipsis, which threw away real content: a long runbook
    section would lose everything past the cutoff, and the answer to a question
    could sit in the discarded tail.

    This version packs paragraphs up to a size limit, hard-splits paragraphs
    that are individually too long, and carries a short overlap between chunks
    so a procedure spanning a boundary is still retrievable from both sides.
    """
    max_chars = max_chars or settings.CHUNK_MAX_CHARS
    overlap = overlap or settings.CHUNK_OVERLAP_CHARS

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paragraphs:
        return []

    # Break any single paragraph that already exceeds the limit.
    pieces: list[str] = []
    for para in paragraphs:
        if len(para) <= max_chars:
            pieces.append(para)
            continue
        start = 0
        while start < len(para):
            pieces.append(para[start : start + max_chars])
            start += max_chars - overlap

    # Pack pieces into chunks.
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        if not current:
            current = piece
        elif len(current) + len(piece) + 2 <= max_chars:
            current = f"{current}\n\n{piece}"
        else:
            chunks.append(current)
            tail = current[-overlap:] if overlap else ""
            current = f"{tail}\n\n{piece}".strip() if tail else piece

    if current:
        chunks.append(current)

    return chunks


def serialize_embedding(vector: list[float]):
    """pgvector takes the list directly; SQLite needs a JSON string."""
    return vector if settings.use_pgvector else json.dumps(vector)


def deserialize_embedding(stored) -> list[float]:
    if stored is None:
        return []
    if isinstance(stored, str):
        try:
            return json.loads(stored)
        except json.JSONDecodeError:
            return []
    return list(stored)


# SECTION: Retrieval
def retrieve_relevant_chunks(
    db: Session,
    query: str,
    workspace_id: int,
    top_k: int = None,
    threshold: float = None,
) -> list[dict]:
    """
    Semantic search over runbook chunks.

    On Postgres with pgvector the database compares the workspace's vectors and
    returns only top_k rows. On SQLite the comparison is done in Python. Both
    look at every chunk of the workspace, which the document quota keeps bounded.
    """
    top_k = top_k or settings.TOP_K_CHUNKS
    threshold = settings.SIMILARITY_THRESHOLD if threshold is None else threshold

    query_embedding = generate_embedding(query)

    chunk, document = models.DocumentChunk, models.Document
    in_workspace = (
        chunk.workspace_id == workspace_id,
        document.workspace_id == workspace_id,
        document.type == models.DocumentType.RUNBOOK,
        chunk.embedding.isnot(None),
    )
    same_document = (document.id == chunk.document_id) & (document.workspace_id == chunk.workspace_id)
    details = select(
        chunk.id, chunk.chunk_order, chunk.chunk_text, document.id.label("document_id"), document.title
    ).join(document, same_document)

    if settings.use_pgvector:
        # cosine_distance = 1 - cosine_similarity. The "+ 0" keeps PostgreSQL from
        # using the HNSW index, which searches every workspace's vectors first and
        # filters afterwards, and so can return nothing for a small workspace.
        distance = chunk.embedding.cosine_distance(query_embedding)
        rows = db.execute(
            details.add_columns(distance.label("distance")).where(*in_workspace)
            .order_by(distance + 0, chunk.id).limit(top_k)
        ).all()
        ranked = [(1.0 - float(row.distance), row) for row in rows]
    else:
        # Scores vectors a batch at a time and keeps only the best ids; the text
        # of just those is read afterwards.
        def scores():
            statement = select(chunk.id, chunk.embedding).join(document, same_document).where(*in_workspace)
            with db.execute(statement.execution_options(yield_per=200)) as result:
                for chunk_id, stored in result:
                    vector = deserialize_embedding(stored)
                    if vector:
                        yield cosine_similarity(query_embedding, vector), -chunk_id

        best = heapq.nlargest(top_k, scores())
        by_id = {}
        if best:
            ids = [-negated for _, negated in best]
            by_id = {row.id: row for row in db.execute(details.where(chunk.id.in_(ids), *in_workspace))}
        ranked = [(similarity, by_id[-negated]) for similarity, negated in best if -negated in by_id]

    return [
        {
            "similarity": similarity,
            "chunk_id": row.id,
            "document_id": row.document_id,
            "document_title": row.title,
            "chunk_order": row.chunk_order,
            "chunk_text": row.chunk_text,
        }
        for similarity, row in ranked
        if similarity >= threshold
    ]


logger = logging.getLogger("loglens.upload")
ask_logger = logging.getLogger("loglens.ask")


@app.exception_handler(RequestRejected)
async def request_rejected_handler(request: Request, exc: RequestRejected):
    return JSONResponse(
        status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code}, headers=exc.headers
    )


@app.exception_handler(DBAPIError)
async def database_error_handler(request: Request, exc: DBAPIError):
    """Any database error, on any route: a short safe answer, never the driver's message or SQL."""
    return log_ingestion.database_error_response(exc)


def _remove_file(path: Optional[str]) -> None:
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


@contextmanager
def worker_session():
    """
    A database session owned by one worker thread: created, used, rolled back
    and closed there. The request's own session is never shared with a worker,
    so a cancelled request cannot close it from under the worker.
    """
    provider = app.dependency_overrides.get(get_database, get_database)
    generator = provider()
    db = next(generator)
    try:
        yield db
    finally:
        try:
            db.rollback()
        finally:
            generator.close()  # runs the provider's cleanup, which closes the session


def _ingest_runbook(
    db: Session,
    *,
    file,
    extension: str,
    title: str,
    original_filename: str,
    workspace_id: int,
    uploader_id: int,
    recheck,
) -> dict:
    """
    Store, parse, chunk and embed a runbook. Blocking: runs in a worker thread.
    Runbooks keep their file on disk (unlike logs) and are not deduplicated.
    """
    log_ingestion.check_runbook_content(file, extension)

    file_path = os.path.join(UPLOAD_DIR, f"{uuid.uuid4()}{extension}")
    document_id = None
    try:
        with open(file_path, "wb") as out:
            shutil.copyfileobj(file, out, 1024 * 1024)
        size_bytes = os.path.getsize(file_path)

        # Same per-workspace lock as logs, so the document quota holds under concurrency.
        db.rollback()
        log_ingestion.lock_and_check_documents(db, workspace_id, None, recheck)
        document = models.Document(
            title=title,
            file_path=file_path,
            type=models.DocumentType.RUNBOOK,
            status="processing",
            uploader_id=uploader_id,
            workspace_id=workspace_id,
            original_filename=original_filename,
            size_bytes=size_bytes,
        )
        db.add(document)
        db.commit()
        document_id = document.id
        result = {"id": document_id, "title": title, "type": models.DocumentType.RUNBOOK, "status": "processed"}
    except BaseException:
        db.rollback()
        _remove_file(file_path)
        raise

    # From here the document exists as "processing". Any failure before the final
    # commit marks it failed (which frees its place in the quota) and removes the file.
    try:
        full_text = ""
        if extension.lower() == ".pdf":
            reader = PdfReader(file_path)
            for page in reader.pages:
                full_text += (page.extract_text() or "") + "\n"
        else:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                full_text = f.read()

        # Overlapping chunking. See chunk_text() for why this replaced the
        # old split-on-blank-line-and-truncate approach.
        raw_chunks = chunk_text(full_text)
        if not raw_chunks and full_text.strip():
            raw_chunks = [full_text.strip()]
        elif not raw_chunks:
            raise log_ingestion.IngestError(
                422, "Document contains no extractable text content.", code="no_text_content"
            )

        db.add_all(
            models.DocumentChunk(
                document_id=document_id,
                workspace_id=workspace_id,
                chunk_text=text_piece,
                chunk_order=i,
                embedding=serialize_embedding(generate_embedding(text_piece)),
                embedding_model=settings.EMBEDDING_MODEL,
            )
            for i, text_piece in enumerate(raw_chunks)
        )
        db.execute(update(models.Document).where(models.Document.id == document_id).values(status="processed"))
        # Embedding can take a while: confirm the uploader still has access before persisting.
        if recheck is not None:
            recheck(db)
        result["chunk_count"] = len(raw_chunks)
        result["message"] = "Runbook/document uploaded, parsed, chunked, and embeddings generated."
        db.commit()
    except BaseException as exc:
        db.rollback()
        try:
            db.execute(update(models.Document).where(models.Document.id == document_id).values(status="failed"))
            db.commit()
        except Exception:
            # Left as "processing": it stops counting toward the quota once it is stale.
            db.rollback()
        _remove_file(file_path)
        if isinstance(exc, log_ingestion.IngestError):
            raise
        logger.error("runbook processing failed: %s", log_ingestion.safe_summary(exc))
        if isinstance(exc, Exception):
            raise log_ingestion.IngestError(500, "Failed to process the document.", code="upload_failed") from None
        raise

    # Committed: the upload succeeded and its file is kept. Nothing below may undo that.
    return result


def _worker(doc_type: str, owned_file, slot, user_id: int, workspace_id: int, **kwargs) -> dict:
    """
    Runs in a worker thread and owns everything it touches: its own database
    session, the uploaded file and the admission slot. All three are released
    here, when the work has actually finished, whether or not the request that
    started it is still around.
    """
    try:
        with worker_session() as db:
            def recheck(session: Session) -> None:
                upload_access.check_workspace_access(session, user_id, workspace_id)

            with log_ingestion.gate.slot():
                if doc_type == models.DocumentType.LOG:
                    return log_ingestion.ingest_log(
                        db,
                        file=owned_file,
                        workspace_id=workspace_id,
                        uploader_id=user_id,
                        title=kwargs["title"],
                        original_filename=kwargs["original_filename"],
                        service=kwargs["service"],
                        recheck=recheck,
                    )
                return _ingest_runbook(
                    db,
                    file=owned_file,
                    extension=kwargs["extension"],
                    title=kwargs["title"],
                    original_filename=kwargs["original_filename"],
                    workspace_id=workspace_id,
                    uploader_id=user_id,
                    recheck=recheck,
                )
    finally:
        try:
            owned_file.close()
        finally:
            if slot is not None:
                slot.release()


def _worker_finished(state: dict, future) -> None:
    """Retrieves the worker's outcome so it is never lost; logs it if nobody is waiting for it."""
    if future.cancelled():
        return
    exc = future.exception()
    if exc is not None and state["abandoned"] and not isinstance(exc, log_ingestion.IngestError):
        logger.error("upload failed after its request ended: %s", log_ingestion.safe_summary(exc))


@app.post("/admin/upload", status_code=status.HTTP_201_CREATED)
async def upload_document(
    request: Request,
    title: Annotated[str, Form(...)],
    file: Annotated[UploadFile, File(...)],
    current_user: Annotated[models.User, Depends(get_current_user)],
    membership: MembershipDep,
    service: Annotated[Optional[str], Form()] = None,
):
    """
    Upload a log file or a runbook into the current workspace.

    Allowed for workspace owners and admins. Set UPLOADS_REQUIRE_GLOBAL_ADMIN
    to additionally require a global admin (for a public demo).

    Before the body is read, RequestSizeLimitMiddleware has already admitted the
    request, authenticated it and checked this permission. Here it is checked
    again, then the work is handed to a worker thread that owns it from then on.

    - Logs (.log/.jsonl/.ndjson): checked, parsed and stored as LogEntry rows in
      one transaction. The original file is not kept.
    - Runbooks (.pdf/.txt/.md): saved, chunked and embedded.
    """
    try:
        require_role(membership, models.WorkspaceRole.ADMIN)
        if settings.UPLOADS_REQUIRE_GLOBAL_ADMIN and not current_user.is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not enough permissions (admin required)",
            )

        if not file.filename:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File must have a name.")

        doc_type = detect_document_type(file)
        if doc_type not in (models.DocumentType.LOG, models.DocumentType.RUNBOOK):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unsupported file type. Please upload .log, .jsonl, .ndjson, .pdf, .txt, or .md files.",
            )

        try:
            clean_title = log_ingestion.clean_title(title)
            clean_service = log_ingestion.clean_upload_service(service)
        except log_ingestion.IngestError as exc:
            return exc.response()
        original_filename = log_ingestion.clean_filename(file.filename)
        extension = os.path.splitext(file.filename)[1][:10]
        if not re.fullmatch(r"\.[A-Za-z0-9]*", extension):
            extension = ""

        # Hand the file to the worker. FastAPI closes the form's files when this request
        # ends, even if it is cancelled; a stand-in takes the original's place so that
        # cannot close the file under the worker, which closes it itself.
        owned_file = file.file
        file.file = tempfile.SpooledTemporaryFile(max_size=1024)
        slot = request.scope.get(SCOPE_SLOT)
        if slot is not None:
            slot.handed_off = True  # the worker releases it when the work is done

        # Everything below blocks (hashing, parsing, embeddings, database), so it
        # runs in a worker thread. shield(): if this request is cancelled the worker
        # carries on and finishes (or rolls back) on its own.
        state = {"abandoned": False}
        worker = asyncio.ensure_future(
            run_in_threadpool(
                _worker,
                doc_type,
                owned_file,
                slot,
                current_user.id,
                membership.workspace_id,
                extension=extension,
                title=clean_title,
                original_filename=original_filename,
                service=clean_service,
            )
        )
        worker.add_done_callback(lambda future: _worker_finished(state, future))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            state["abandoned"] = True
            raise
        except Exception as exc:
            return log_ingestion.error_response(exc)
    finally:
        await file.close()


#phase 3
@app.get("/search/runbooks", response_model=dict)
def search_runbooks(
    query: str,
    db: DbSessionDep,
    membership: MembershipDep,
    top_k: Annotated[int, Query(ge=1, le=20)] = 5,
    threshold: float = 0.0,
):
    """
    Semantic search over runbook chunks.

    Retrieval now lives in retrieve_relevant_chunks() so that this endpoint and
    the RAG endpoint cannot drift apart. Default threshold is 0.0 here because
    when you are inspecting search quality you want to see the weak matches too.
    """
    results = retrieve_relevant_chunks(
        db, query, membership.workspace_id, top_k=top_k, threshold=threshold
    )

    return {
        "query": query,
        "top_k": top_k,
        "threshold": threshold,
        "backend": "pgvector" if settings.use_pgvector else "python",
        "result_count": len(results),
        "results": [
            {**r, "similarity": round(float(r["similarity"]), 4)} for r in results
        ],
    }


# SECTION: RAG Endpoint for Incident Investigation
@app.post("/incidents/{incident_id}/ask", response_model=dict)
async def ask_incident_assistant(
    incident_id: int,
    question: Annotated[str, Form(...)],
    db: DbSessionDep,
    membership: MembershipDep,
    top_k_chunks: Annotated[Optional[int], Query(ge=1, le=rag.MAX_RUNBOOK_CHUNKS)] = None,
):
    """
    Ask a question about an incident, answered from the workspace's runbooks and logs.

    Flow: check access -> retrieve -> build a bounded, redacted prompt (rag.py)
    -> call the configured LLM -> check access again -> save the question and answer.
    """
    began = time.perf_counter()
    incident = _incident_in_workspace_or_404(db, incident_id, membership.workspace_id)
    require_role(membership, models.WorkspaceRole.MEMBER)

    question = question.strip()
    if not question:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Question cannot be empty.",
        )
    if len(question) > rag.MAX_QUESTION_CHARS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"The question is too long. The limit is {rag.MAX_QUESTION_CHARS} characters.",
        )
    # Masked before anything else, so a pasted secret is neither sent nor stored.
    question = pseudonyms.mask(rag.clean(question), membership.workspace_id)

    top_k = min(top_k_chunks or settings.TOP_K_CHUNKS, rag.MAX_RUNBOOK_CHUNKS)

    # Retrieval happens off the event loop: embedding a query is CPU-bound and
    # would otherwise block every other request on this worker.
    relevant_chunks = await asyncio.to_thread(
        retrieve_relevant_chunks, db, question, incident.workspace_id, top_k
    )
    if not relevant_chunks:
        # A general question ("what should I check first?") says nothing about the subject, so a runbook that
        # fits the incident is missed. Try again with what the incident is about.
        about = " ".join(part for part in (incident.title, incident.description) if part)[:600]
        if about:
            relevant_chunks = await asyncio.to_thread(
                retrieve_relevant_chunks, db, f"{about}. {question}", incident.workspace_id, top_k
            )
    # The one retrieval of log evidence; /incidents/{id}/evidence runs the same code.
    found = await asyncio.to_thread(investigation.investigate, db, incident, question, rag.MAX_LOG_PATTERNS)
    found_patterns = found.items

    incident_record, incident_withheld = rag.build_incident(incident.title, incident.description)
    incident_record = pseudonyms.mask_structure(incident_record, incident.workspace_id)
    runbook_records, citations, omitted_chunks = rag.build_runbook_context(relevant_chunks)
    patterns, log_records = rag.select_log_evidence(found_patterns)
    evidence = rag.build_evidence(incident_record, runbook_records, log_records)
    workspace_id, user_id = membership.workspace_id, membership.user_id
    # Give the connection back: the model can take minutes, and nothing is pending.
    db.rollback()

    # Only our own words and the engineer's question; everything else is evidence.
    if citations:
        system_prompt = llm.GROUNDED_SYSTEM_PROMPT
        task = (
            "Use the runbook excerpts as the primary troubleshooting source and cite "
            "them like [1]. Use log records only as supporting evidence about patterns "
            "that occurred before. Do not claim a log pattern is the confirmed cause "
            "of the current incident."
        )
        grounded = True
        message = (
            "Answer generated from runbook context and related historical "
            "log patterns."
            if patterns
            else "Answer generated from runbook context."
        )
    else:
        system_prompt = llm.UNGROUNDED_SYSTEM_PROMPT
        task = (
            "No relevant runbook guidance was retrieved. Say that no official runbook "
            "guidance was found. Log records are supporting evidence only; do not "
            "present a log pattern as the confirmed cause of the current incident."
        )
        grounded = False
        message = (
            "No runbook content cleared the similarity threshold. "
            "Related historical log patterns were included as supporting evidence."
            if patterns
            else (
                "No runbook content or related historical log patterns were found. "
                "Answer is general guidance only."
            )
        )
    if patterns:
        task += (
            " Answer in four short parts: Observed, Possible explanations (hypotheses), What to check next, "
            "Still unknown. End each Observed sentence with the log record it comes from, like [L1]; "
            "state nothing the records do not show; do not invent references; say where evidence conflicts or is missing. "
            f"The log evidence was rated {found.strength} for relevance to this incident. "
            "That rating is about how well the logs match, not how likely any cause is. "
            "If the evidence fits more than one explanation, say so and name them; do not pick one without support. "
            "Write for someone who may not be an engineer: plain words, and explain any technical term you must use."
            + (" A review of the logs found more than one explanation that fits about equally well." if found.assessment.get("competing") else "")
        )
    user_prompt = f"Question from the engineer: {question}\n\n{task}"
    prompt_chars = len(system_prompt) + len(evidence) + len(user_prompt)

    retrieved = time.perf_counter()
    result = await llm.generate(system_prompt, user_prompt, evidence)
    generated = time.perf_counter()

    # What the model wrote is not trusted either.
    safety_runbooks = [(int(record["ref"]), record["text"]) for record in runbook_records]
    safety_other = "\n".join(
        [question, incident_record["title"], incident_record["description"]]
        + [record["recorded_message"] for record in log_records]
    )
    checked = safety.check_answer(result.text, safety_runbooks, safety_other)
    answer = pseudonyms.mask(checked.answer, workspace_id)
    # Citations and support are checked against what the model was actually given. These checks
    # find a made-up reference or a sentence that does not match its source; they do not prove a
    # sentence true.
    sent_logs = {r["ref"]: " ".join(str(v) for v in r.values() if isinstance(v, (str, int))) for r in log_records}
    sent_runbooks = {str(r["ref"]): str(r.get("text", r)) for r in runbook_records}
    grounding_report = grounding.check(answer, sent_logs, sent_runbooks)
    grounding_report["used"] = "model"
    if checked.status != "blocked" and not result.degraded and (patterns or citations):
        usable, why_not = grounding.acceptable(grounding_report, needs_citations=bool(patterns))
        if not usable and patterns:
            # The replacement quotes log lines, so it passes the same output check as the model's text.
            replacement = safety.check_answer(grounding.fallback_text(found.assessment, found_patterns), safety_runbooks, safety_other)
            if replacement.status != "passed":
                checked = replacement
            # The reason travels in grounding.fallback_reason; the screen shows it once, as a notice.
            answer = pseudonyms.mask(replacement.answer, workspace_id)
            grounding_report["used"] = "deterministic_fallback"
            grounding_report["fallback_reason"] = why_not
        elif grounding_report["invalid_citations"]:
            answer = grounding.strip_invalid(answer, grounding_report["invalid_citations"])
    withheld = (
        (["incident"] if incident_withheld else [])
        + [str(c["source_number"]) for c in citations if c["withheld"]]
        + [p["reference"] for p in patterns if p["withheld"]]
    )
    if withheld and not result.degraded:
        answer += (
            "\n\nSafety notice: some evidence contained text addressed to an AI assistant "
            f"({', '.join(withheld)}). That text was not sent to the model. Check the source."
        )

    # Access may have been withdrawn while the model was working.
    current = find_membership(db, user_id, workspace_id)
    if current is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found.")
    require_role(current, models.WorkspaceRole.MEMBER)

    # Persist once, after we have the answer.
    question_log = models.QuestionLog(
        incident_id=incident_id,
        user_id=user_id,
        question=question,
        ai_answer=answer,
        workspace_id=workspace_id,
    )
    db.add(question_log)
    db.commit()
    db.refresh(question_log)

    # Sizes and timings only: never the question, the evidence or the answer.
    ask_logger.info(
        "ask workspace=%s incident=%s chunks=%d patterns=%d prompt_chars=%d retrieval_ms=%.0f llm_ms=%.0f "
        "degraded=%s safety=%s withheld=%d",
        workspace_id, incident_id, len(citations), len(patterns), prompt_chars,
        (retrieved - began) * 1000, (generated - retrieved) * 1000, result.degraded, checked.status, len(withheld),
    )

    return {
        "incident_id": incident_id,
        "question_log_id": question_log.id,
        "question": question,
        "answer": answer,
        "safety": {
            "status": checked.status,
            "destructive_commands": checked.findings,
            "withheld_evidence": withheld,
        },
        "citations": citations,
        "grounded": grounded,
        "llm": {
            "provider": result.provider,
            "model": result.model,
            "degraded": result.degraded,
            "error": result.error,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
        },
        "retrieval": {
            "backend": "pgvector" if settings.use_pgvector else "python",
            "threshold": settings.SIMILARITY_THRESHOLD,
            "chunks_used": len(citations),
            "historical_log_patterns_used": len(patterns),
            "chunks_omitted": omitted_chunks,
            "prompt_chars": prompt_chars,
        },
        "historical_log_patterns": patterns,
        "investigation": found.summary(),
        "grounding": grounding_report,
        # Two different questions: is there documentation, and do the logs match the report?
        "evidence_status": {
            "runbooks": {"available": bool(citations), "excerpts_used": len(citations)},
            "logs": {"strength": found.strength, "records_used": len(patterns)},
        },
        "message": message,
    }


@app.post("/feedback", status_code=status.HTTP_201_CREATED)
def submit_answer_feedback(
    feedback_data: AnswerFeedbackSubmit,
    db: DbSessionDep,
    membership: MembershipDep,
):
    """
    Allows users to submit feedback on an AI-generated answer,
    linking it directly to a specific question log entry.
    """
    # 1. Retrieve the original question log entry
    require_role(membership, models.WorkspaceRole.MEMBER)
    question_log_entry = db.query(models.QuestionLog).filter(
        models.QuestionLog.id == feedback_data.question_log_id,
        models.QuestionLog.workspace_id == membership.workspace_id,
    ).first()

    if not question_log_entry:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Question log entry with ID {feedback_data.question_log_id} not found."
        )
    
    # 2. Create feedback record
    new_feedback = models.AnswerFeedback(
        incident_id=question_log_entry.incident_id, # Link to the incident from the log
        user_id=membership.user_id, # The user submitting feedback
        workspace_id=membership.workspace_id,
        question=question_log_entry.question, # The original question
        answer=question_log_entry.ai_answer, # The AI's full answer from the log
        is_helpful=feedback_data.is_helpful,
        feedback_text=feedback_data.feedback_text,
    )

    db.add(new_feedback)
    db.commit()
    db.refresh(new_feedback)

    return {
        "feedback_id": new_feedback.id,
        "question_log_id": question_log_entry.id,
        "message": "Feedback submitted successfully.",
        "is_helpful": new_feedback.is_helpful,
    }


# SECTION: Analytics
@app.get("/analytics/summary")
def analytics_summary(
    db: DbSessionDep,
    membership: MembershipDep,
):
    """
    Aggregate view of how the assistant is being used in the current workspace
    and whether it is helping.

    The feedback loop only has value if you can see it, so this surfaces the
    helpful/unhelpful split alongside volume.
    """
    workspace_id = membership.workspace_id

    def count_documents(doc_type: str) -> int:
        return (
            db.query(func.count(models.Document.id))
            .filter(models.Document.workspace_id == workspace_id, models.Document.type == doc_type)
            .scalar()
            or 0
        )

    total_questions = (
        db.query(func.count(models.QuestionLog.id))
        .filter(models.QuestionLog.workspace_id == workspace_id)
        .scalar()
        or 0
    )
    feedback = db.query(func.count(models.AnswerFeedback.id)).filter(
        models.AnswerFeedback.workspace_id == workspace_id
    )
    total_feedback = feedback.scalar() or 0
    helpful = feedback.filter(models.AnswerFeedback.is_helpful.is_(True)).scalar() or 0

    total_chunks = (
        db.query(func.count(models.DocumentChunk.id))
        .join(
            models.Document,
            (models.Document.id == models.DocumentChunk.document_id)
            & (models.Document.workspace_id == models.DocumentChunk.workspace_id),
        )
        .filter(models.DocumentChunk.workspace_id == workspace_id, models.Document.workspace_id == workspace_id)
        .scalar()
        or 0
    )
    total_log_entries = (
        db.query(func.count(models.LogEntry.id))
        .join(models.Document, models.Document.id == models.LogEntry.document_id)
        .filter(models.LogEntry.workspace_id == workspace_id, models.Document.workspace_id == workspace_id)
        .scalar()
        or 0
    )

    recent = (
        db.query(models.QuestionLog)
        .filter(models.QuestionLog.workspace_id == workspace_id)
        .order_by(models.QuestionLog.answered_at.desc())
        .limit(10)
        .all()
    )

    return {
        "total_questions": total_questions,
        "total_feedback": total_feedback,
        "helpful_count": helpful,
        "unhelpful_count": total_feedback - helpful,
        "helpful_rate": round(helpful / total_feedback, 3) if total_feedback else None,
        "documents": {
            "runbooks": count_documents(models.DocumentType.RUNBOOK),
            "logs": count_documents(models.DocumentType.LOG),
        },
        "total_chunks": total_chunks,
        "total_log_entries": total_log_entries,
        "recent_questions": [
            {
                "id": q.id,
                "incident_id": q.incident_id,
                "question": q.question,
                "answered_at": q.answered_at.isoformat() if q.answered_at else None,
            }
            for q in recent
        ],
    }


# SECTION: Front end
# Mounted last so it does not shadow the API routes above. html=True makes
# StaticFiles serve index.html at "/".
_STATIC_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "frontend",
    "dist",
)
if os.path.isdir(_STATIC_DIR):
    app.mount("/", StaticFiles(directory=_STATIC_DIR, html=True), name="static")