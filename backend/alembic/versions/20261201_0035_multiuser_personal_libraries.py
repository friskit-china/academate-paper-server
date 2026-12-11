"""Isolate multi-user default libraries per user and add per-user paper preferences."""

from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa

from alembic import op

revision = "20261201_0035"
down_revision = "20261201_0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_paper_preferences",
        sa.Column(
            "workspace_id",
            sa.String(36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "paper_id",
            sa.String(36),
            sa.ForeignKey("papers.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("reading_status", sa.String(16), nullable=False, server_default="UNREAD"),
        sa.Column("is_favorite", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_read_block_id",
            sa.String(36),
            sa.ForeignKey("content_blocks.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("last_read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_user_paper_preferences_user_workspace",
        "user_paper_preferences",
        ["workspace_id", "user_id", "is_favorite", "pinned_at"],
    )

    connection = op.get_bind()
    installation = connection.execute(
        sa.text(
            "SELECT installation_mode, owner_user_id FROM installation_state "
            "WHERE singleton_key = 'installation'"
        )
    ).first()
    if installation is None or installation[0] != "MULTI_USER":
        return

    owner_user_id = installation[1]
    connection.execute(
        sa.text(
            "INSERT OR IGNORE INTO user_paper_preferences ("
            "  workspace_id, user_id, paper_id, reading_status, is_favorite, "
            "  pinned_at, last_read_block_id, last_read_at, created_at, updated_at"
            ") "
            "SELECT li.workspace_id, wm.user_id, li.paper_id, li.reading_status, "
            "  li.is_favorite, li.pinned_at, li.last_read_block_id, li.last_read_at, "
            "  li.created_at, li.created_at "
            "FROM library_items li "
            "JOIN workspace_memberships wm "
            "  ON wm.workspace_id = li.workspace_id AND wm.role = 'OWNER'"
        )
    )

    members = connection.execute(
        sa.text(
            "SELECT wm.workspace_id, wm.user_id, w.name "
            "FROM workspace_memberships wm "
            "JOIN workspaces w ON w.id = wm.workspace_id "
            "WHERE wm.role != 'OWNER'"
        )
    ).all()
    for workspace_id, user_id, workspace_name in members:
        default_library_id = connection.execute(
            sa.text(
                "SELECT id FROM libraries WHERE workspace_id = :workspace_id AND key = 'default'"
            ),
            {"workspace_id": workspace_id},
        ).scalar()
        if default_library_id is not None:
            connection.execute(
                sa.text(
                    "DELETE FROM library_grants "
                    "WHERE library_id = :library_id AND user_id = :user_id "
                    "AND grant_source IN ("
                    "  'INVITATION_DEFAULT', 'ADMIN_USER_CREATE', 'WORKSPACE_BOOTSTRAP'"
                    ")"
                ),
                {"library_id": default_library_id, "user_id": user_id},
            )
        personal_key = f"personal:{user_id}"
        personal_library_id = connection.execute(
            sa.text(
                "SELECT id FROM libraries WHERE workspace_id = :workspace_id AND key = :key"
            ),
            {"workspace_id": workspace_id, "key": personal_key},
        ).scalar()
        if personal_library_id is None:
            personal_library_id = str(
                uuid5(
                    NAMESPACE_URL,
                    f"academatepaper:personal-library:{workspace_id}:{user_id}",
                )
            )
            connection.execute(
                sa.text(
                    "INSERT INTO libraries "
                    "(id, workspace_id, owner_user_id, key, name, revision, "
                    "created_at, updated_at) "
                    "VALUES ("
                    "  :id, :workspace_id, :owner_user_id, :key, :name, 1, "
                    "  CURRENT_TIMESTAMP, CURRENT_TIMESTAMP"
                    ")"
                ),
                {
                    "id": personal_library_id,
                    "workspace_id": workspace_id,
                    "owner_user_id": user_id,
                    "key": personal_key,
                    "name": workspace_name,
                },
            )
            connection.execute(
                sa.text(
                    "INSERT OR IGNORE INTO library_grants "
                    "(library_id, user_id, grant_source, granted_by_user_id, "
                    " can_read, can_import, can_manage, can_remove, created_at, updated_at) "
                    "VALUES ("
                    "  :library_id, :user_id, 'PERSONAL_MIGRATION', :granted_by, "
                    "  1, 1, 1, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP"
                    ")"
                ),
                {
                    "library_id": personal_library_id,
                    "user_id": user_id,
                    "granted_by": owner_user_id,
                },
            )


def downgrade() -> None:
    raise RuntimeError("Restore a complete snapshot; destructive downgrade is disabled.")
