from __future__ import annotations

import json
from dataclasses import dataclass, field
from email.message import Message
from typing import Any

from app.domain.llm_providers import API_FORMAT_OPENAI_COMPATIBLE, normalize_api_format
from app.domain.qa import (
    QACitation,
    QARequest,
    QAResult,
    QAUsage,
    QuestionAnswerer,
    qa_user_payload,
)
from app.domain.tasks import redact_task_error_message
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


class QAProviderError(RuntimeError):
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
            "answer": {"type": "string"},
            "citations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "block_id": {"type": "string"},
                        "target": {"type": "string", "enum": ["SOURCE", "TRANSLATION"]},
                        "quote": {"type": "string"},
                        "translation_id": {"type": ["string", "null"]},
                    },
                    "required": ["block_id", "target", "quote"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["answer", "citations"],
        "additionalProperties": False,
    }


def _prompt(request: QARequest) -> str:
    return json.dumps(qa_user_payload(request), ensure_ascii=False)


def _retry_after(headers: Message | None) -> int | None:
    if headers is None:
        return None
    try:
        value = headers.get("retry-after")
        return min(300, max(0, int(value))) if value is not None else None
    except ValueError:
        return None


def _http_error(diagnostic: ProviderHTTPDiagnostic, headers: Message | None) -> QAProviderError:
    error_type, retryable = classify_provider_http_error(diagnostic)
    return QAProviderError(
        provider_http_error_message("Q&A", diagnostic),
        error_type=error_type,
        error_code=diagnostic.error_code,
        retryable=retryable,
        retry_after_seconds=_retry_after(headers) if retryable else None,
        provider_request_id=diagnostic.request_id,
    )


def _parse(payload: object) -> tuple[str, tuple[QACitation, ...]]:
    if not isinstance(payload, dict):
        raise QAProviderError(
            "Q&A provider returned an invalid response shape.",
            error_type="INVALID_RESPONSE",
            error_code="invalid_schema",
        )
    answer = payload.get("answer")
    citations = payload.get("citations")
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 40_000:
        raise QAProviderError(
            "Q&A provider returned an invalid answer.",
            error_type="INVALID_RESPONSE",
            error_code="invalid_answer",
        )
    if not isinstance(citations, list) or len(citations) > 32:
        raise QAProviderError(
            "Q&A provider returned invalid citations.",
            error_type="INVALID_RESPONSE",
            error_code="invalid_citations",
        )
    parsed: list[QACitation] = []
    for citation in citations:
        if not isinstance(citation, dict):
            raise QAProviderError(
                "Q&A provider returned an invalid citation.",
                error_type="INVALID_RESPONSE",
                error_code="invalid_citation",
            )
        block_id = citation.get("block_id")
        target = citation.get("target")
        quote = citation.get("quote")
        translation_id = citation.get("translation_id")
        if (
            not isinstance(block_id, str)
            or target not in {"SOURCE", "TRANSLATION"}
            or not isinstance(quote, str)
            or not quote.strip()
            or len(quote) > 2_000
            or (translation_id is not None and not isinstance(translation_id, str))
        ):
            raise QAProviderError(
                "Q&A provider returned an invalid citation.",
                error_type="INVALID_RESPONSE",
                error_code="invalid_citation",
            )
        parsed.append(QACitation(block_id, target, quote, translation_id))
    return answer.strip(), tuple(parsed)


@dataclass(frozen=True, slots=True)
class GLMChatQuestionAnswerer:
    api_key: str = field(repr=False)
    model: str
    api_base: str = ""
    timeout_seconds: int = 90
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

    def answer(self, request: QARequest, *, system_prompt: str) -> QAResult:
        try:
            response = call_structured_chat(
                api_key=self.api_key,
                model=self.model,
                api_base=self.api_base,
                provider=self.provider,
                api_format=self.api_format,
                system_content=f"{system_prompt}\nJSON schema:\n{json.dumps(_schema())}",
                user_content=_prompt(request),
                timeout_seconds=self.timeout_seconds,
                max_tokens=request.max_output_tokens,
                json_mode=True,
                thinking_enabled=False,
                thinking_effort=self.thinking_effort,
            )
        except ChatTransportError as error:
            if error.kind == "http" and error.diagnostic is not None:
                headers = error.http_error.headers if error.http_error is not None else None
                raise _http_error(error.diagnostic, headers) from error
            if error.kind in {"timeout", "network"}:
                raise QAProviderError(
                    f"Q&A provider network request failed: {error.error_code or 'NetworkError'}",
                    error_type="TIMEOUT" if error.kind == "timeout" else "NETWORK",
                    error_code=error.error_code or "NetworkError",
                    retryable=True,
                ) from error
            raise QAProviderError(
                "Q&A provider returned invalid JSON.",
                error_type="INVALID_RESPONSE",
                error_code="invalid_json",
            ) from error
        structured = decode_structured_json(response.text)
        if structured is None:
            raise QAProviderError(
                "Q&A provider returned no structured output.",
                error_type="INVALID_RESPONSE",
                error_code="invalid_output",
            )
        answer, citations = _parse(structured)
        return QAResult(
            answer=answer,
            citations=citations,
            usage=QAUsage(
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
            ),
            latency_ms=response.latency_ms,
            provider_request_id=response.provider_request_id,
        )


@dataclass(frozen=True, slots=True)
class FakeQuestionAnswerer:
    model: str = "fake-qa-v1"
    provider: str = "fake"

    def answer(self, request: QARequest, *, system_prompt: str) -> QAResult:
        del system_prompt
        citation = next(
            (
                QACitation(item.block_id, item.target, item.content[:160], item.translation_id)
                for item in request.context
                if item.block_id and item.target in {"SOURCE", "TRANSLATION"} and item.content
            ),
            None,
        )
        return QAResult(
            answer=f"Answer: {request.question}",
            citations=(citation,) if citation else (),
            usage=QAUsage(input_tokens=len(request.context), output_tokens=4),
            latency_ms=1,
            provider_request_id="fake-qa-request",
        )


def build_question_answerer(
    *,
    api_key: str,
    model: str,
    api_base: str,
    provider: str,
    timeout_seconds: int,
    api_format: str | None = None,
    thinking_effort: str | None = None,
) -> QuestionAnswerer:
    normalized = provider.strip().lower()
    try:
        resolved_format = normalize_api_format(
            api_format,
            provider=normalized,
            strict_provider=(api_format is None),
        )
    except ValueError as error:
        raise ValueError("Unsupported question-answering provider.") from error
    if normalized != "glm" and not api_base.strip():
        raise ValueError(f"{normalized} requires an explicit API base.")
    return GLMChatQuestionAnswerer(
        api_key,
        model,
        api_base,
        timeout_seconds,
        normalized,
        resolved_format,
        thinking_effort,
    )
