"""Encrypted invitation tokens for administrator re-copy while active."""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0034"
down_revision = "20261111_0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspace_invitation_secrets",
        sa.Column(
            "invitation_id",
            sa.String(36),
            sa.ForeignKey("workspace_invitations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("encryption_algorithm", sa.String(64), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    raise RuntimeError("Restore a complete snapshot; destructive downgrade is disabled.")
