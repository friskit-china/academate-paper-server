"""Add display_name and api_format to user_llm_credentials for multi-provider support."""

import sqlalchemy as sa

from alembic import op

revision = "20261203_0037"
down_revision = "20261202_0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "user_llm_credentials",
        sa.Column("display_name", sa.String(120), nullable=True),
    )
    op.add_column(
        "user_llm_credentials",
        sa.Column(
            "api_format",
            sa.String(32),
            nullable=False,
            server_default="openai_compatible",
        ),
    )


def downgrade() -> None:
    raise RuntimeError("Restore a complete snapshot; destructive downgrade is disabled.")
