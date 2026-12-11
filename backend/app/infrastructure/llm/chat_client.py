from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any

from app.domain.llm_providers import (
    API_FORMAT_ANTHROPIC,
    API_FORMAT_GEMINI,
    API_FORMAT_OPENAI_COMPATIBLE,
    PROVIDER_PRESET_MAP,
    ApiFormat,
    normalize_api_format,
)
from app.infrastructure.llm.provider_http import (
    ProviderHTTPDiagnostic,
    read_provider_http_error,
    sanitize_provider_identifier,
)

DEFAULT_GLM_API_BASE = "https://open.bigmodel.cn/api/paas/v4"
ANTHROPIC_API_VERSION = "2023-06-01"
LOCAL_PLACEHOLDER_API_KEY = "ollama-local"


class ChatTransportError(RuntimeError):
    """Low-level transport/protocol error mapped by each task adapter."""

    def __init__(
        self,
        message: str,
        *,
        kind: str,
        diagnostic: ProviderHTTPDiagnostic | None = None,
        http_error: urllib.error.HTTPError | None = None,
        client_request_id: str = "",
        retryable: bool = False,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.diagnostic = diagnostic
        self.http_error = http_error
        self.client_request_id = client_request_id
        self.retryable = retryable
        self.error_code = error_code


@dataclass(frozen=True, slots=True)
class ChatCompletionResponse:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    latency_ms: int
    provider_request_id: str


def decode_structured_json(value: object) -> object | None:
    """Decode JSON text, tolerating optional Markdown code fences around the JSON object."""

    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    content = value.strip()
    if content.startswith("```"):
        lines = content.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        content = "\n".join(lines).strip()
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        start = content.find("{")
        if start < 0:
            return None
        try:
            parsed, _ = json.JSONDecoder().raw_decode(content[start:])
            return parsed
        except json.JSONDecodeError:
            return None


def resolve_chat_endpoint(
    *,
    api_base: str,
    api_format: ApiFormat,
    provider: str,
    model: str,
) -> str:
    base = api_base.strip().rstrip("/")
    if not base:
        if provider.strip().lower() == "glm" and api_format == API_FORMAT_OPENAI_COMPATIBLE:
            base = DEFAULT_GLM_API_BASE
        else:
            raise ValueError(f"Provider '{provider}' requires an explicit API base.")
    if api_format == API_FORMAT_OPENAI_COMPATIBLE:
        return base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    if api_format == API_FORMAT_ANTHROPIC:
        if base.endswith("/messages"):
            return base
        if base.endswith("/v1"):
            return f"{base}/messages"
        return f"{base}/v1/messages"
    if api_format == API_FORMAT_GEMINI:
        if ":generateContent" in base:
            return base
        encoded_model = urllib.parse.quote(model.strip(), safe="")
        return f"{base}/models/{encoded_model}:generateContent"
    raise ValueError(f"Unsupported API format: {api_format}")


def _extract_openai_text(response_payload: Any) -> str | None:
    try:
        content = response_payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        joined = "".join(parts)
        return joined if joined.strip() else None
    return None


def _extract_anthropic_text(response_payload: Any) -> str | None:
    if not isinstance(response_payload, dict):
        return None
    blocks = response_payload.get("content")
    if not isinstance(blocks, list):
        return None
    parts = [
        block.get("text", "")
        for block in blocks
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    joined = "".join(parts)
    return joined if joined.strip() else None


def _extract_gemini_text(response_payload: Any) -> str | None:
    if not isinstance(response_payload, dict):
        return None
    candidates = response_payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return None
    first = candidates[0]
    if not isinstance(first, dict):
        return None
    content = first.get("content")
    if not isinstance(content, dict):
        return None
    parts = content.get("parts")
    if not isinstance(parts, list):
        return None
    texts = [
        part.get("text", "")
        for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    ]
    joined = "".join(texts)
    return joined if joined.strip() else None


_ANTHROPIC_THINKING_BUDGETS: dict[str, int] = {
    "minimal": 1024,
    "low": 2048,
    "medium": 8192,
    "high": 16384,
    "max": 32768,
    "xhigh": 32768,
}

_GEMINI_THINKING_BUDGETS: dict[str, int] = {
    "minimal": 512,
    "low": 1024,
    "medium": 8192,
    "high": 24576,
    "max": 24576,
    "xhigh": 24576,
}

_THINKING_PAYLOAD_KEYS = frozenset(
    {"thinking", "reasoning_effort", "enable_thinking", "thinking_budget", "think"}
)
_THINKING_ERROR_HINTS = (
    "thinking",
    "reasoning_effort",
    "enable_thinking",
    "thinkingconfig",
    "thinking_budget",
    "budget_tokens",
    "思考",
)


def _parse_thinking_budget(lowered: str) -> int | None:
    if lowered.startswith("budget:"):
        raw = lowered.split(":", 1)[1].strip()
        if raw.isdigit():
            return int(raw)
        return None
    if lowered.isdigit():
        return int(lowered)
    return None


def _apply_thinking_effort(
    payload: dict[str, Any],
    *,
    api_format: ApiFormat,
    provider: str,
    thinking_effort: str,
) -> None:
    effort = thinking_effort.strip()
    lowered = effort.lower()
    if not effort or lowered == "auto":
        return
    budget_tokens = _parse_thinking_budget(lowered)
    is_off = lowered in {"off", "disabled", "none", "false"}
    is_on = lowered in {"on", "enabled", "true"}

    if api_format == API_FORMAT_OPENAI_COMPATIBLE:
        if provider == "glm":
            if is_off or budget_tokens == 0:
                payload["thinking"] = {"type": "disabled"}
            elif is_on:
                payload["thinking"] = {"type": "enabled"}
            elif budget_tokens is not None:
                payload["thinking"] = {"type": "enabled"}
                payload["thinking_budget"] = budget_tokens
            elif lowered in {"minimal", "low", "medium", "high", "max", "xhigh"}:
                payload["thinking"] = {"type": "enabled"}
                payload["reasoning_effort"] = lowered
            else:
                payload["reasoning_effort"] = effort
            return
        if provider in {"deepseek", "volcengine"}:
            if is_off or budget_tokens == 0:
                payload["thinking"] = {"type": "disabled"}
            elif is_on:
                payload["thinking"] = {"type": "enabled"}
            else:
                payload["thinking"] = {"type": "enabled"}
                payload["reasoning_effort"] = effort
            return
        if provider == "kimi":
            if is_off or budget_tokens == 0:
                payload["thinking"] = {"type": "disabled"}
            elif is_on:
                payload["thinking"] = {"type": "enabled"}
            else:
                payload["thinking"] = {"type": "enabled", "effort": effort}
            return
        if provider in {"qwen", "siliconflow"}:
            if is_off or budget_tokens == 0:
                payload["enable_thinking"] = False
            elif is_on:
                payload["enable_thinking"] = True
            elif budget_tokens is not None:
                payload["enable_thinking"] = True
                payload["thinking_budget"] = budget_tokens
            else:
                payload["enable_thinking"] = True
                payload["reasoning_effort"] = effort
            return
        if provider == "ollama":
            if is_off or budget_tokens == 0:
                payload["think"] = False
            elif is_on:
                payload["think"] = True
            else:
                payload["reasoning_effort"] = effort
            return
        if lowered in {"off", "disabled", "false"} or budget_tokens == 0:
            payload["reasoning_effort"] = "none"
        elif is_on:
            payload["reasoning_effort"] = "medium"
        elif budget_tokens is not None:
            payload["thinking_budget"] = budget_tokens
        else:
            payload["reasoning_effort"] = effort
        return

    if api_format == API_FORMAT_ANTHROPIC:
        if is_off or budget_tokens == 0:
            payload["thinking"] = {"type": "disabled"}
            return
        if is_on:
            budget = 4096
        elif lowered in _ANTHROPIC_THINKING_BUDGETS:
            budget = _ANTHROPIC_THINKING_BUDGETS[lowered]
        elif budget_tokens is not None:
            budget = max(1024, budget_tokens)
        else:
            budget = 4096
        payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
        current_max = int(payload.get("max_tokens") or 4096)
        if current_max <= budget:
            payload["max_tokens"] = budget + 2048
        return

    if api_format == API_FORMAT_GEMINI:
        gen_cfg = payload.setdefault("generationConfig", {})
        if is_off or budget_tokens == 0:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        elif is_on:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": -1}
        elif lowered in _GEMINI_THINKING_BUDGETS:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": _GEMINI_THINKING_BUDGETS[lowered]}
        elif budget_tokens is not None:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": budget_tokens}
        else:
            gen_cfg["thinkingConfig"] = {"thinkingLevel": effort}


def _has_thinking_fields(payload: dict[str, Any]) -> bool:
    if any(key in payload for key in _THINKING_PAYLOAD_KEYS):
        return True
    gen_cfg = payload.get("generationConfig")
    return isinstance(gen_cfg, dict) and "thinkingConfig" in gen_cfg


def _strip_thinking_fields(payload: dict[str, Any]) -> dict[str, Any]:
    cleaned = {k: v for k, v in payload.items() if k not in _THINKING_PAYLOAD_KEYS}
    gen_cfg = cleaned.get("generationConfig")
    if isinstance(gen_cfg, dict) and "thinkingConfig" in gen_cfg:
        next_gen_cfg = {k: v for k, v in gen_cfg.items() if k != "thinkingConfig"}
        if next_gen_cfg:
            cleaned["generationConfig"] = next_gen_cfg
        else:
            cleaned.pop("generationConfig", None)
    return cleaned


def _build_request(
    *,
    api_key: str,
    model: str,
    api_base: str,
    provider: str,
    api_format: ApiFormat,
    system_content: str,
    user_content: str,
    client_request_id: str,
    max_tokens: int | None,
    json_mode: bool,
    thinking_enabled: bool | None,
    reasoning_effort: str | None,
    thinking_effort: str | None,
    extra_body: dict[str, Any] | None,
) -> tuple[str, dict[str, Any], dict[str, str]]:
    endpoint = resolve_chat_endpoint(
        api_base=api_base,
        api_format=api_format,
        provider=provider,
        model=model,
    )
    normalized_provider = provider.strip().lower()
    if api_format == API_FORMAT_OPENAI_COMPATIBLE:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_content},
                {"role": "user", "content": user_content},
            ],
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if thinking_effort is not None:
            _apply_thinking_effort(
                payload,
                api_format=api_format,
                provider=normalized_provider,
                thinking_effort=thinking_effort,
            )
        elif normalized_provider in {"glm", "deepseek"} and thinking_enabled is not None:
            payload["thinking"] = {"type": "enabled" if thinking_enabled else "disabled"}
            if thinking_enabled and reasoning_effort:
                payload["reasoning_effort"] = reasoning_effort
        if extra_body:
            payload.update(extra_body)
        headers = {
            "Content-Type": "application/json",
            "X-Client-Request-Id": client_request_id,
        }
        if not (normalized_provider == "ollama" and api_key == LOCAL_PLACEHOLDER_API_KEY):
            headers["Authorization"] = f"Bearer {api_key}"
        return endpoint, payload, headers

    if api_format == API_FORMAT_ANTHROPIC:
        payload = {
            "model": model,
            "max_tokens": max_tokens or 4096,
            "system": system_content,
            "messages": [{"role": "user", "content": user_content}],
        }
        if thinking_effort is not None:
            _apply_thinking_effort(
                payload,
                api_format=api_format,
                provider=normalized_provider,
                thinking_effort=thinking_effort,
            )
        headers = {
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_API_VERSION,
            "Content-Type": "application/json",
            "X-Client-Request-Id": client_request_id,
        }
        return endpoint, payload, headers

    if api_format == API_FORMAT_GEMINI:
        generation_config: dict[str, Any] = {}
        if json_mode:
            generation_config["responseMimeType"] = "application/json"
        if max_tokens is not None:
            generation_config["maxOutputTokens"] = max_tokens
        payload = {
            "systemInstruction": {"parts": [{"text": system_content}]},
            "contents": [{"role": "user", "parts": [{"text": user_content}]}],
        }
        if generation_config:
            payload["generationConfig"] = generation_config
        if thinking_effort is not None:
            _apply_thinking_effort(
                payload,
                api_format=api_format,
                provider=normalized_provider,
                thinking_effort=thinking_effort,
            )
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "X-Client-Request-Id": client_request_id,
        }
        return endpoint, payload, headers

    raise ValueError(f"Unsupported API format: {api_format}")


def _send_http_json(
    endpoint: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    *,
    timeout_seconds: int,
    client_request_id: str,
) -> tuple[Any, str | None]:
    http_request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(http_request, timeout=timeout_seconds) as response:
            response_payload = json.load(response)
            response_headers = getattr(response, "headers", None)
            header_request_id = (
                response_headers.get("x-request-id") or response_headers.get("request-id")
                if response_headers is not None
                else None
            )
            return response_payload, sanitize_provider_identifier(header_request_id, limit=255)
    except urllib.error.HTTPError as error:
        diagnostic = read_provider_http_error(error, client_request_id)
        raise ChatTransportError(
            f"HTTP {error.code}",
            kind="http",
            diagnostic=diagnostic,
            http_error=error,
            client_request_id=client_request_id,
            retryable=error.code == 429 or error.code >= 500,
            error_code=diagnostic.error_code,
        ) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise ChatTransportError(
            type(error).__name__,
            kind="timeout" if isinstance(error, TimeoutError) else "network",
            client_request_id=client_request_id,
            retryable=True,
            error_code=type(error).__name__,
        ) from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ChatTransportError(
            "invalid_json",
            kind="invalid_json",
            client_request_id=client_request_id,
            retryable=False,
            error_code="invalid_json",
        ) from error


def call_structured_chat(
    *,
    api_key: str,
    model: str,
    api_base: str,
    provider: str,
    api_format: str | None = None,
    system_content: str,
    user_content: str,
    timeout_seconds: int = 60,
    max_tokens: int | None = None,
    json_mode: bool = True,
    thinking_enabled: bool | None = False,
    reasoning_effort: str | None = None,
    thinking_effort: str | None = None,
    extra_body: dict[str, Any] | None = None,
) -> ChatCompletionResponse:
    """Execute one structured-output chat request across OpenAI-compatible, Anthropic, or Gemini."""

    resolved_format = normalize_api_format(api_format, provider=provider)
    normalized_provider = provider.strip().lower()
    client_request_id = str(uuid.uuid4())
    endpoint, payload, headers = _build_request(
        api_key=api_key,
        model=model,
        api_base=api_base,
        provider=normalized_provider,
        api_format=resolved_format,
        system_content=system_content,
        user_content=user_content,
        client_request_id=client_request_id,
        max_tokens=max_tokens,
        json_mode=json_mode,
        thinking_enabled=thinking_enabled,
        reasoning_effort=reasoning_effort,
        thinking_effort=thinking_effort,
        extra_body=extra_body,
    )
    started = time.monotonic()
    current_payload = payload
    for _attempt in range(3):
        try:
            response_payload, provider_request_id = _send_http_json(
                endpoint,
                current_payload,
                headers,
                timeout_seconds=timeout_seconds,
                client_request_id=client_request_id,
            )
            break
        except ChatTransportError as error:
            if (
                error.kind != "http"
                or error.diagnostic is None
                or error.diagnostic.status_code != 400
            ):
                raise
            err_msg = (error.diagnostic.provider_message or "").lower()
            # Graceful fallback 1: models that forbid disabling/configuring thinking (e.g. GLM).
            if _has_thinking_fields(current_payload) and any(
                hint in err_msg for hint in _THINKING_ERROR_HINTS
            ):
                current_payload = _strip_thinking_fields(current_payload)
                continue
            # Graceful fallback 2: gateways that reject response_format={"type":"json_object"}.
            if (
                resolved_format == API_FORMAT_OPENAI_COMPATIBLE
                and normalized_provider not in {"glm", "deepseek"}
                and "response_format" in current_payload
                and "response_format" in err_msg
            ):
                current_payload = {
                    k: v for k, v in current_payload.items() if k != "response_format"
                }
                continue
            raise
    else:  # pragma: no cover
        raise RuntimeError("Unreachable structured chat retry loop exit.")

    latency_ms = round((time.monotonic() - started) * 1000)
    if resolved_format == API_FORMAT_OPENAI_COMPATIBLE:
        text = _extract_openai_text(response_payload)
        usage = response_payload.get("usage", {}) if isinstance(response_payload, dict) else {}
        input_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        output_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
        total_tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
        body_request_id = response_payload.get("id") if isinstance(response_payload, dict) else None
    elif resolved_format == API_FORMAT_ANTHROPIC:
        text = _extract_anthropic_text(response_payload)
        usage = response_payload.get("usage", {}) if isinstance(response_payload, dict) else {}
        input_tokens = usage.get("input_tokens") if isinstance(usage, dict) else None
        output_tokens = usage.get("output_tokens") if isinstance(usage, dict) else None
        total_tokens = (
            input_tokens + output_tokens
            if isinstance(input_tokens, int) and isinstance(output_tokens, int)
            else None
        )
        body_request_id = response_payload.get("id") if isinstance(response_payload, dict) else None
    else:
        text = _extract_gemini_text(response_payload)
        usage = (
            response_payload.get("usageMetadata", {}) if isinstance(response_payload, dict) else {}
        )
        input_tokens = usage.get("promptTokenCount") if isinstance(usage, dict) else None
        output_tokens = usage.get("candidatesTokenCount") if isinstance(usage, dict) else None
        total_tokens = usage.get("totalTokenCount") if isinstance(usage, dict) else None
        body_request_id = (
            response_payload.get("responseId") if isinstance(response_payload, dict) else None
        )

    return ChatCompletionResponse(
        text=text or "",
        input_tokens=input_tokens if isinstance(input_tokens, int) else None,
        output_tokens=output_tokens if isinstance(output_tokens, int) else None,
        total_tokens=total_tokens if isinstance(total_tokens, int) else None,
        latency_ms=latency_ms,
        provider_request_id=(
            provider_request_id
            or sanitize_provider_identifier(body_request_id, limit=255)
            or client_request_id
        ),
    )


def test_chat_connection(
    *,
    api_key: str,
    model: str,
    api_base: str,
    provider: str,
    api_format: str | None = None,
    thinking_effort: str | None = None,
    timeout_seconds: int = 15,
) -> ChatCompletionResponse:
    """Run a tiny, bounded connectivity probe against a configured LLM provider."""

    return call_structured_chat(
        api_key=api_key,
        model=model,
        api_base=api_base,
        provider=provider,
        api_format=api_format,
        system_content='Respond with a single JSON object: {"ok": true}.',
        user_content="ping",
        timeout_seconds=timeout_seconds,
        max_tokens=32,
        json_mode=True,
        thinking_enabled=None,
        thinking_effort=thinking_effort,
    )


_MAX_MODEL_LIST_BYTES = 2_000_000
_NON_CHAT_MODEL_MARKERS: tuple[str, ...] = (
    "whisper",
    "tts-",
    "dall-e",
    "gpt-image",
    "text-embedding",
    "embedding",
    "rerank",
    "moderation",
    "babbage",
    "davinci",
    "curie",
    "realtime",
    "transcribe",
    "sora",
    "veo",
    "imagen",
    "cogview",
    "cogvideo",
    "wanx",
    "paraformer",
    "cosyvoice",
    "speech",
)


@dataclass(frozen=True, slots=True)
class DiscoveredModel:
    id: str
    label: str | None = None
    owned_by: str | None = None


@dataclass(frozen=True, slots=True)
class ModelDiscoveryResponse:
    models: tuple[DiscoveredModel, ...]
    endpoint: str
    latency_ms: int


def resolve_models_endpoint(
    *,
    api_base: str,
    api_format: ApiFormat,
    provider: str,
) -> str:
    base = api_base.strip().rstrip("/")
    if not base:
        if provider.strip().lower() == "glm" and api_format == API_FORMAT_OPENAI_COMPATIBLE:
            base = DEFAULT_GLM_API_BASE
        else:
            raise ValueError(f"Provider '{provider}' requires an explicit API base.")
    if api_format == API_FORMAT_OPENAI_COMPATIBLE:
        for suffix in ("/chat/completions", "/responses"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        return base if base.endswith("/models") else f"{base}/models"
    if api_format == API_FORMAT_ANTHROPIC:
        if base.endswith("/messages"):
            base = base[: -len("/messages")]
        if base.endswith("/models"):
            return f"{base}?limit=100"
        if base.endswith("/v1"):
            return f"{base}/models?limit=100"
        return f"{base}/v1/models?limit=100"
    if api_format == API_FORMAT_GEMINI:
        models_idx = base.find("/models/")
        if models_idx >= 0:
            base = base[:models_idx]
        if base.endswith("/models"):
            return f"{base}?pageSize=100"
        return f"{base}/models?pageSize=100"
    raise ValueError(f"Unsupported API format: {api_format}")


def _send_http_get_json(
    endpoint: str,
    headers: dict[str, str],
    *,
    timeout_seconds: int,
    client_request_id: str,
) -> Any:
    http_request = urllib.request.Request(
        endpoint,
        headers=headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(http_request, timeout=timeout_seconds) as response:
            raw = response.read(_MAX_MODEL_LIST_BYTES)
            return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as error:
        diagnostic = read_provider_http_error(error, client_request_id)
        raise ChatTransportError(
            f"HTTP {error.code}",
            kind="http",
            diagnostic=diagnostic,
            http_error=error,
            client_request_id=client_request_id,
            retryable=error.code == 429 or error.code >= 500,
            error_code=diagnostic.error_code,
        ) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise ChatTransportError(
            type(error).__name__,
            kind="timeout" if isinstance(error, TimeoutError) else "network",
            client_request_id=client_request_id,
            retryable=True,
            error_code=type(error).__name__,
        ) from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ChatTransportError(
            "invalid_json",
            kind="invalid_json",
            client_request_id=client_request_id,
            retryable=False,
            error_code="invalid_json",
        ) from error


def _is_non_chat_model(model_id: str) -> bool:
    lowered = model_id.lower()
    return any(marker in lowered for marker in _NON_CHAT_MODEL_MARKERS)


def _extract_discovered_models(
    payload: Any,
    *,
    api_format: ApiFormat,
    provider: str,
) -> tuple[DiscoveredModel, ...]:
    candidates: list[DiscoveredModel] = []
    seen: set[str] = set()

    def add(model_id: object, label: object = None, owned_by: object = None) -> None:
        if not isinstance(model_id, str):
            return
        clean_id = model_id.strip()
        if not clean_id or len(clean_id) > 128 or clean_id in seen:
            return
        seen.add(clean_id)
        clean_label = (
            label.strip()[:120]
            if isinstance(label, str) and label.strip() and label.strip() != clean_id
            else None
        )
        clean_owner = (
            owned_by.strip()[:64] if isinstance(owned_by, str) and owned_by.strip() else None
        )
        candidates.append(DiscoveredModel(id=clean_id, label=clean_label, owned_by=clean_owner))

    if api_format == API_FORMAT_GEMINI:
        raw_items = payload.get("models") if isinstance(payload, dict) else None
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                methods = item.get("supportedGenerationMethods")
                if isinstance(methods, list) and methods and "generateContent" not in methods:
                    continue
                raw_name = item.get("name")
                if isinstance(raw_name, str) and raw_name.startswith("models/"):
                    raw_name = raw_name[len("models/") :]
                add(raw_name, label=item.get("displayName"), owned_by="google")
    elif api_format == API_FORMAT_ANTHROPIC:
        raw_items = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                add(item.get("id"), label=item.get("display_name"), owned_by="anthropic")
    else:
        raw_items: Any = None
        if isinstance(payload, dict):
            raw_items = payload.get("data")
            if not isinstance(raw_items, list):
                raw_items = payload.get("models")
        elif isinstance(payload, list):
            raw_items = payload
        if isinstance(raw_items, list):
            for item in raw_items:
                if isinstance(item, str):
                    add(item)
                elif isinstance(item, dict):
                    raw_id = item.get("id") or item.get("name") or item.get("model")
                    raw_label = item.get("display_name") or item.get("name")
                    raw_owner = item.get("owned_by") or item.get("provider")
                    add(raw_id, label=raw_label, owned_by=raw_owner)

    if api_format == API_FORMAT_OPENAI_COMPATIBLE and candidates:
        filtered = [item for item in candidates if not _is_non_chat_model(item.id)]
        if filtered:
            candidates = filtered

    preset = PROVIDER_PRESET_MAP.get(provider.strip().lower())
    suggested_rank = (
        {model_name: idx for idx, model_name in enumerate(preset.suggested_models)}
        if preset is not None
        else {}
    )
    candidates.sort(
        key=lambda item: (
            0 if item.id in suggested_rank else 1,
            suggested_rank.get(item.id, 0),
            item.id.lower(),
        )
    )
    return tuple(candidates)


def discover_provider_models(
    *,
    api_key: str,
    api_base: str,
    provider: str,
    api_format: str | None = None,
    timeout_seconds: int = 15,
) -> ModelDiscoveryResponse:
    """Query a provider's model listing endpoint across OpenAI, Anthropic, or Gemini protocols."""

    resolved_format = normalize_api_format(api_format, provider=provider)
    normalized_provider = provider.strip().lower()
    client_request_id = str(uuid.uuid4())
    endpoint = resolve_models_endpoint(
        api_base=api_base,
        api_format=resolved_format,
        provider=normalized_provider,
    )
    headers: dict[str, str] = {
        "Accept": "application/json",
        "X-Client-Request-Id": client_request_id,
    }
    if resolved_format == API_FORMAT_OPENAI_COMPATIBLE:
        if api_key.strip() and not (
            normalized_provider == "ollama" and api_key.strip() == LOCAL_PLACEHOLDER_API_KEY
        ):
            headers["Authorization"] = f"Bearer {api_key.strip()}"
    elif resolved_format == API_FORMAT_ANTHROPIC:
        headers["x-api-key"] = api_key.strip()
        headers["anthropic-version"] = ANTHROPIC_API_VERSION
    elif resolved_format == API_FORMAT_GEMINI:
        headers["x-goog-api-key"] = api_key.strip()

    started = time.monotonic()
    try:
        payload = _send_http_get_json(
            endpoint,
            headers,
            timeout_seconds=timeout_seconds,
            client_request_id=client_request_id,
        )
        models = _extract_discovered_models(
            payload,
            api_format=resolved_format,
            provider=normalized_provider,
        )
    except ChatTransportError:
        if normalized_provider == "ollama" and resolved_format == API_FORMAT_OPENAI_COMPATIBLE:
            parsed = urllib.parse.urlsplit(api_base.strip())
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                tags_endpoint = f"{parsed.scheme}://{parsed.netloc}/api/tags"
                payload = _send_http_get_json(
                    tags_endpoint,
                    headers,
                    timeout_seconds=timeout_seconds,
                    client_request_id=client_request_id,
                )
                models = _extract_discovered_models(
                    payload,
                    api_format=resolved_format,
                    provider=normalized_provider,
                )
                latency_ms = round((time.monotonic() - started) * 1000)
                return ModelDiscoveryResponse(
                    models=models,
                    endpoint=tags_endpoint,
                    latency_ms=latency_ms,
                )
        raise

    latency_ms = round((time.monotonic() - started) * 1000)
    return ModelDiscoveryResponse(
        models=models,
        endpoint=endpoint,
        latency_ms=latency_ms,
    )
