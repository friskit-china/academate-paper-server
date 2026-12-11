"""scope paper_maps per user within workspace

Revision ID: 20261203_0040
Revises: 20261203_0039
Create Date: 2026-12-03 14:00:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261203_0040"
down_revision = "20261203_0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("paper_maps")}
    if "ix_paper_maps_workspace_current" in existing_indexes:
        op.drop_index("ix_paper_maps_workspace_current", table_name="paper_maps")

    existing_uniques = {uc["name"] for uc in inspector.get_unique_constraints("paper_maps")}
    with op.batch_alter_table("paper_maps") as batch_op:
        if "uq_paper_maps_workspace_paper_generation" in existing_uniques:
            batch_op.drop_constraint(
                "uq_paper_maps_workspace_paper_generation",
                type_="unique",
            )
        if "uq_paper_maps_workspace_user_paper_generation" not in existing_uniques:
            batch_op.create_unique_constraint(
                "uq_paper_maps_workspace_user_paper_generation",
                ["workspace_id", "requested_by_user_id", "paper_id", "generation"],
            )

    post_indexes = {idx["name"] for idx in sa.inspect(bind).get_indexes("paper_maps")}
    if "ix_paper_maps_user_current" not in post_indexes:
        op.create_index(
            "ix_paper_maps_user_current",
            "paper_maps",
            [
                "workspace_id",
                "requested_by_user_id",
                "paper_id",
                "generation",
                "status",
            ],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("paper_maps")}
    if "ix_paper_maps_user_current" in existing_indexes:
        op.drop_index("ix_paper_maps_user_current", table_name="paper_maps")

    existing_uniques = {uc["name"] for uc in inspector.get_unique_constraints("paper_maps")}
    with op.batch_alter_table("paper_maps") as batch_op:
        if "uq_paper_maps_workspace_user_paper_generation" in existing_uniques:
            batch_op.drop_constraint(
                "uq_paper_maps_workspace_user_paper_generation",
                type_="unique",
            )
        if "uq_paper_maps_workspace_paper_generation" not in existing_uniques:
            batch_op.create_unique_constraint(
                "uq_paper_maps_workspace_paper_generation",
                ["workspace_id", "paper_id", "generation"],
            )

    post_indexes = {idx["name"] for idx in sa.inspect(bind).get_indexes("paper_maps")}
    if "ix_paper_maps_workspace_current" not in post_indexes:
        op.create_index(
            "ix_paper_maps_workspace_current",
            "paper_maps",
            ["workspace_id", "paper_id", "generation", "status"],
        )
