"""add thinking_effort column to user_llm_credentials

Revision ID: 20261203_0038
Revises: 20261203_0037
Create Date: 2026-12-03 11:25:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261203_0038"
down_revision = "20261203_0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_columns = {col["name"] for col in inspector.get_columns("user_llm_credentials")}
    if "thinking_effort" not in existing_columns:
        op.add_column(
            "user_llm_credentials",
            sa.Column("thinking_effort", sa.String(length=64), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_columns = {col["name"] for col in inspector.get_columns("user_llm_credentials")}
    if "thinking_effort" in existing_columns:
        with op.batch_alter_table("user_llm_credentials") as batch_op:
            batch_op.drop_column("thinking_effort")
