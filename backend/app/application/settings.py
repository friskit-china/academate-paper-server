from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.infrastructure.db.library_models import LibraryModel
from app.infrastructure.db.models import (
    ApplicationSettingModel,
    InstallationStateModel,
    LibraryItemModel,
    UserModel,
    UserSettingModel,
    WorkspaceMembershipModel,
)
from app.infrastructure.llm import DEFAULT_TRANSLATION_SYSTEM_PROMPT

TRANSLATION_SYSTEM_PROMPT_KEY = "translation.system_prompt"
AUTOMATIC_AI_REPAIR_ENABLED_KEY = "render_repair.automatic_ai_enabled"
AUTOMATIC_TRANSLATION_ENABLED_KEY = "translation.automatic_enabled"
LLM_PROVIDER_ROUTING_KEY = "llm.provider_routing"
WORKER_LLM_CONCURRENCY_KEY = "worker.llm_concurrency"
WORKER_LLM_CONCURRENCY_MIN = 1
WORKER_LLM_CONCURRENCY_MAX = 8
TRANSLATION_SYSTEM_PROMPT_MIN_LENGTH = 80
TRANSLATION_SYSTEM_PROMPT_MAX_LENGTH = 8000
ENTITY_ALIGNMENT_SYSTEM_PROMPT = (
    "Required entity alignment policy: For every entity, source_term must be the exact "
    "case-sensitive contiguous English phrase in source_text that directly and exclusively "
    "produced translated_term. Never infer, broaden, combine non-contiguous words, or select a "
    "nearby but different phrase. Return each unique translated_term/source_term mapping at most "
    "once per unit, even if the term occurs repeatedly. Omit the entity whenever the "
    "correspondence is uncertain."
)

_MISSING = object()


@dataclass(frozen=True, slots=True)
class UserWorkspacePreference:
    user_id: str
    workspace_id: str


def _require_user_id(user_id: str) -> str:
    normalized = user_id.strip()
    if not normalized:
        raise ValueError("A user-scoped setting requires a non-empty user id.")
    return normalized


def _legacy_owner_setting(
    session: Session,
    *,
    user_id: str,
    key: str,
    decode: Callable[[str], Any],
) -> Any:
    """Read the frozen pre-M5 table only for the installation owner.

    Migration 0017 copies every known preference into ``user_settings``. This narrow fallback is
    retained only for the rolling migration window where application code may start before that
    copy is visible. It is deliberately owner-bound: a second user must never inherit a legacy
    deployment-global preference merely because their scoped row is absent.
    """

    installation = session.get(InstallationStateModel, "installation")
    if installation is None or installation.owner_user_id != user_id:
        return _MISSING
    legacy = session.get(ApplicationSettingModel, key)
    if legacy is None:
        return _MISSING
    try:
        return decode(legacy.value_text)
    except (TypeError, ValueError):
        return _MISSING


def get_user_setting_value(
    session: Session,
    *,
    user_id: str,
    key: str,
    default: Any,
    legacy_decode: Callable[[str], Any] | None = None,
) -> Any:
    """Load one explicitly user-owned setting, with a read-only owner legacy fallback."""

    scoped_user_id = _require_user_id(user_id)
    setting = session.get(UserSettingModel, (scoped_user_id, key))
    if setting is not None:
        return setting.value_json
    if legacy_decode is not None:
        legacy_value = _legacy_owner_setting(
            session,
            user_id=scoped_user_id,
            key=key,
            decode=legacy_decode,
        )
        if legacy_value is not _MISSING:
            return legacy_value
    return default


def save_user_setting_value(
    session: Session,
    *,
    user_id: str,
    key: str,
    value: Any,
) -> None:
    """Upsert a scoped preference without ever mutating ``application_settings``."""

    scoped_user_id = _require_user_id(user_id)
    setting = session.get(UserSettingModel, (scoped_user_id, key))
    if setting is None:
        session.add(UserSettingModel(user_id=scoped_user_id, key=key, value_json=value))
    else:
        setting.value_json = value


def validate_translation_system_prompt(value: str) -> str:
    prompt = value.strip()
    if not (
        TRANSLATION_SYSTEM_PROMPT_MIN_LENGTH <= len(prompt) <= TRANSLATION_SYSTEM_PROMPT_MAX_LENGTH
    ):
        raise ValueError(
            "Translation system prompt must contain between "
            f"{TRANSLATION_SYSTEM_PROMPT_MIN_LENGTH} and "
            f"{TRANSLATION_SYSTEM_PROMPT_MAX_LENGTH} characters."
        )
    return prompt


def get_translation_system_prompt(session: Session, *, user_id: str) -> str:
    value = get_user_setting_value(
        session,
        user_id=user_id,
        key=TRANSLATION_SYSTEM_PROMPT_KEY,
        default=DEFAULT_TRANSLATION_SYSTEM_PROMPT,
        legacy_decode=str,
    )
    return value if isinstance(value, str) else DEFAULT_TRANSLATION_SYSTEM_PROMPT


def load_translation_system_prompt(
    session_factory: sessionmaker[Session],
    *,
    user_id: str,
) -> str:
    with session_factory() as session:
        return get_translation_system_prompt(session, user_id=user_id)


def compose_translation_system_prompt(base_prompt: str) -> str:
    return f"{base_prompt.rstrip()}\n\n{ENTITY_ALIGNMENT_SYSTEM_PROMPT}"


def get_effective_translation_system_prompt(session: Session, *, user_id: str) -> str:
    return compose_translation_system_prompt(
        get_translation_system_prompt(session, user_id=user_id)
    )


def load_effective_translation_system_prompt(
    session_factory: sessionmaker[Session],
    *,
    user_id: str,
) -> str:
    with session_factory() as session:
        return get_effective_translation_system_prompt(session, user_id=user_id)


def save_translation_system_prompt(session: Session, value: str, *, user_id: str) -> str:
    prompt = validate_translation_system_prompt(value)
    save_user_setting_value(
        session,
        user_id=user_id,
        key=TRANSLATION_SYSTEM_PROMPT_KEY,
        value=prompt,
    )
    return prompt


def reset_translation_system_prompt(session: Session, *, user_id: str) -> str:
    # Persist the default instead of deleting the scoped row. During the migration compatibility
    # window, deletion would otherwise reveal the frozen legacy value again.
    save_user_setting_value(
        session,
        user_id=user_id,
        key=TRANSLATION_SYSTEM_PROMPT_KEY,
        value=DEFAULT_TRANSLATION_SYSTEM_PROMPT,
    )
    return DEFAULT_TRANSLATION_SYSTEM_PROMPT


def _decode_legacy_bool(value: str) -> bool:
    if value == "true":
        return True
    if value == "false":
        return False
    raise ValueError("Legacy boolean setting is invalid.")


def get_automatic_ai_repair_enabled(session: Session, *, user_id: str) -> bool:
    value = get_user_setting_value(
        session,
        user_id=user_id,
        key=AUTOMATIC_AI_REPAIR_ENABLED_KEY,
        default=False,
        legacy_decode=_decode_legacy_bool,
    )
    return value is True


def load_automatic_ai_repair_enabled(
    session_factory: sessionmaker[Session],
    *,
    user_id: str,
) -> bool:
    with session_factory() as session:
        return get_automatic_ai_repair_enabled(session, user_id=user_id)


def save_automatic_ai_repair_enabled(
    session: Session,
    enabled: bool,
    *,
    user_id: str,
) -> bool:
    save_user_setting_value(
        session,
        user_id=user_id,
        key=AUTOMATIC_AI_REPAIR_ENABLED_KEY,
        value=enabled,
    )
    return enabled


def get_automatic_translation_enabled(session: Session, *, user_id: str) -> bool:
    value = get_user_setting_value(
        session,
        user_id=user_id,
        key=AUTOMATIC_TRANSLATION_ENABLED_KEY,
        default=False,
        legacy_decode=_decode_legacy_bool,
    )
    return value is True


def load_automatic_translation_enabled(
    session_factory: sessionmaker[Session],
    *,
    user_id: str,
) -> bool:
    with session_factory() as session:
        return get_automatic_translation_enabled(session, user_id=user_id)


def save_automatic_translation_enabled(
    session: Session,
    enabled: bool,
    *,
    user_id: str,
) -> bool:
    save_user_setting_value(
        session,
        user_id=user_id,
        key=AUTOMATIC_TRANSLATION_ENABLED_KEY,
        value=enabled,
    )
    return enabled


def enabled_user_workspace_preferences(
    session: Session,
    *,
    key: str,
    paper_id: str | None = None,
) -> tuple[UserWorkspacePreference, ...]:
    """Resolve explicit opt-ins to active membership scopes.

    A canonical deterministic task has no requester by design. Its completion may be used only as
    an event: callers fan out through durable library membership and typed user preferences, then
    create one correctly scoped downstream LLM task per returned principal. Browser-provided user
    or workspace identifiers never participate in this lookup.
    """

    if key not in {
        AUTOMATIC_TRANSLATION_ENABLED_KEY,
        AUTOMATIC_AI_REPAIR_ENABLED_KEY,
    }:
        raise ValueError(f"Unsupported boolean user preference key: {key}")

    statement = (
        select(
            WorkspaceMembershipModel.user_id,
            WorkspaceMembershipModel.workspace_id,
            UserSettingModel.value_json,
        )
        .join(UserModel, UserModel.id == WorkspaceMembershipModel.user_id)
        .join(
            UserSettingModel,
            (UserSettingModel.user_id == WorkspaceMembershipModel.user_id)
            & (UserSettingModel.key == key),
        )
        .where(UserModel.status == "ACTIVE")
    )
    if paper_id is not None:
        statement = statement.join(
            LibraryItemModel,
            (LibraryItemModel.workspace_id == WorkspaceMembershipModel.workspace_id)
            & (LibraryItemModel.paper_id == paper_id),
        )
    rows = session.execute(
        statement.distinct().order_by(
            WorkspaceMembershipModel.workspace_id,
            WorkspaceMembershipModel.user_id,
        )
    ).all()
    if paper_id is not None:
        from app.application.libraries import has_current_library_access

        workspaces_with_libraries: dict[str, bool] = {}
        filtered: list[UserWorkspacePreference] = []
        for user_id, workspace_id, value in rows:
            if value is not True:
                continue
            has_libraries = workspaces_with_libraries.get(workspace_id)
            if has_libraries is None:
                has_libraries = (
                    session.scalar(
                        select(LibraryModel.id)
                        .where(LibraryModel.workspace_id == workspace_id)
                        .limit(1)
                    )
                    is not None
                )
                workspaces_with_libraries[workspace_id] = has_libraries
            if has_libraries and not has_current_library_access(
                session,
                user_id=user_id,
                workspace_id=workspace_id,
                paper_id=paper_id,
                action="read",
            ):
                continue
            filtered.append(UserWorkspacePreference(user_id=user_id, workspace_id=workspace_id))
        return tuple(filtered)
    return tuple(
        UserWorkspacePreference(user_id=user_id, workspace_id=workspace_id)
        for user_id, workspace_id, value in rows
        if value is True
    )


@dataclass(frozen=True, slots=True)
class LlmProviderRouting:
    default_credential_id: str | None = None
    translation_credential_id: str | None = None
    qa_credential_id: str | None = None
    paper_map_credential_id: str | None = None
    render_repair_credential_id: str | None = None

    def credential_id_for(self, feature: str) -> str | None:
        return {
            "default": self.default_credential_id,
            "translation": self.translation_credential_id,
            "qa": self.qa_credential_id,
            "paper_map": self.paper_map_credential_id,
            "render_repair": self.render_repair_credential_id,
        }.get(feature)

    def as_dict(self) -> dict[str, str | None]:
        return {
            "default_credential_id": self.default_credential_id,
            "translation_credential_id": self.translation_credential_id,
            "qa_credential_id": self.qa_credential_id,
            "paper_map_credential_id": self.paper_map_credential_id,
            "render_repair_credential_id": self.render_repair_credential_id,
        }


def _clean_routing_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped if stripped and len(stripped) <= 64 else None


def get_llm_provider_routing(session: Session, *, user_id: str) -> LlmProviderRouting:
    raw = get_user_setting_value(
        session,
        user_id=user_id,
        key=LLM_PROVIDER_ROUTING_KEY,
        default=None,
    )
    if not isinstance(raw, dict):
        return LlmProviderRouting()
    return LlmProviderRouting(
        default_credential_id=_clean_routing_id(raw.get("default_credential_id")),
        translation_credential_id=_clean_routing_id(raw.get("translation_credential_id")),
        qa_credential_id=_clean_routing_id(raw.get("qa_credential_id")),
        paper_map_credential_id=_clean_routing_id(raw.get("paper_map_credential_id")),
        render_repair_credential_id=_clean_routing_id(raw.get("render_repair_credential_id")),
    )


def save_llm_provider_routing(
    session: Session,
    routing: LlmProviderRouting,
    *,
    user_id: str,
) -> LlmProviderRouting:
    normalized = LlmProviderRouting(
        default_credential_id=_clean_routing_id(routing.default_credential_id),
        translation_credential_id=_clean_routing_id(routing.translation_credential_id),
        qa_credential_id=_clean_routing_id(routing.qa_credential_id),
        paper_map_credential_id=_clean_routing_id(routing.paper_map_credential_id),
        render_repair_credential_id=_clean_routing_id(routing.render_repair_credential_id),
    )
    save_user_setting_value(
        session,
        user_id=user_id,
        key=LLM_PROVIDER_ROUTING_KEY,
        value=normalized.as_dict(),
    )
    return normalized


def clear_credential_from_llm_routing(
    session: Session,
    *,
    user_id: str,
    credential_id: str,
) -> bool:
    current = get_llm_provider_routing(session, user_id=user_id)
    updated = LlmProviderRouting(
        default_credential_id=(
            None
            if current.default_credential_id == credential_id
            else current.default_credential_id
        ),
        translation_credential_id=(
            None
            if current.translation_credential_id == credential_id
            else current.translation_credential_id
        ),
        qa_credential_id=(
            None if current.qa_credential_id == credential_id else current.qa_credential_id
        ),
        paper_map_credential_id=(
            None
            if current.paper_map_credential_id == credential_id
            else current.paper_map_credential_id
        ),
        render_repair_credential_id=(
            None
            if current.render_repair_credential_id == credential_id
            else current.render_repair_credential_id
        ),
    )
    if updated == current:
        return False
    save_llm_provider_routing(session, updated, user_id=user_id)
    return True


def clear_credential_from_all_users_llm_routing(
    session: Session,
    *,
    credential_id: str,
    exclude_user_id: str | None = None,
) -> int:
    """Remove a deleted or unshared credential from every affected user's routing map."""
    rows = session.scalars(
        select(UserSettingModel).where(UserSettingModel.key == LLM_PROVIDER_ROUTING_KEY)
    ).all()
    cleared_count = 0
    for row in rows:
        if exclude_user_id and row.user_id == exclude_user_id:
            continue
        if clear_credential_from_llm_routing(
            session,
            user_id=row.user_id,
            credential_id=credential_id,
        ):
            cleared_count += 1
    return cleared_count


def normalize_worker_llm_concurrency(value: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < WORKER_LLM_CONCURRENCY_MIN
        or value > WORKER_LLM_CONCURRENCY_MAX
    ):
        raise ValueError(
            "Worker LLM concurrency must be an integer between "
            f"{WORKER_LLM_CONCURRENCY_MIN} and {WORKER_LLM_CONCURRENCY_MAX}."
        )
    return value


def get_worker_llm_concurrency(session: Session, *, default: int = 1) -> int:
    fallback = max(
        WORKER_LLM_CONCURRENCY_MIN,
        min(WORKER_LLM_CONCURRENCY_MAX, int(default)),
    )
    setting = session.get(ApplicationSettingModel, WORKER_LLM_CONCURRENCY_KEY)
    if setting is None:
        return fallback
    try:
        parsed = int(setting.value_text.strip())
    except (AttributeError, TypeError, ValueError):
        return fallback
    if parsed < WORKER_LLM_CONCURRENCY_MIN or parsed > WORKER_LLM_CONCURRENCY_MAX:
        return fallback
    return parsed


def save_worker_llm_concurrency(session: Session, concurrency: int) -> int:
    normalized = normalize_worker_llm_concurrency(concurrency)
    setting = session.get(ApplicationSettingModel, WORKER_LLM_CONCURRENCY_KEY)
    if setting is None:
        session.add(
            ApplicationSettingModel(
                key=WORKER_LLM_CONCURRENCY_KEY,
                value_text=str(normalized),
            )
        )
    else:
        setting.value_text = str(normalized)
    return normalized
