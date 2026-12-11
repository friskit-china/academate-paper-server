from __future__ import annotations

from datetime import datetime
from typing import Never
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, SecretStr

from app.api.dependencies import require_request_permission, resolve_request_principal
from app.application.credentials import (
    CredentialApplicationError,
    CredentialMetadata,
    CredentialNotFoundError,
    CredentialPermissionDeniedError,
    CredentialService,
    CredentialStoreUnavailableError,
    CredentialUpdate,
    CredentialWrite,
)
from app.application.settings import clear_credential_from_all_users_llm_routing
from app.domain.auth import Permission, RequestPrincipal
from app.domain.credentials import SensitiveText
from app.domain.llm_providers import (
    API_FORMAT_ANTHROPIC,
    API_FORMAT_GEMINI,
    API_FORMAT_OPENAI_COMPATIBLE,
    PROVIDER_PRESETS,
    THINKING_OPTIONS_BY_FORMAT,
    default_display_name,
    normalize_api_format,
)
from app.infrastructure.llm.chat_client import (
    LOCAL_PLACEHOLDER_API_KEY,
    ChatTransportError,
    discover_provider_models,
    test_chat_connection,
)
from app.infrastructure.llm.provider_http import provider_http_error_message

router = APIRouter(
    prefix="/credentials",
    tags=["credentials"],
    dependencies=[Depends(resolve_request_principal)],
)


class CredentialWriteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Length and format checks happen after SecretStr construction so validation responses cannot
    # echo a rejected plaintext key in Pydantic's ``input`` field.
    provider: str
    api_key: SecretStr
    api_base: str | None = None
    model: str | None = None
    display_name: str | None = None
    api_format: str | None = None
    thinking_effort: str | None = None
    is_shared: bool = False


class CredentialUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    api_key: SecretStr | None = None
    api_base: str | None = None
    model: str | None = None
    display_name: str | None = None
    api_format: str | None = None
    thinking_effort: str | None = None
    is_shared: bool | None = None


class CredentialMetadataResponse(BaseModel):
    id: str
    provider: str
    display_name: str | None = None
    api_format: str = API_FORMAT_OPENAI_COMPATIBLE
    api_base: str | None
    model: str | None
    thinking_effort: str | None = None
    is_shared: bool = False
    is_owner: bool = True
    can_edit: bool = True
    configured: bool
    masked_suffix: str | None
    requires_reentry: bool
    updated_at: datetime


class CredentialListResponse(BaseModel):
    credentials: list[CredentialMetadataResponse]
    can_manage_shared: bool = False


class DefaultCredentialResponse(BaseModel):
    storage_mode: str
    credential: CredentialMetadataResponse | None


class ThinkingOptionResponse(BaseModel):
    value: str
    label: str
    description: str


class ProviderPresetResponse(BaseModel):
    id: str
    label: str
    api_format: str
    default_api_base: str
    suggested_models: list[str]
    thinking_options: list[ThinkingOptionResponse]
    requires_api_key: bool
    description: str
    is_custom: bool


class ApiFormatOptionResponse(BaseModel):
    id: str
    label: str
    description: str


class ProviderCatalogResponse(BaseModel):
    presets: list[ProviderPresetResponse]
    api_formats: list[ApiFormatOptionResponse]
    thinking_options_by_format: dict[str, list[ThinkingOptionResponse]]


class CredentialConnectionTestResponse(BaseModel):
    ok: bool
    provider: str
    model: str
    api_format: str
    latency_ms: int | None = None
    message: str


class ModelDiscoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = "custom"
    api_format: str | None = None
    api_base: str
    api_key: SecretStr | None = None
    credential_id: str | None = None


class DiscoveredModelItemResponse(BaseModel):
    id: str
    label: str | None = None
    owned_by: str | None = None


class ModelDiscoveryResponse(BaseModel):
    ok: bool
    provider: str
    api_format: str
    latency_ms: int | None = None
    models: list[DiscoveredModelItemResponse]
    message: str


_API_FORMAT_OPTIONS: tuple[ApiFormatOptionResponse, ...] = (
    ApiFormatOptionResponse(
        id=API_FORMAT_OPENAI_COMPATIBLE,
        label="OpenAI 兼容 (Chat Completions)",
        description=(
            "兼容 OpenAI、DeepSeek、智谱 GLM、Kimi、Qwen、硅基流动、"
            "OpenRouter、Ollama 及大多数中转接口"
        ),
    ),
    ApiFormatOptionResponse(
        id=API_FORMAT_ANTHROPIC,
        label="Anthropic (Messages API)",
        description="适用于 Anthropic Claude 官方接口及兼容 /v1/messages 的代理服务",
    ),
    ApiFormatOptionResponse(
        id=API_FORMAT_GEMINI,
        label="Google Gemini (generateContent)",
        description="适用于 Google Gemini 原生 REST API 及兼容网关",
    ),
)


def _credential_service(request: Request) -> CredentialService:
    service = getattr(request.app.state, "credential_service", None)
    if service is None:
        # No fallback to environment API keys: packaged adapters must be wired explicitly.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Protected credential storage is not available in this runtime.",
        )
    return service


def _is_persisted_admin(request: Request, principal: RequestPrincipal) -> bool:
    if not principal.has(Permission.USER_MANAGE):
        return False
    session_factory = getattr(request.app.state, "session_factory", None)
    identity_provider = getattr(request.app.state, "identity_provider", None)
    resolve_in_session = getattr(identity_provider, "resolve_principal_in_session", None)
    if session_factory is None or not callable(resolve_in_session):
        return True
    with session_factory() as session:
        current = resolve_in_session(
            session,
            user_id=principal.user_id,
            workspace_id=principal.active_workspace_id,
        )
        return current.has(Permission.USER_MANAGE)


def _write(payload: CredentialWriteRequest) -> CredentialWrite:
    return CredentialWrite(
        provider=payload.provider,
        api_key=SensitiveText(payload.api_key.get_secret_value()),
        api_base=payload.api_base,
        model=payload.model,
        display_name=payload.display_name,
        api_format=payload.api_format,
        thinking_effort=payload.thinking_effort,
        is_shared=bool(payload.is_shared),
    )


def _update(payload: CredentialUpdateRequest) -> CredentialUpdate:
    secret: SensitiveText | None = None
    if payload.api_key is not None:
        raw_secret = payload.api_key.get_secret_value()
        if raw_secret:
            secret = SensitiveText(raw_secret)
    return CredentialUpdate(
        provider=payload.provider,
        api_key=secret,
        api_base=payload.api_base,
        model=payload.model,
        display_name=payload.display_name,
        api_format=payload.api_format,
        thinking_effort=payload.thinking_effort,
        is_shared=payload.is_shared,
    )


def _response(
    metadata: CredentialMetadata,
    *,
    viewer_user_id: str | None = None,
    is_admin: bool = False,
) -> CredentialMetadataResponse:
    is_owner = (
        metadata.user_id == viewer_user_id
        if viewer_user_id is not None and metadata.user_id is not None
        else True
    )
    can_edit = is_admin if metadata.is_shared else is_owner
    masked_suffix = (
        metadata.masked_suffix
        if (is_owner or is_admin)
        else ("••••" if metadata.configured else None)
    )
    return CredentialMetadataResponse(
        id=metadata.id,
        provider=metadata.provider,
        display_name=metadata.display_name or default_display_name(metadata.provider),
        api_format=metadata.api_format,
        api_base=metadata.api_base,
        model=metadata.model,
        thinking_effort=metadata.thinking_effort,
        is_shared=metadata.is_shared,
        is_owner=is_owner,
        can_edit=can_edit,
        configured=metadata.configured,
        masked_suffix=masked_suffix,
        requires_reentry=metadata.requires_reentry,
        updated_at=metadata.updated_at,
    )


def _raise_write_error(error: CredentialApplicationError) -> Never:
    if isinstance(error, CredentialPermissionDeniedError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(error),
        ) from error
    if isinstance(error, CredentialNotFoundError):
        raise HTTPException(status_code=404, detail="Credential not found.") from error
    if isinstance(error, CredentialStoreUnavailableError) or error.requires_reentry:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Protected credential storage requires recovery before saving this value.",
        ) from error
    raise HTTPException(status_code=422, detail="The credential could not be saved.") from error


@router.get("/providers", response_model=ProviderCatalogResponse)
def list_provider_presets(request: Request) -> ProviderCatalogResponse:
    require_request_permission(request, Permission.CREDENTIAL_READ)
    return ProviderCatalogResponse(
        presets=[
            ProviderPresetResponse(
                id=preset.id,
                label=preset.label,
                api_format=preset.api_format,
                default_api_base=preset.default_api_base,
                suggested_models=list(preset.suggested_models),
                thinking_options=[
                    ThinkingOptionResponse(
                        value=opt.value,
                        label=opt.label,
                        description=opt.description,
                    )
                    for opt in preset.thinking_options
                ],
                requires_api_key=preset.requires_api_key,
                description=preset.description,
                is_custom=preset.is_custom,
            )
            for preset in PROVIDER_PRESETS
        ],
        api_formats=list(_API_FORMAT_OPTIONS),
        thinking_options_by_format={
            fmt: [
                ThinkingOptionResponse(
                    value=opt.value,
                    label=opt.label,
                    description=opt.description,
                )
                for opt in opts
            ]
            for fmt, opts in THINKING_OPTIONS_BY_FORMAT.items()
        },
    )


@router.post("/discover-models", response_model=ModelDiscoveryResponse)
def discover_models(
    payload: ModelDiscoveryRequest,
    request: Request,
) -> ModelDiscoveryResponse:
    principal = require_request_permission(request, Permission.CREDENTIAL_WRITE)
    clean_provider = payload.provider.strip().lower() or "custom"
    clean_base = payload.api_base.strip()
    parsed = urlsplit(clean_base)
    if (
        not clean_base
        or len(clean_base) > 2048
        or parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "Credential API base must be an HTTP(S) origin/path without userinfo, "
                "query, or fragment."
            ),
        )
    try:
        resolved_format = normalize_api_format(payload.api_format, provider=clean_provider)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    raw_api_key = (
        payload.api_key.get_secret_value().strip() if payload.api_key is not None else ""
    )
    if not raw_api_key and payload.credential_id:
        service = _credential_service(request)
        is_admin = _is_persisted_admin(request, principal)
        try:
            # Only callers allowed to edit the credential may send its stored key to a
            # request-supplied api_base, preventing SSRF key exfiltration on shared providers.
            resolved = service.resolve_for_edit(
                payload.credential_id,
                principal.user_id,
                is_admin=is_admin,
            )
        except CredentialApplicationError as error:
            _raise_write_error(error)
        raw_api_key = resolved.api_key.reveal().strip()

    if not raw_api_key:
        if clean_provider == "ollama" and resolved_format == API_FORMAT_OPENAI_COMPATIBLE:
            raw_api_key = LOCAL_PLACEHOLDER_API_KEY
        else:
            return ModelDiscoveryResponse(
                ok=False,
                provider=clean_provider,
                api_format=resolved_format,
                models=[],
                message="请先填写 API 密钥后再自动探测模型。",
            )

    try:
        discovered = discover_provider_models(
            api_key=raw_api_key,
            api_base=clean_base,
            provider=clean_provider,
            api_format=resolved_format,
            timeout_seconds=15,
        )
        items = [
            DiscoveredModelItemResponse(
                id=item.id,
                label=item.label,
                owned_by=item.owned_by,
            )
            for item in discovered.models
        ]
        if items:
            summary = (
                f"已探测到 {len(items)} 个可用模型（延迟 {discovered.latency_ms} ms），"
                "点击即可填入。"
            )
        else:
            summary = "接口已响应，但未返回可用模型列表，请手动填写模型名称。"
        return ModelDiscoveryResponse(
            ok=True,
            provider=clean_provider,
            api_format=resolved_format,
            latency_ms=discovered.latency_ms,
            models=items,
            message=summary,
        )
    except ChatTransportError as error:
        if error.diagnostic is not None:
            status_code = error.diagnostic.status_code
            raw_msg = error.diagnostic.provider_message
            raw_suffix = f" 原始错误：{raw_msg}" if raw_msg else ""
            if error.diagnostic.is_insufficient_balance:
                message = (
                    f"余额或额度不足（HTTP {status_code}, code={error.diagnostic.error_code}）。"
                    f"{raw_suffix}"
                ).strip()
            elif status_code in {404, 405, 501}:
                message = (
                    f"该服务商未开放标准模型列表接口（HTTP {status_code}），请手动填写模型名称。"
                    f"{raw_suffix}"
                ).strip()
            elif status_code in {401, 403}:
                message = (
                    f"鉴权失败（HTTP {status_code}），请检查 API 密钥或接口权限。{raw_suffix}"
                ).strip()
            else:
                message = provider_http_error_message("Model discovery", error.diagnostic)
        elif error.kind == "timeout":
            message = "探测超时，请检查 API 基础地址和网络连通性。"
        elif error.kind == "network":
            message = f"网络请求失败（{error.error_code or 'URLError'}），请检查 API 基础地址。"
        else:
            message = "服务端返回了无法解析的 JSON 响应，请检查协议类型与接口路径。"
        return ModelDiscoveryResponse(
            ok=False,
            provider=clean_provider,
            api_format=resolved_format,
            models=[],
            message=message,
        )
    except ValueError as error:
        return ModelDiscoveryResponse(
            ok=False,
            provider=clean_provider,
            api_format=resolved_format,
            models=[],
            message=str(error),
        )


@router.get("", response_model=CredentialListResponse)
def list_credentials(request: Request) -> CredentialListResponse:
    principal = require_request_permission(request, Permission.CREDENTIAL_READ)
    service = _credential_service(request)
    is_admin = _is_persisted_admin(request, principal)
    return CredentialListResponse(
        credentials=[
            _response(item, viewer_user_id=principal.user_id, is_admin=is_admin)
            for item in service.list_for_user(principal.user_id)
        ],
        can_manage_shared=is_admin,
    )


@router.get("/default", response_model=DefaultCredentialResponse)
def get_default_credential(request: Request) -> DefaultCredentialResponse:
    principal = require_request_permission(request, Permission.CREDENTIAL_READ)
    service = getattr(request.app.state, "credential_service", None)
    if service is None:
        return DefaultCredentialResponse(storage_mode="environment", credential=None)
    is_admin = _is_persisted_admin(request, principal)
    metadata = service.default_for_user(principal.user_id)
    return DefaultCredentialResponse(
        storage_mode="protected",
        credential=(
            _response(metadata, viewer_user_id=principal.user_id, is_admin=is_admin)
            if metadata is not None
            else None
        ),
    )


@router.put("/default", response_model=CredentialMetadataResponse)
def replace_default_credential(
    payload: CredentialWriteRequest,
    request: Request,
) -> CredentialMetadataResponse:
    principal = require_request_permission(request, Permission.CREDENTIAL_WRITE)
    service = _credential_service(request)
    is_admin = _is_persisted_admin(request, principal)
    try:
        saved = service.upsert_default_for_user(
            principal.user_id,
            _write(payload),
            is_admin=is_admin,
        )
        return _response(saved, viewer_user_id=principal.user_id, is_admin=is_admin)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except CredentialApplicationError as error:
        _raise_write_error(error)


@router.get("/{credential_id}", response_model=CredentialMetadataResponse)
def get_credential(credential_id: str, request: Request) -> CredentialMetadataResponse:
    principal = require_request_permission(request, Permission.CREDENTIAL_READ)
    service = _credential_service(request)
    is_admin = _is_persisted_admin(request, principal)
    try:
        item = service.get_for_user(credential_id, principal.user_id)
        return _response(item, viewer_user_id=principal.user_id, is_admin=is_admin)
    except CredentialNotFoundError as error:
        raise HTTPException(status_code=404, detail="Credential not found.") from error


@router.post("", response_model=CredentialMetadataResponse, status_code=status.HTTP_201_CREATED)
def create_credential(
    payload: CredentialWriteRequest,
    request: Request,
) -> CredentialMetadataResponse:
    principal = require_request_permission(request, Permission.CREDENTIAL_WRITE)
    service = _credential_service(request)
    is_admin = _is_persisted_admin(request, principal)
    try:
        saved = service.create_for_user(principal.user_id, _write(payload), is_admin=is_admin)
        return _response(saved, viewer_user_id=principal.user_id, is_admin=is_admin)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except CredentialApplicationError as error:
        _raise_write_error(error)


def _clear_unshared_routing_if_needed(
    request: Request,
    *,
    credential_id: str,
    owner_user_id: str | None,
    is_shared: bool,
) -> None:
    if is_shared:
        return
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        return
    with session_factory() as session:
        if clear_credential_from_all_users_llm_routing(
            session,
            credential_id=credential_id,
            exclude_user_id=owner_user_id,
        ):
            session.commit()


@router.put("/{credential_id}", response_model=CredentialMetadataResponse)
def replace_credential(
    credential_id: str,
    payload: CredentialWriteRequest,
    request: Request,
) -> CredentialMetadataResponse:
    principal = require_request_permission(request, Permission.CREDENTIAL_WRITE)
    service = _credential_service(request)
    is_admin = _is_persisted_admin(request, principal)
    try:
        saved = service.replace_for_user(
            credential_id,
            principal.user_id,
            _write(payload),
            is_admin=is_admin,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except CredentialApplicationError as error:
        _raise_write_error(error)
    if is_admin:
        _clear_unshared_routing_if_needed(
            request,
            credential_id=credential_id,
            owner_user_id=saved.user_id,
            is_shared=saved.is_shared,
        )
    return _response(saved, viewer_user_id=principal.user_id, is_admin=is_admin)


@router.patch("/{credential_id}", response_model=CredentialMetadataResponse)
def update_credential(
    credential_id: str,
    payload: CredentialUpdateRequest,
    request: Request,
) -> CredentialMetadataResponse:
    principal = require_request_permission(request, Permission.CREDENTIAL_WRITE)
    service = _credential_service(request)
    is_admin = _is_persisted_admin(request, principal)
    try:
        saved = service.update_for_user(
            credential_id,
            principal.user_id,
            _update(payload),
            is_admin=is_admin,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except CredentialApplicationError as error:
        _raise_write_error(error)
    if is_admin:
        _clear_unshared_routing_if_needed(
            request,
            credential_id=credential_id,
            owner_user_id=saved.user_id,
            is_shared=saved.is_shared,
        )
    return _response(saved, viewer_user_id=principal.user_id, is_admin=is_admin)


@router.post("/{credential_id}/test", response_model=CredentialConnectionTestResponse)
def test_credential_connection(
    credential_id: str,
    request: Request,
) -> CredentialConnectionTestResponse:
    principal = require_request_permission(request, Permission.CREDENTIAL_WRITE)
    service = _credential_service(request)
    try:
        resolved = service.resolve_for_user(credential_id, principal.user_id)
    except CredentialNotFoundError as error:
        raise HTTPException(status_code=404, detail="Credential not found.") from error
    except CredentialApplicationError as error:
        _raise_write_error(error)

    api_base = (resolved.api_base or "").strip()
    model = (resolved.model or "").strip()
    if not api_base or not model:
        return CredentialConnectionTestResponse(
            ok=False,
            provider=resolved.provider,
            model=model,
            api_format=resolved.api_format,
            message="请先完善 API 基础地址和模型名称后再测试连接。",
        )
    try:
        result = test_chat_connection(
            api_key=resolved.api_key.reveal(),
            model=model,
            api_base=api_base,
            provider=resolved.provider,
            api_format=resolved.api_format,
            thinking_effort=resolved.thinking_effort,
            timeout_seconds=15,
        )
        return CredentialConnectionTestResponse(
            ok=True,
            provider=resolved.provider,
            model=model,
            api_format=resolved.api_format,
            latency_ms=result.latency_ms,
            message=f"连接成功（延迟 {result.latency_ms} ms）。",
        )
    except ChatTransportError as error:
        if error.diagnostic is not None:
            raw_msg = error.diagnostic.provider_message
            raw_suffix = f" 原始错误：{raw_msg}" if raw_msg else ""
            if error.diagnostic.is_insufficient_balance:
                message = (
                    f"余额或额度不足（HTTP {error.diagnostic.status_code}, "
                    f"code={error.diagnostic.error_code}）。{raw_suffix}"
                ).strip()
            elif error.diagnostic.status_code == 429:
                message = (
                    f"触发服务商速率/并发限制（HTTP 429, "
                    f"code={error.diagnostic.error_code}）。{raw_suffix}"
                ).strip()
            else:
                message = provider_http_error_message("Connection test", error.diagnostic)
        elif error.kind == "timeout":
            message = "连接超时，请检查 API 地址和网络连通性。"
        elif error.kind == "network":
            message = f"网络请求失败（{error.error_code or 'URLError'}），请检查 API 基础地址。"
        else:
            message = "服务端返回了无法解析的 JSON 响应，请检查协议类型与接口路径。"
        return CredentialConnectionTestResponse(
            ok=False,
            provider=resolved.provider,
            model=model,
            api_format=resolved.api_format,
            message=message,
        )
    except ValueError as error:
        return CredentialConnectionTestResponse(
            ok=False,
            provider=resolved.provider,
            model=model,
            api_format=resolved.api_format,
            message=str(error),
        )


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_credential(credential_id: str, request: Request) -> Response:
    principal = require_request_permission(request, Permission.CREDENTIAL_WRITE)
    service = _credential_service(request)
    is_admin = _is_persisted_admin(request, principal)
    try:
        service.delete_for_user(credential_id, principal.user_id, is_admin=is_admin)
    except CredentialApplicationError as error:
        _raise_write_error(error)
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is not None:
        with session_factory() as session:
            if clear_credential_from_all_users_llm_routing(
                session,
                credential_id=credential_id,
            ):
                session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
