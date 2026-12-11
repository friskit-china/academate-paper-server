from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from email.message import Message
from typing import Any

from app.domain.llm_providers import API_FORMAT_OPENAI_COMPATIBLE, normalize_api_format
from app.domain.tasks import redact_task_error_message
from app.domain.translation import (
    TranslationEntity,
    TranslationRequest,
    TranslationResult,
    TranslationUnit,
    TranslationUsage,
    Translator,
)
from app.infrastructure.llm.chat_client import (
    ChatTransportError,
    call_structured_chat,
    decode_structured_json,
    resolve_chat_endpoint,
)
from app.infrastructure.llm.provider_http import (
    ProviderHTTPDiagnostic,
    classify_provider_http_error,
    provider_http_error_message,
    sanitize_provider_identifier,
)

DEFAULT_TRANSLATION_SYSTEM_PROMPT = (
    "Translate academic paper text into fluent Simplified Chinese. Preserve technical terms when "
    "a forced Chinese rendering would reduce precision. Identify named methods, models, datasets, "
    "metrics, algorithms, acronyms, and important technical terms. For every identified entity, "
    "return the exact Chinese substring used in translated_text as translated_term and the exact "
    "contiguous, case-sensitive English substring from source_text that directly and exclusively "
    "produced that Chinese term as source_term. Return each unique entity mapping at most once "
    "per unit. Never infer, broaden, combine non-contiguous "
    "words, or associate a nearby but different source phrase. Omit any uncertain entity. Do not "
    "return "
    "an entity when "
    "translated_term and source_term are the same text. Reorganize long sentences for "
    "native Chinese readability without adding, removing, explaining, or changing claims. Preserve "
    "every token shaped like ⟦MATH_n⟧ or ⟦REF_n⟧ exactly: never remove, duplicate, translate, "
    "reformat, "
    "surround, or move one. Return only the requested JSON object."
)

SEGMENTED_TRANSLATION_CONTRACT = (
    "The response contract below supersedes any earlier instruction to echo math or reference "
    "placeholders. Translate only source segments with type=text and return their exact "
    "segment_key values. Never include math/reference segments or placeholders in translated "
    "text; the server restores them from canonical data."
)

_GUARDED_PLACEHOLDER_PATTERN = re.compile(r"⟦(?:MATH|REF)_\d+⟧")


class TranslationProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        error_type: str,
        error_code: str | None = None,
        retryable: bool = False,
        retry_after_seconds: int | None = None,
        provider_request_id: str | None = None,
    ) -> None:
        super().__init__(redact_task_error_message(message))
        self.error_type = sanitize_provider_identifier(error_type, limit=64) or "PROVIDER_ERROR"
        self.error_code = sanitize_provider_identifier(error_code, limit=128)
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.provider_request_id = sanitize_provider_identifier(
            provider_request_id,
            limit=255,
        )


def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "translations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "unit_key": {"type": "string"},
                        "translated_segments": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "segment_key": {"type": "string"},
                                    "translated_text": {"type": "string"},
                                },
                                "required": ["segment_key", "translated_text"],
                                "additionalProperties": False,
                            },
                        },
                        "entities": {
                            "type": "array",
                            "maxItems": 64,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "translated_term": {
                                        "type": "string",
                                        "description": (
                                            "Exact contiguous substring in translated_text."
                                        ),
                                    },
                                    "source_term": {
                                        "type": "string",
                                        "description": (
                                            "Exact case-sensitive contiguous substring in "
                                            "source_text that directly corresponds to "
                                            "translated_term; omit the entity if uncertain."
                                        ),
                                    },
                                },
                                "required": ["translated_term", "source_term"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["unit_key", "translated_segments", "entities"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["translations"],
        "additionalProperties": False,
    }


def _guarded_source_segments(unit: TranslationUnit) -> list[dict[str, str]]:
    guarded: dict[str, dict[str, str]] = {}
    for index, latex in enumerate(unit.math):
        placeholder = f"⟦MATH_{index}⟧"
        guarded[placeholder] = {
            "type": "math",
            "placeholder": placeholder,
            "latex": latex,
        }
    for index, reference in enumerate(unit.references):
        placeholder = f"⟦REF_{index}⟧"
        guarded[placeholder] = {
            "type": "reference",
            "placeholder": placeholder,
            "display_text": str(reference.get("text", "")),
        }

    segments: list[dict[str, str]] = []
    cursor = 0
    text_index = 0
    while cursor < len(unit.text):
        next_match = min(
            (
                (position, placeholder)
                for placeholder in guarded
                if (position := unit.text.find(placeholder, cursor)) >= 0
            ),
            default=None,
        )
        end = next_match[0] if next_match is not None else len(unit.text)
        if end > cursor:
            segments.append(
                {
                    "type": "text",
                    "segment_key": f"TEXT_{text_index}",
                    "source_text": unit.text[cursor:end],
                }
            )
            text_index += 1
        if next_match is None:
            break
        position, placeholder = next_match
        segments.append(guarded[placeholder])
        cursor = position + len(placeholder)
    if not segments:
        segments.append({"type": "text", "segment_key": "TEXT_0", "source_text": ""})
    return segments


def _prompt(request: TranslationRequest) -> str:
    return json.dumps(
        {
            "target_language": request.target_language,
            "paper_title": request.paper_title[:1000],
            "section_title": (request.section_title or "")[:500],
            "previous_context": (request.previous_context or "")[:2000],
            "next_context": (request.next_context or "")[:2000],
            "contract_constraints": [
                "Translate only source_segments whose type is text. Return one translated_segments "
                "entry for every text segment, preserving each segment_key exactly. Do not return, "
                "copy, translate, or synthesize math or reference segments; the server restores "
                "them deterministically.",
                "Do not include an entity when translated_term and source_term normalize to the "
                "same surface text.",
                "For every entity, source_term must be the exact case-sensitive contiguous source "
                "phrase that semantically and exclusively produced translated_term. Never combine "
                "non-contiguous words or select a nearby phrase; omit uncertain mappings.",
                "Within each unit, return each unique translated_term/source_term mapping at most "
                "once, even when the term occurs multiple times.",
                "Do not merge, omit, duplicate, or reorder text segments.",
            ],
            "units": [
                {
                    "unit_key": unit.key,
                    "source_segments": _guarded_source_segments(unit),
                }
                for unit in request.units
            ],
        },
        ensure_ascii=False,
    )


def _parse_translations(
    payload: object, request: TranslationRequest
) -> tuple[dict[str, str], dict[str, tuple[TranslationEntity, ...]]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("translations"), list):
        raise TranslationProviderError(
            "Translation provider returned an invalid response shape.",
            error_type="INVALID_RESPONSE",
            error_code="invalid_schema",
        )
    translations: dict[str, str] = {}
    entities: dict[str, tuple[TranslationEntity, ...]] = {}
    for item in payload["translations"]:
        if not isinstance(item, dict):
            raise TranslationProviderError(
                "Translation provider returned an invalid unit.",
                error_type="INVALID_RESPONSE",
                error_code="invalid_unit",
            )
        key = item.get("unit_key")
        translated_segments = item.get("translated_segments")
        entity_items = item.get("entities")
        if (
            not isinstance(key, str)
            or not isinstance(translated_segments, list)
            or key in translations
        ):
            raise TranslationProviderError(
                "Translation provider returned duplicate or invalid unit fields.",
                error_type="INVALID_RESPONSE",
                error_code="invalid_unit",
                retryable=True,
            )
        unit = next((candidate for candidate in request.units if candidate.key == key), None)
        if unit is None:
            raise TranslationProviderError(
                "Translation provider returned an unexpected unit key.",
                error_type="INVALID_RESPONSE",
                error_code="unit_mismatch",
                retryable=True,
            )
        source_segments = _guarded_source_segments(unit)
        translated_by_key: dict[str, str] = {}
        for segment in translated_segments:
            if (
                not isinstance(segment, dict)
                or not isinstance(segment.get("segment_key"), str)
                or not isinstance(segment.get("translated_text"), str)
                or segment["segment_key"] in translated_by_key
            ):
                raise TranslationProviderError(
                    "Translation provider returned an invalid translated text segment.",
                    error_type="INVALID_RESPONSE",
                    error_code="invalid_segment",
                    retryable=True,
                )
            if _GUARDED_PLACEHOLDER_PATTERN.search(segment["translated_text"]):
                raise TranslationProviderError(
                    "Translation provider inserted a server-owned placeholder into a text segment.",
                    error_type="INVALID_RESPONSE",
                    error_code="guarded_placeholder_in_text_segment",
                    retryable=True,
                )
            translated_by_key[segment["segment_key"]] = segment["translated_text"]
        expected_segment_keys = {
            segment["segment_key"] for segment in source_segments if segment["type"] == "text"
        }
        if set(translated_by_key) != expected_segment_keys:
            raise TranslationProviderError(
                "Translation provider did not return the requested text segment keys.",
                error_type="INVALID_RESPONSE",
                error_code="segment_mismatch",
                retryable=True,
            )
        translations[key] = "".join(
            translated_by_key[segment["segment_key"]]
            if segment["type"] == "text"
            else segment["placeholder"]
            for segment in source_segments
        )
        parsed_entities: list[TranslationEntity] = []
        for entity in entity_items if isinstance(entity_items, list) else []:
            if (
                not isinstance(entity, dict)
                or not isinstance(entity.get("translated_term"), str)
                or not isinstance(entity.get("source_term"), str)
            ):
                parsed_entities.append(TranslationEntity(translated_term="", source_term=""))
                continue
            parsed_entities.append(
                TranslationEntity(
                    translated_term=entity["translated_term"],
                    source_term=entity["source_term"],
                )
            )
        entities[key] = tuple(parsed_entities)
    expected = {unit.key for unit in request.units}
    if set(translations) != expected:
        raise TranslationProviderError(
            "Translation provider did not return the requested unit keys.",
            error_type="INVALID_RESPONSE",
            error_code="unit_mismatch",
            retryable=True,
        )
    return translations, entities


def _retry_after(headers: Message | None) -> int | None:
    if headers is None:
        return None
    value = headers.get("retry-after")
    try:
        return min(300, max(0, int(value))) if value is not None else None
    except ValueError:
        return None


def _http_error(
    diagnostic: ProviderHTTPDiagnostic,
    headers: Message | None,
) -> TranslationProviderError:
    error_type, retryable = classify_provider_http_error(diagnostic)
    return TranslationProviderError(
        provider_http_error_message("Translation", diagnostic),
        error_type=error_type,
        error_code=diagnostic.error_code,
        retryable=retryable,
        retry_after_seconds=_retry_after(headers) if retryable else None,
        provider_request_id=diagnostic.request_id,
    )


@dataclass(frozen=True, slots=True)
class GLMChatTranslator:
    api_key: str = field(repr=False)
    model: str
    api_base: str = ""
    timeout_seconds: int = 60
    provider: str = "glm"
    api_format: str = API_FORMAT_OPENAI_COMPATIBLE
    thinking_effort: str | None = None

    def _endpoint(self) -> str:
        resolved_format = normalize_api_format(self.api_format, provider=self.provider)
        return resolve_chat_endpoint(
            api_base=self.api_base,
            api_format=resolved_format,
            provider=self.provider,
            model=self.model,
        )

    def translate(self, request: TranslationRequest, *, system_prompt: str) -> TranslationResult:
        system_content = (
            f"{system_prompt}\n{SEGMENTED_TRANSLATION_CONTRACT}\nJSON schema:\n"
            f"{json.dumps(_schema(), ensure_ascii=False)}"
        )
        try:
            response = call_structured_chat(
                api_key=self.api_key,
                model=self.model,
                api_base=self.api_base,
                provider=self.provider,
                api_format=self.api_format,
                system_content=system_content,
                user_content=_prompt(request),
                timeout_seconds=self.timeout_seconds,
                json_mode=True,
                thinking_enabled=False,
                thinking_effort=self.thinking_effort,
            )
        except ChatTransportError as error:
            if error.kind == "http" and error.diagnostic is not None:
                headers = error.http_error.headers if error.http_error is not None else None
                raise _http_error(error.diagnostic, headers) from error
            if error.kind in {"timeout", "network"}:
                err_code = error.error_code or "NetworkError"
                raise TranslationProviderError(
                    f"Translation provider network request failed: {err_code}",
                    error_type="TIMEOUT" if error.kind == "timeout" else "NETWORK",
                    error_code=error.error_code or "NetworkError",
                    retryable=True,
                ) from error
            raise TranslationProviderError(
                "Translation provider returned invalid JSON.",
                error_type="INVALID_RESPONSE",
                error_code="invalid_json",
            ) from error
        if not response.text.strip():
            raise TranslationProviderError(
                "Translation provider returned no structured output.",
                error_type="CONTENT_REJECTED",
                error_code="no_output",
            )
        structured = decode_structured_json(response.text)
        if structured is None:
            raise TranslationProviderError(
                "Translation provider returned invalid structured output.",
                error_type="INVALID_RESPONSE",
                error_code="invalid_output_json",
            )
        usage = TranslationUsage(
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )
        translations, entities = _parse_translations(structured, request)
        return TranslationResult(
            translations=translations,
            entities=entities,
            usage=usage,
            latency_ms=response.latency_ms,
            provider_request_id=response.provider_request_id,
        )


@dataclass(frozen=True, slots=True)
class FakeTranslator:
    model: str = "fake-translation-v1"
    provider: str = "fake"

    def translate(self, request: TranslationRequest, *, system_prompt: str) -> TranslationResult:
        del system_prompt
        return TranslationResult(
            translations={unit.key: f"译：{unit.text}" for unit in request.units},
            entities={unit.key: () for unit in request.units},
            usage=TranslationUsage(
                input_tokens=len(request.units), output_tokens=len(request.units)
            ),
            latency_ms=1,
            provider_request_id="fake-request",
        )


def build_translator(
    *,
    api_key: str,
    model: str,
    api_base: str,
    provider: str,
    timeout_seconds: int = 60,
    api_format: str | None = None,
    thinking_effort: str | None = None,
) -> Translator:
    normalized = provider.strip().lower()
    try:
        resolved_format = normalize_api_format(
            api_format,
            provider=normalized,
            strict_provider=(api_format is None),
        )
    except ValueError as error:
        raise ValueError(f"Unsupported translation provider: {provider}") from error
    if normalized != "glm" and not api_base.strip():
        raise ValueError(f"{normalized} requires an explicit API base.")
    return GLMChatTranslator(
        api_key=api_key,
        model=model,
        api_base=api_base,
        timeout_seconds=timeout_seconds,
        provider=normalized,
        api_format=resolved_format,
        thinking_effort=thinking_effort,
    )
