"""Add durable worker_task_executions table for per-worker task metrics and history."""

import sqlalchemy as sa

from alembic import op

revision = "20261202_0036"
down_revision = "20261201_0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "worker_task_executions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(36),
            sa.ForeignKey("processing_tasks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("worker_id", sa.String(128), nullable=False),
        sa.Column(
            "paper_id",
            sa.String(36),
            sa.ForeignKey("papers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("workspace_id", sa.String(36), nullable=True),
        sa.Column("task_type", sa.String(64), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("lease_generation", sa.BigInteger(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False, server_default="RUNNING"),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "task_id",
            "lease_generation",
            name="uq_worker_task_executions_task_lease",
        ),
    )
    op.create_index(
        "ix_worker_task_executions_worker_started",
        "worker_task_executions",
        ["worker_id", "started_at"],
    )
    op.create_index(
        "ix_worker_task_executions_worker_status",
        "worker_task_executions",
        ["worker_id", "status"],
    )
    op.create_index(
        "ix_worker_task_executions_started",
        "worker_task_executions",
        ["started_at"],
    )


def downgrade() -> None:
    raise RuntimeError("Restore a complete snapshot; destructive downgrade is disabled.")
