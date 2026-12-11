"""add is_shared column to user_llm_credentials

Revision ID: 20261203_0039
Revises: 20261203_0038
Create Date: 2026-12-03 12:52:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261203_0039"
down_revision = "20261203_0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_columns = {col["name"] for col in inspector.get_columns("user_llm_credentials")}
    if "is_shared" not in existing_columns:
        op.add_column(
            "user_llm_credentials",
            sa.Column("is_shared", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("user_llm_credentials")}
    if "ix_user_llm_credentials_shared" not in existing_indexes:
        op.create_index(
            "ix_user_llm_credentials_shared",
            "user_llm_credentials",
            ["is_shared"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("user_llm_credentials")}
    if "ix_user_llm_credentials_shared" in existing_indexes:
        op.drop_index("ix_user_llm_credentials_shared", table_name="user_llm_credentials")
    existing_columns = {col["name"] for col in inspector.get_columns("user_llm_credentials")}
    if "is_shared" in existing_columns:
        with op.batch_alter_table("user_llm_credentials") as batch_op:
            batch_op.drop_column("is_shared")
