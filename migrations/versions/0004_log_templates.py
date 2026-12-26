"""Log message templates and correlation identifiers.

Adds two nullable columns to log_entries and an index for each:

    template_hash   "v<version>:<16 hex>" of the entry's message template
                    (clustering.py); entries with the same value form a cluster
    correlation_id  "<kind>:<value>" of the strongest trace, correlation or
                    request identifier in the entry (clustering.py)

Existing rows are not changed: both columns stay NULL until
scripts/backfill_log_templates.py is run on purpose. Until then the application
treats those rows as "not analysed" and still searches them (docs/investigation.md).

Both columns are added with plain ALTER TABLE statements, never a batch rebuild,
because rebuilding log_entries on SQLite would silently drop the workspace
triggers created by 0003.

Downgrade drops the two indexes and columns; nothing else is touched.

Revision ID: 0004_log_templates
Revises: 0003_log_ingestion
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_log_templates"
down_revision = "0003_log_ingestion"
branch_labels = None
depends_on = None

# The template index also holds the columns the evidence scan aggregates, so the
# scan reads the index alone. Measured on 100,000 entries: about 700 ms with a
# (workspace_id, template_hash) index, about 250 ms with this one
# (docs/investigation.md). It serves lookups by template as well.
INDEXES = {
    "ix_log_entries_workspace_template": ["workspace_id", "template_hash", "level", "timestamp", "id"],
    "ix_log_entries_workspace_correlation": ["workspace_id", "correlation_id"],
}


def upgrade() -> None:
    op.add_column("log_entries", sa.Column("template_hash", sa.String(24), nullable=True))
    op.add_column("log_entries", sa.Column("correlation_id", sa.String(140), nullable=True))
    for name, columns in INDEXES.items():
        op.create_index(name, "log_entries", columns)


def downgrade() -> None:
    for name in INDEXES:
        op.drop_index(name, table_name="log_entries")
    op.drop_column("log_entries", "correlation_id")
    op.drop_column("log_entries", "template_hash")
