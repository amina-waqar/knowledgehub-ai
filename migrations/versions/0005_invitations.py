"""Invitations for invitation-only registration.

Adds one table. Nothing existing is changed or read: users, workspaces and every
other table are untouched, so existing accounts keep working.

    invitations.code_hash   SHA-256 of the invitation code (the code itself is
                            never stored; it is 256 bits of randomness, so an
                            unsalted hash cannot be searched)
    expires_at              codes stop working after this moment
    redeemed_at/_by         set, atomically with the account's creation, on use
    revoked_at              set by an administrator; a revoked code never works

Downgrade drops the table (invitation records only).

Revision ID: 0005_invitations
Revises: 0004_log_templates
Create Date: 2026-12-26
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_invitations"
down_revision = "0004_log_templates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "invitations",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("note", sa.String(200), nullable=True),
        sa.Column("created_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("redeemed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("redeemed_by", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("invitations")
