# models.py
from sqlalchemy import (
    DDL, JSON, Boolean, Column, DateTime, Float, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text,
    UniqueConstraint, event,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from config import settings
from database import Base

from pgvector.sqlalchemy import Vector

# Uses pgvector with Postgres and text storage with SQLite.
if settings.use_pgvector:
    EmbeddingType = Vector(settings.EMBEDDING_DIM)
else:
    EmbeddingType = Text


# Model table
class User(Base):
    """
    Represents a user of LogLens AI.

    Note: Add authentication later
    Note to self:
    - username and email must be unique.
    - is_admin tells us who can upload logs/docs.
    """

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True, nullable=False)
    email = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    is_admin = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    #One user can upload many documents and potentially create many incidents
    documents = relationship("Document", back_populates="uploader", cascade="all, delete-orphan")
    incidents = relationship("Incident", back_populates="creator", cascade="all, delete-orphan")
    memberships = relationship("WorkspaceMember", back_populates="user", cascade="all, delete-orphan")


class Invitation(Base):
    """
    A single-use, expiring invitation to create an account. Only the SHA-256 of
    the code is stored. Redemption happens in the same transaction as the account
    (main.signup), so a failed signup leaves the invitation usable.
    """

    __tablename__ = "invitations"

    id = Column(Integer, primary_key=True)
    code_hash = Column(String(64), unique=True, nullable=False)
    note = Column(String(200), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    redeemed_at = Column(DateTime(timezone=True), nullable=True)
    redeemed_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)


class WorkspaceRole:
    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"
    VIEWER = "viewer"


class Workspace(Base):
    """
    A workspace owns incidents, documents and everything derived from them.
    Users only see data in workspaces they are members of.
    """

    __tablename__ = "workspaces"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    members = relationship("WorkspaceMember", back_populates="workspace", cascade="all, delete-orphan")


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"

    id = Column(Integer, primary_key=True, index=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    role = Column(String, nullable=False, default=WorkspaceRole.MEMBER)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    workspace = relationship("Workspace", back_populates="members")
    user = relationship("User", back_populates="memberships")

    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_member"),
    )


# Document model (for logs and docs)
class DocumentType:
    LOG = "log"
    RUNBOOK = "runbook"
    OTHER = "other"


class Document(Base):
    """
    Represents an uploaded file.

    type:
      - 'log' for log files (like: app.log)
      - 'runbook' for engineering documentation
      - 'other' for anything else

    status:
      - 'pending' -> uploaded but not yet processed
      - 'processing' -> being parsed/chunked
      - 'processed' ->successfully parsed
      - 'failed' -> processing failed
    """

    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True, nullable=False)
    # None for log files, which are parsed and not kept.
    file_path = Column(String, nullable=True)

    type = Column(String, default=DocumentType.OTHER, index=True, nullable=False)
    status = Column(String, default="pending", nullable=False)

    uploader_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    uploaded_at = Column(DateTime(timezone=True), server_default=func.now())
    workspace_id = Column(Integer, ForeignKey("workspaces.id"), nullable=False, index=True)

    original_filename = Column(String, nullable=True)
    # Hash of the uploaded bytes. None for documents stored before hashing existed.
    content_sha256 = Column(String(64), nullable=True)
    size_bytes = Column(Integer, nullable=True)
    ingest_stats = Column(JSON(none_as_null=True), nullable=True)

    # Relationships
    uploader = relationship("User", back_populates="documents")
    chunks = relationship(
        "DocumentChunk",
        back_populates="document",
        cascade="all, delete-orphan",
        primaryjoin="and_(Document.id == DocumentChunk.document_id, Document.workspace_id == DocumentChunk.workspace_id)",
    )
    log_entries = relationship(
        "LogEntry",
        back_populates="document",
        cascade="all, delete-orphan",
        primaryjoin="and_(Document.id == LogEntry.document_id, Document.workspace_id == LogEntry.workspace_id)",
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "content_sha256", name="uq_documents_workspace_sha256"),
        # Target of the log entries' composite foreign key.
        UniqueConstraint("id", "workspace_id", name="uq_documents_id_workspace"),
    )


#DocumentChunk model (for runbooks/docs text)
class DocumentChunk(Base):
    """
    Represents a chunk (section/paragraph) of a document.

    Used for:
      - runbooks/docs (RAG)
      - later higher level log chunks 
    """

    __tablename__ = "document_chunks"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, ForeignKey("documents.id"), nullable=False)
    # Always the document's workspace; the database rejects anything else.
    workspace_id = Column(Integer, nullable=False)
    chunk_text = Column(Text, nullable=False)
    chunk_order = Column(Integer, nullable=False)

    # Vector column on Postgres, JSON string on SQLite. See EmbeddingType above.
    embedding = Column(EmbeddingType, nullable=True)

    # Which embedding model produced this vector. Lets you detect stale
    # embeddings after a model change instead of silently comparing vectors
    # from two different models, which produces garbage similarity scores.
    embedding_model = Column(String, nullable=True)

    document = relationship(
        "Document",
        back_populates="chunks",
        primaryjoin="and_(Document.id == DocumentChunk.document_id, Document.workspace_id == DocumentChunk.workspace_id)",
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            name="fk_document_chunks_document_workspace",
        ),
        Index("idx_chunk_document_order", "document_id", "chunk_order"),
        Index("ix_document_chunks_workspace_id", "workspace_id"),
    )


# Incident table
class IncidentStatus:
    OPEN = "open"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    CLOSED = "closed"


class Incident(Base):
    """
    Represents an incident (an outage or major issue).

    The core unit that can check:
      - when did it start/end?
      - what was impacted?
      - what was the root cause?
    """

    __tablename__ = "incidents"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)

    status = Column(String, default=IncidentStatus.OPEN, nullable=False)
    severity = Column(String, nullable=True)  # ex: "SEV-1", "SEV-2"

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    started_at = Column(DateTime(timezone=True), nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    creator_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id"), nullable=False, index=True)

    # Relationships
    #one user can have many incidents
    creator = relationship("User", back_populates="incidents")
    #one incident can have many LogEntry records associated with it
    log_entries = relationship("LogEntry", back_populates="incident")


# SECTION: LogEntry model
class LogEntry(Base):
    """
    Represents a single parsed line (or event) from a log file.

    Storing:
      - which document (log file) it came from
      - optional incident link
      - timestamp, level, message, and any extra parsed data
    """

    __tablename__ = "log_entries"

    id = Column(Integer, primary_key=True, index=True)

    document_id = Column(Integer, ForeignKey("documents.id"), nullable=False)
    # Always the document's workspace; the database rejects anything else.
    workspace_id = Column(Integer, nullable=False)
    incident_id = Column(Integer, ForeignKey("incidents.id"), nullable=True)
    line_number = Column(Integer, nullable=True)

    # Basic structured fields
    timestamp = Column(DateTime(timezone=True), nullable=True)
    level = Column(String, nullable=False, server_default="UNKNOWN")  # DEBUG, INFO, WARN, ERROR, FATAL, UNKNOWN
    original_level = Column(String, nullable=True)
    service = Column(String, nullable=True)
    message = Column(Text, nullable=False)

    # Raw line as it appears in the log (for reference)
    raw = Column(Text, nullable=True)
    attributes = Column(JSON(none_as_null=True), nullable=True)
    # parsed, unparsed, continuation_overflow, oversized_line, or legacy for rows
    # stored before Stage 3
    parse_status = Column(String, nullable=False, server_default="parsed")

    # "v<version>:<16 hex>" of the message template, and "<kind>:<value>" of the
    # strongest correlation identifier (clustering.py). NULL for rows stored
    # before migration 0004 until scripts/backfill_log_templates.py is run.
    template_hash = Column(String(24), nullable=True)
    correlation_id = Column(String(140), nullable=True)

    #Optional numeric fields for later analysis like response time
    numeric_value = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    document = relationship(
        "Document",
        back_populates="log_entries",
        primaryjoin="and_(Document.id == LogEntry.document_id, Document.workspace_id == LogEntry.workspace_id)",
    )
    incident = relationship("Incident", back_populates="log_entries")

    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            name="fk_log_entries_document_workspace",
        ),
        Index("ix_log_entries_workspace_timestamp", "workspace_id", "timestamp"),
        Index("ix_log_entries_workspace_level", "workspace_id", "level"),
        Index("ix_log_entries_workspace_service", "workspace_id", "service"),
        Index("ix_log_entries_document_line", "document_id", "line_number"),
        Index("ix_log_entries_workspace_template", "workspace_id", "template_hash", "level", "timestamp", "id"),
        Index("ix_log_entries_workspace_correlation", "workspace_id", "correlation_id"),
    )


# Same triggers as migration 0003, so databases built with create_all (tests)
# enforce the same rules as migrated ones. SQLite only: Postgres enforces them
# through the foreign keys. The app refuses to start if any are missing.
WORKSPACE_SQLITE_TRIGGERS = {
    "trg_log_entries_workspace_insert": """
    CREATE TRIGGER trg_log_entries_workspace_insert
    BEFORE INSERT ON log_entries
    WHEN NOT EXISTS (
        SELECT 1 FROM documents WHERE id = NEW.document_id AND workspace_id = NEW.workspace_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'log entry workspace must match its document');
    END
    """,
    "trg_log_entries_workspace_update": """
    CREATE TRIGGER trg_log_entries_workspace_update
    BEFORE UPDATE OF document_id, workspace_id ON log_entries
    WHEN NOT EXISTS (
        SELECT 1 FROM documents WHERE id = NEW.document_id AND workspace_id = NEW.workspace_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'log entry workspace must match its document');
    END
    """,
    "trg_document_chunks_workspace_insert": """
    CREATE TRIGGER trg_document_chunks_workspace_insert
    BEFORE INSERT ON document_chunks
    WHEN NOT EXISTS (
        SELECT 1 FROM documents WHERE id = NEW.document_id AND workspace_id = NEW.workspace_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'chunk workspace must match its document');
    END
    """,
    "trg_document_chunks_workspace_update": """
    CREATE TRIGGER trg_document_chunks_workspace_update
    BEFORE UPDATE OF document_id, workspace_id ON document_chunks
    WHEN NOT EXISTS (
        SELECT 1 FROM documents WHERE id = NEW.document_id AND workspace_id = NEW.workspace_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'chunk workspace must match its document');
    END
    """,
    "trg_documents_workspace_update": """
    CREATE TRIGGER trg_documents_workspace_update
    BEFORE UPDATE OF workspace_id ON documents
    WHEN NEW.workspace_id IS NOT OLD.workspace_id
        AND (EXISTS (SELECT 1 FROM log_entries WHERE document_id = OLD.id)
            OR EXISTS (SELECT 1 FROM document_chunks WHERE document_id = OLD.id))
    BEGIN
        SELECT RAISE(ABORT, 'a document with log entries or chunks cannot change workspace');
    END
    """,
    "trg_documents_delete_with_children": """
    CREATE TRIGGER trg_documents_delete_with_children
    BEFORE DELETE ON documents
    WHEN EXISTS (SELECT 1 FROM log_entries WHERE document_id = OLD.id)
        OR EXISTS (SELECT 1 FROM document_chunks WHERE document_id = OLD.id)
    BEGIN
        SELECT RAISE(ABORT, 'a document with log entries or chunks cannot be deleted');
    END
    """,
    "trg_documents_id_update": """
    CREATE TRIGGER trg_documents_id_update
    BEFORE UPDATE ON documents
    WHEN NEW.id IS NOT OLD.id
        AND (EXISTS (SELECT 1 FROM log_entries WHERE document_id IN (OLD.id, NEW.id))
            OR EXISTS (SELECT 1 FROM document_chunks WHERE document_id IN (OLD.id, NEW.id)))
    BEGIN
        SELECT RAISE(ABORT, 'a document with log entries or chunks cannot change id');
    END
    """,
    "trg_documents_id_reuse": """
    CREATE TRIGGER trg_documents_id_reuse
    AFTER INSERT ON documents
    WHEN EXISTS (SELECT 1 FROM log_entries WHERE document_id = NEW.id)
        OR EXISTS (SELECT 1 FROM document_chunks WHERE document_id = NEW.id)
    BEGIN
        SELECT RAISE(ABORT, 'a new document cannot adopt existing log entries or chunks');
    END
    """,
}
for _name, _statement in WORKSPACE_SQLITE_TRIGGERS.items():
    _table = DocumentChunk.__table__ if _name.startswith("trg_document_chunks") else LogEntry.__table__
    event.listen(_table, "after_create", DDL(_statement).execute_if(dialect="sqlite"))


# SECTION: Feedback Model
class AnswerFeedback(Base):
    """
    Stores user feedback on AI-generated answers.
    """
    __tablename__ = "answer_feedback"

    id = Column(Integer, primary_key=True, index=True)
    incident_id = Column(Integer, ForeignKey("incidents.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True) # User who gave feedback
    question = Column(Text, nullable=False) # The question that was asked
    answer = Column(Text, nullable=False) # The AI's answer
    is_helpful = Column(Boolean, nullable=False) # True for thumbs up, False for thumbs down
    feedback_text = Column(Text, nullable=True) # Optional text comment
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    workspace_id = Column(Integer, ForeignKey("workspaces.id"), nullable=False, index=True)

    # Relationships
    incident = relationship("Incident") # Simplified relationship, no back_populates needed for simple feedback
    user = relationship("User") # Simplified relationship


# SECTION: Analytics Model for Questions
class QuestionLog(Base):
    """
    Stores questions and AI responses for analytics and feedback.
    """
    __tablename__ = "question_logs"

    id = Column(Integer, primary_key=True, index=True)
    incident_id = Column(Integer, ForeignKey("incidents.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    question = Column(Text, nullable=False)
    ai_answer = Column(Text, nullable=True)
    answered_at = Column(DateTime(timezone=True), server_default=func.now())
    workspace_id = Column(Integer, ForeignKey("workspaces.id"), nullable=False, index=True)

    incident = relationship("Incident")
    user = relationship("User")