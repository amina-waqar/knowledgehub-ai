"""Log ingestion: file metadata, duplicate protection, and richer log entries.

Log entries and runbook chunks get their own workspace_id, copied from their
document, and the database keeps the two consistent. A document that still has
either cannot be deleted or renumbered, so another workspace's document can
never end up with them. Existing severity levels are normalised;
the value as originally stored is kept in original_level so downgrade can put
it back. Messages and raw lines are not changed.

Downgrade loses data. It drops original_filename, content_sha256, size_bytes,
ingest_stats, line_number, service, attributes, parse_status and
original_level. Legacy levels are restored exactly; entries stored after the
upgrade keep their normalised level and lose the spelling they arrived with.
Upgrading again then marks every entry 'legacy'.

SQLite does not roll this migration back reliably if it fails part-way. Back
up the database first; see docs/sqlite-migrations.md.

Revision ID: 0003_log_ingestion
Revises: 0002_workspaces
Create Date: 2026-12-13
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_log_ingestion"
down_revision = "0002_workspaces"
branch_labels = None
depends_on = None

# A frozen copy of the mapping in log_parsing.py, so later changes to the
# parser never change what this migration does.
LEVEL_WORDS = {
    **dict.fromkeys(["trace", "debug", "dbg", "fine", "finer", "finest", "verbose"], "DEBUG"),
    **dict.fromkeys(["info", "information", "informational", "notice"], "INFO"),
    **dict.fromkeys(["warn", "warning"], "WARN"),
    **dict.fromkeys(["error", "err", "severe"], "ERROR"),
    **dict.fromkeys(["fatal", "critical", "crit", "alert", "emerg", "emergency", "panic"], "FATAL"),
}

# SQLite does not enforce foreign keys unless every connection turns them on,
# so these triggers enforce the child table foreign keys there. Postgres enforces
# the constraints itself. This copy is deliberately not shared with models.py,
# so later application changes cannot alter what this migration does.
SQLITE_TRIGGERS = {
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

NEW_INDEXES = {
    "ix_log_entries_workspace_timestamp": ["workspace_id", "timestamp"],
    "ix_log_entries_workspace_level": ["workspace_id", "level"],
    "ix_log_entries_workspace_service": ["workspace_id", "service"],
    "ix_log_entries_document_line": ["document_id", "line_number"],
}


def legacy_level(value: str) -> str:
    token = value.strip().strip("[]():").strip().lower()
    return LEVEL_WORDS.get(token, "UNKNOWN")


def upgrade() -> None:
    bind = op.get_bind()

    # Checked before any schema change: an entry whose document is gone has no
    # workspace to inherit and could never satisfy the new constraint.
    for table, label in (("log_entries", "log entries"), ("document_chunks", "runbook chunks")):
        orphaned = bind.execute(sa.text(
            f"SELECT count(*) FROM {table} "
            f"WHERE NOT EXISTS (SELECT 1 FROM documents WHERE documents.id = {table}.document_id)"
        )).scalar_one()
        if orphaned:
            raise RuntimeError(
                f"{orphaned} {label} point at documents that no longer exist. "
                "Nothing was changed. Review or remove them, then run the migration again."
            )

    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("original_filename", sa.String(), nullable=True))
        batch.add_column(sa.Column("content_sha256", sa.String(64), nullable=True))
        batch.add_column(sa.Column("size_bytes", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("ingest_stats", sa.JSON(), nullable=True))
        batch.alter_column("file_path", existing_type=sa.String(), nullable=True)
        batch.create_unique_constraint("uq_documents_workspace_sha256", ["workspace_id", "content_sha256"])
        batch.create_unique_constraint("uq_documents_id_workspace", ["id", "workspace_id"])

    with op.batch_alter_table("log_entries") as batch:
        batch.add_column(sa.Column("workspace_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("line_number", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("service", sa.String(), nullable=True))
        batch.add_column(sa.Column("original_level", sa.String(), nullable=True))
        batch.add_column(sa.Column("attributes", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("parse_status", sa.String(), nullable=True))

    with op.batch_alter_table("document_chunks") as batch:
        batch.add_column(sa.Column("workspace_id", sa.Integer(), nullable=True))

    backfill(bind)

    with op.batch_alter_table("document_chunks") as batch:
        batch.alter_column("workspace_id", existing_type=sa.Integer(), nullable=False)
        batch.create_foreign_key(
            "fk_document_chunks_document_workspace",
            "documents",
            ["document_id", "workspace_id"],
            ["id", "workspace_id"],
        )
        batch.create_index("ix_document_chunks_workspace_id", ["workspace_id"])

    with op.batch_alter_table("log_entries") as batch:
        batch.alter_column("workspace_id", existing_type=sa.Integer(), nullable=False)
        batch.alter_column("level", existing_type=sa.String(), nullable=False, server_default="UNKNOWN")
        batch.alter_column("parse_status", existing_type=sa.String(), nullable=False, server_default="parsed")
        batch.create_foreign_key(
            "fk_log_entries_document_workspace",
            "documents",
            ["document_id", "workspace_id"],
            ["id", "workspace_id"],
        )
        batch.drop_index("ix_log_entries_level")
        for name, columns in NEW_INDEXES.items():
            batch.create_index(name, columns)

    # Created last: a batch rebuild of either table would silently drop them.
    if bind.dialect.name == "sqlite":
        for statement in SQLITE_TRIGGERS.values():
            op.execute(statement)


def backfill(bind) -> None:
    bind.execute(sa.text(
        "UPDATE log_entries SET workspace_id = "
        "(SELECT documents.workspace_id FROM documents WHERE documents.id = log_entries.document_id)"
    ))

    bind.execute(sa.text(
        "UPDATE document_chunks SET workspace_id = "
        "(SELECT documents.workspace_id FROM documents WHERE documents.id = document_chunks.document_id)"
    ))

    # 'legacy' marks rows stored before this ingestion pipeline existed: they
    # were not parsed or redacted by it, and downgrade restores their level.
    bind.execute(sa.text("UPDATE log_entries SET original_level = level, parse_status = 'legacy'"))

    changes = {}
    for value in bind.execute(sa.text("SELECT DISTINCT level FROM log_entries WHERE level IS NOT NULL")).scalars().all():
        normalised = legacy_level(value)
        if normalised != value:
            changes[value] = normalised
    if changes:
        bind.execute(
            sa.text("UPDATE log_entries SET level = :new WHERE level = :old"),
            [{"old": old, "new": new} for old, new in changes.items()],
        )
    missing = bind.execute(sa.text("UPDATE log_entries SET level = 'UNKNOWN' WHERE level IS NULL")).rowcount

    print(f"[migrate] Normalised {len(changes)} distinct level spelling(s); {missing} entries had no level.")


def downgrade() -> None:
    bind = op.get_bind()

    without_file = bind.execute(sa.text("SELECT count(*) FROM documents WHERE file_path IS NULL")).scalar_one()
    if without_file:
        raise RuntimeError(
            f"{without_file} documents have no stored file, which the previous schema requires. "
            "Nothing was changed. Downgrading would mean inventing file paths, so it is refused."
        )

    if bind.dialect.name == "sqlite":
        for name in SQLITE_TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name}")

    with op.batch_alter_table("document_chunks") as batch:
        batch.drop_index("ix_document_chunks_workspace_id")
        batch.drop_constraint("fk_document_chunks_document_workspace", type_="foreignkey")
        batch.drop_column("workspace_id")

    with op.batch_alter_table("log_entries") as batch:
        for name in NEW_INDEXES:
            batch.drop_index(name)
        batch.create_index("ix_log_entries_level", ["level"])
        batch.drop_constraint("fk_log_entries_document_workspace", type_="foreignkey")
        batch.alter_column("level", existing_type=sa.String(), nullable=True, server_default=None)

    # A plain assignment, so a level that was NULL goes back to NULL.
    bind.execute(sa.text("UPDATE log_entries SET level = original_level WHERE parse_status = 'legacy'"))

    with op.batch_alter_table("log_entries") as batch:
        for column in ("parse_status", "attributes", "original_level", "service", "line_number", "workspace_id"):
            batch.drop_column(column)

    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint("uq_documents_id_workspace", type_="unique")
        batch.drop_constraint("uq_documents_workspace_sha256", type_="unique")
        batch.alter_column("file_path", existing_type=sa.String(), nullable=False)
        for column in ("ingest_stats", "size_bytes", "content_sha256", "original_filename"):
            batch.drop_column(column)
