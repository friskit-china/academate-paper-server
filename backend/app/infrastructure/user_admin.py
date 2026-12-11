from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.application.user_admin import (
    InstallationOwnerMutationError,
    ManagedUser,
    ManagedUserConflictError,
    ManagedUserNotFoundError,
    ManagedUserProvisioning,
    UserAdministrationDeniedError,
    UserAdministrationModeError,
    UserAdministrationRepository,
    UserAdministrationStateError,
)
from app.domain.auth import Permission, RequestPrincipal
from app.infrastructure.db.audit_models import AuditEventModel
from app.infrastructure.db.client_models import ClientSessionModel
from app.infrastructure.db.library_models import (
    LibraryEntryModel,
    LibraryGrantModel,
    LibraryImportKeyModel,
    LibraryModel,
)
from app.infrastructure.db.models import (
    AnnotationCommentModel,
    AnnotationModel,
    GroupMembershipModel,
    GroupModel,
    GroupPermissionModel,
    InstallationStateModel,
    LibraryItemModel,
    UserModel,
    UserOnboardingStateModel,
    UserSettingModel,
    WebSessionModel,
    WorkspaceMembershipModel,
)
from app.infrastructure.db.sync_models import ReadingStateModel


def _aware_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _begin_serialized(session: Session) -> None:
    if session.bind is not None and session.bind.dialect.name == "sqlite":
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    else:
        session.begin()


@dataclass(slots=True)
class DatabaseUserAdministrationRepository(UserAdministrationRepository):
    session_factory: sessionmaker[Session]

    def list_users(self, *, principal: RequestPrincipal) -> tuple[ManagedUser, ...]:
        with self.session_factory() as session:
            installation = self._require_administrator(session, principal)
            rows = session.execute(
                select(UserModel, WorkspaceMembershipModel.role)
                .join(
                    WorkspaceMembershipModel,
                    WorkspaceMembershipModel.user_id == UserModel.id,
                )
                .where(WorkspaceMembershipModel.workspace_id == principal.active_workspace_id)
                .order_by(UserModel.created_at, UserModel.id)
            ).all()
            user_ids = [user.id for user, _ in rows]
            paper_counts = self._load_paper_counts(
                session,
                workspace_id=principal.active_workspace_id,
                user_ids=user_ids,
            )
            last_active_map = self._load_last_active_at(
                session,
                workspace_id=principal.active_workspace_id,
                user_ids=user_ids,
            )
            return tuple(
                self._record(
                    user,
                    workspace_id=principal.active_workspace_id,
                    workspace_role=role,
                    owner_user_id=installation.owner_user_id,
                    paper_count=paper_counts.get(user.id, 0),
                    last_active_at=last_active_map.get(user.id),
                )
                for user, role in rows
            )

    def create_user(
        self,
        *,
        principal: RequestPrincipal,
        provisioning: ManagedUserProvisioning,
    ) -> ManagedUser:
        session = self.session_factory()
        try:
            _begin_serialized(session)
            installation = self._require_administrator(session, principal)
            username_exists = session.scalar(
                select(func.count())
                .select_from(UserModel)
                .where(func.lower(UserModel.username) == provisioning.username)
            )
            if username_exists:
                raise ManagedUserConflictError("The requested username is unavailable.")
            user = UserModel(
                id=provisioning.id,
                username=provisioning.username,
                display_name=provisioning.display_name,
                password_hash=provisioning.password_hash,
                status="ACTIVE",
                created_at=provisioning.created_at,
                updated_at=provisioning.created_at,
            )
            membership = WorkspaceMembershipModel(
                workspace_id=principal.active_workspace_id,
                user_id=user.id,
                role="MEMBER",
                created_at=provisioning.created_at,
            )
            onboarding = UserOnboardingStateModel(
                user_id=user.id,
                status="PENDING",
                completed_at=None,
                created_at=provisioning.created_at,
                updated_at=provisioning.created_at,
            )
            session.add_all([user, membership, onboarding])
            session.flush()
            from app.application.libraries import grant_new_workspace_member_defaults

            grant_new_workspace_member_defaults(
                session, user_id=user.id, workspace_id=membership.workspace_id,
                granted_by_user_id=principal.user_id, source="ADMIN_MEMBERSHIP",
            )
            result = self._record(
                user,
                workspace_id=membership.workspace_id,
                workspace_role=membership.role,
                owner_user_id=installation.owner_user_id,
            )
            session.commit()
            return result
        except IntegrityError as error:
            session.rollback()
            raise ManagedUserConflictError("The requested username is unavailable.") from error
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def disable_user(
        self,
        *,
        principal: RequestPrincipal,
        target_user_id: str,
        now: datetime,
    ) -> ManagedUser:
        if now.tzinfo is None:
            raise ValueError("User disable time must be timezone-aware.")
        session = self.session_factory()
        try:
            _begin_serialized(session)
            installation = self._require_administrator(session, principal)
            target = session.get(UserModel, target_user_id)
            target_membership = session.get(
                WorkspaceMembershipModel,
                (principal.active_workspace_id, target_user_id),
            )
            if target is None or target_membership is None:
                raise ManagedUserNotFoundError("Managed user was not found.")
            if target.id == installation.owner_user_id:
                raise InstallationOwnerMutationError("The installation owner cannot be disabled.")
            if target.id == principal.user_id:
                raise InstallationOwnerMutationError(
                    "An administrator cannot disable the active account."
                )

            if target.status != "DISABLED":
                target.auth_generation += 1
                target.status = "DISABLED"
                target.updated_at = now
            session.execute(
                update(WebSessionModel)
                .where(
                    WebSessionModel.user_id == target.id,
                    WebSessionModel.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            session.execute(
                update(ClientSessionModel)
                .where(ClientSessionModel.user_id == target.id)
                .values(
                    revoked_at=now,
                    revocation_reason="USER_DISABLED",
                )
            )
            paper_counts = self._load_paper_counts(
                session,
                workspace_id=target_membership.workspace_id,
                user_ids=[target.id],
            )
            last_active_map = self._load_last_active_at(
                session,
                workspace_id=target_membership.workspace_id,
                user_ids=[target.id],
            )
            result = self._record(
                target,
                workspace_id=target_membership.workspace_id,
                workspace_role=target_membership.role,
                owner_user_id=installation.owner_user_id,
                paper_count=paper_counts.get(target.id, 0),
                last_active_at=last_active_map.get(target.id),
            )
            session.commit()
            return result
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    @staticmethod
    def _require_administrator(
        session: Session,
        principal: RequestPrincipal,
    ) -> InstallationStateModel:
        installation = session.get(InstallationStateModel, "installation")
        if (
            installation is None
            or installation.state != "READY"
            or installation.edition != "SERVER"
            or installation.owner_user_id is None
        ):
            raise UserAdministrationStateError(
                "User administration requires a READY Server installation."
            )
        if installation.installation_mode != "MULTI_USER":
            raise UserAdministrationModeError(
                "User administration is unavailable outside multi-user mode."
            )
        actor = session.get(UserModel, principal.user_id)
        actor_membership = session.get(
            WorkspaceMembershipModel,
            (principal.active_workspace_id, principal.user_id),
        )
        administrator_group = session.scalar(
            select(GroupModel)
            .join(
                GroupMembershipModel,
                GroupMembershipModel.group_id == GroupModel.id,
            )
            .join(
                GroupPermissionModel,
                GroupPermissionModel.group_id == GroupModel.id,
            )
            .where(
                GroupMembershipModel.user_id == principal.user_id,
                GroupModel.key == "administrators",
                GroupPermissionModel.permission_key == Permission.USER_MANAGE.value,
            )
        )
        if (
            actor is None
            or actor.status != "ACTIVE"
            or actor_membership is None
            or administrator_group is None
        ):
            raise UserAdministrationDeniedError(
                "The persisted administrator membership is not active."
            )
        return installation

    @staticmethod
    def _load_paper_counts(
        session: Session,
        *,
        workspace_id: str,
        user_ids: list[str],
    ) -> dict[str, int]:
        if not user_ids:
            return {}
        rows = session.execute(
            select(
                LibraryGrantModel.user_id,
                func.count(func.distinct(LibraryItemModel.id)),
            )
            .join(LibraryModel, LibraryModel.id == LibraryGrantModel.library_id)
            .join(LibraryEntryModel, LibraryEntryModel.library_id == LibraryModel.id)
            .join(LibraryItemModel, LibraryItemModel.id == LibraryEntryModel.library_item_id)
            .where(
                LibraryModel.workspace_id == workspace_id,
                LibraryItemModel.workspace_id == workspace_id,
                LibraryGrantModel.can_read.is_(True),
                LibraryGrantModel.user_id.in_(user_ids),
            )
            .group_by(LibraryGrantModel.user_id)
        ).all()
        return {str(user_id): int(count) for user_id, count in rows}

    @staticmethod
    def _load_last_active_at(
        session: Session,
        *,
        workspace_id: str,
        user_ids: list[str],
    ) -> dict[str, datetime]:
        if not user_ids:
            return {}
        latest: dict[str, datetime] = {}

        def _merge(rows: list[tuple[str | None, datetime | None]]) -> None:
            for user_id, timestamp in rows:
                if user_id is None or timestamp is None:
                    continue
                aware = _aware_utc(timestamp)
                current = latest.get(user_id)
                if current is None or aware > current:
                    latest[user_id] = aware

        queries = (
            select(ClientSessionModel.user_id, func.max(ClientSessionModel.last_seen_at))
            .where(
                ClientSessionModel.user_id.in_(user_ids),
                ClientSessionModel.active_workspace_id == workspace_id,
            )
            .group_by(ClientSessionModel.user_id),
            select(WebSessionModel.user_id, func.max(WebSessionModel.created_at))
            .where(
                WebSessionModel.user_id.in_(user_ids),
                WebSessionModel.active_workspace_id == workspace_id,
            )
            .group_by(WebSessionModel.user_id),
            select(AuditEventModel.actor_user_id, func.max(AuditEventModel.created_at))
            .where(
                AuditEventModel.actor_user_id.in_(user_ids),
                AuditEventModel.workspace_id == workspace_id,
            )
            .group_by(AuditEventModel.actor_user_id),
            select(ReadingStateModel.user_id, func.max(ReadingStateModel.updated_at))
            .join(LibraryItemModel, LibraryItemModel.id == ReadingStateModel.library_item_id)
            .where(
                ReadingStateModel.user_id.in_(user_ids),
                LibraryItemModel.workspace_id == workspace_id,
            )
            .group_by(ReadingStateModel.user_id),
            select(AnnotationModel.creator_user_id, func.max(AnnotationModel.updated_at))
            .where(
                AnnotationModel.creator_user_id.in_(user_ids),
                AnnotationModel.workspace_id == workspace_id,
            )
            .group_by(AnnotationModel.creator_user_id),
            select(
                AnnotationCommentModel.creator_user_id,
                func.max(AnnotationCommentModel.updated_at),
            )
            .where(
                AnnotationCommentModel.creator_user_id.in_(user_ids),
                AnnotationCommentModel.workspace_id == workspace_id,
            )
            .group_by(AnnotationCommentModel.creator_user_id),
            select(LibraryImportKeyModel.user_id, func.max(LibraryImportKeyModel.created_at))
            .join(LibraryModel, LibraryModel.id == LibraryImportKeyModel.library_id)
            .where(
                LibraryImportKeyModel.user_id.in_(user_ids),
                LibraryModel.workspace_id == workspace_id,
            )
            .group_by(LibraryImportKeyModel.user_id),
            select(
                UserOnboardingStateModel.user_id,
                func.max(UserOnboardingStateModel.completed_at),
            )
            .where(
                UserOnboardingStateModel.user_id.in_(user_ids),
                UserOnboardingStateModel.completed_at.is_not(None),
            )
            .group_by(UserOnboardingStateModel.user_id),
            select(UserSettingModel.user_id, func.max(UserSettingModel.updated_at))
            .where(UserSettingModel.user_id.in_(user_ids))
            .group_by(UserSettingModel.user_id),
        )
        for query in queries:
            _merge(list(session.execute(query).all()))
        return latest

    @staticmethod
    def _record(
        user: UserModel,
        *,
        workspace_id: str,
        workspace_role: str,
        owner_user_id: str | None,
        paper_count: int = 0,
        last_active_at: datetime | None = None,
    ) -> ManagedUser:
        return ManagedUser(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            status=user.status,
            workspace_id=workspace_id,
            workspace_role=workspace_role,
            is_installation_owner=user.id == owner_user_id,
            created_at=_aware_utc(user.created_at),
            updated_at=_aware_utc(user.updated_at),
            paper_count=paper_count,
            last_active_at=last_active_at,
        )
