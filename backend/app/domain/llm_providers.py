from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

ApiFormat = Literal["openai_compatible", "anthropic", "gemini"]
LlmFeature = Literal["default", "translation", "qa", "paper_map", "render_repair"]

API_FORMAT_OPENAI_COMPATIBLE: ApiFormat = "openai_compatible"
API_FORMAT_ANTHROPIC: ApiFormat = "anthropic"
API_FORMAT_GEMINI: ApiFormat = "gemini"

SUPPORTED_API_FORMATS: frozenset[str] = frozenset(
    {
        API_FORMAT_OPENAI_COMPATIBLE,
        API_FORMAT_ANTHROPIC,
        API_FORMAT_GEMINI,
    }
)

LLM_FEATURES: tuple[LlmFeature, ...] = (
    "default",
    "translation",
    "qa",
    "paper_map",
    "render_repair",
)

THINKING_EFFORT_AUTO = "auto"
_THINKING_EFFORT_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


@dataclass(frozen=True, slots=True)
class ThinkingOption:
    value: str
    label: str
    description: str


_AUTO_THINKING_OPTION = ThinkingOption(
    value="auto",
    label="默认（不传思考参数）",
    description="使用模型默认行为，不发送 thinking/reasoning 字段，兼容所有不支持关闭思考的模型",
)

_OPENAI_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("none", "关闭推理 (none)", "发送 reasoning_effort=none，适合快速响应"),
    ThinkingOption("minimal", "极低 (minimal)", "发送 reasoning_effort=minimal"),
    ThinkingOption("low", "低 (low)", "发送 reasoning_effort=low"),
    ThinkingOption("medium", "中 (medium)", "发送 reasoning_effort=medium"),
    ThinkingOption("high", "高 (high)", "发送 reasoning_effort=high，适合复杂推理"),
    ThinkingOption("xhigh", "极高 (xhigh)", "发送 reasoning_effort=xhigh（部分旗舰模型支持）"),
)

_ANTHROPIC_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("disabled", "关闭思考 (disabled)", "发送 thinking.type=disabled"),
    ThinkingOption(
        "low",
        "低思考预算 (2048 tokens)",
        "发送 thinking.type=enabled, budget_tokens=2048",
    ),
    ThinkingOption(
        "medium",
        "中思考预算 (8192 tokens)",
        "发送 thinking.type=enabled, budget_tokens=8192",
    ),
    ThinkingOption(
        "high",
        "高思考预算 (16384 tokens)",
        "发送 thinking.type=enabled, budget_tokens=16384",
    ),
)

_GEMINI_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("disabled", "关闭思考 (budget=0)", "发送 thinkingConfig.thinkingBudget=0"),
    ThinkingOption("enabled", "动态思考 (auto budget)", "发送 thinkingConfig.thinkingBudget=-1"),
    ThinkingOption("low", "低思考预算 (1024)", "发送 thinkingConfig.thinkingBudget=1024"),
    ThinkingOption("medium", "中思考预算 (8192)", "发送 thinkingConfig.thinkingBudget=8192"),
    ThinkingOption("high", "高思考预算 (24576)", "发送 thinkingConfig.thinkingBudget=24576"),
)

_GLM_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("enabled", "开启思考 (enabled)", "发送 thinking.type=enabled"),
    ThinkingOption(
        "disabled",
        "关闭思考 (disabled)",
        "发送 thinking.type=disabled（仅支持关闭思考的模型可用）",
    ),
    ThinkingOption("low", "低强度思考 (low)", "发送 thinking.type=enabled + reasoning_effort=low"),
    ThinkingOption(
        "medium",
        "中强度思考 (medium)",
        "发送 thinking.type=enabled + reasoning_effort=medium",
    ),
    ThinkingOption(
        "high",
        "高强度思考 (high)",
        "发送 thinking.type=enabled + reasoning_effort=high",
    ),
)

_DEEPSEEK_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("disabled", "关闭思考 (disabled)", "发送 thinking.type=disabled"),
    ThinkingOption("enabled", "开启思考 (enabled)", "发送 thinking.type=enabled"),
)

_KIMI_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("disabled", "关闭思考 (disabled)", "发送 thinking.type=disabled"),
    ThinkingOption("enabled", "开启思考 (enabled)", "发送 thinking.type=enabled"),
    ThinkingOption("low", "低强度思考 (low)", "发送 thinking={type: enabled, effort: low}"),
    ThinkingOption(
        "medium",
        "中强度思考 (medium)",
        "发送 thinking={type: enabled, effort: medium}",
    ),
    ThinkingOption("high", "高强度思考 (high)", "发送 thinking={type: enabled, effort: high}"),
)

_ENABLE_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("disabled", "关闭思考 (false)", "发送 enable_thinking=false"),
    ThinkingOption("enabled", "开启思考 (true)", "发送 enable_thinking=true"),
)

_OPENROUTER_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("none", "关闭推理 (none)", "发送 reasoning_effort=none"),
    ThinkingOption("low", "低 (low)", "发送 reasoning_effort=low"),
    ThinkingOption("medium", "中 (medium)", "发送 reasoning_effort=medium"),
    ThinkingOption("high", "高 (high)", "发送 reasoning_effort=high"),
)

_VOLCENGINE_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("disabled", "关闭思考 (disabled)", "发送 thinking.type=disabled"),
    ThinkingOption("enabled", "开启思考 (enabled)", "发送 thinking.type=enabled"),
    ThinkingOption("low", "低 (low)", "发送 thinking.type=enabled + reasoning_effort=low"),
    ThinkingOption("medium", "中 (medium)", "发送 thinking.type=enabled + reasoning_effort=medium"),
    ThinkingOption("high", "高 (high)", "发送 thinking.type=enabled + reasoning_effort=high"),
)

_OLLAMA_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    _AUTO_THINKING_OPTION,
    ThinkingOption("disabled", "关闭思考 (think=false)", "发送 think=false"),
    ThinkingOption("enabled", "开启思考 (think=true)", "发送 think=true"),
    ThinkingOption("low", "低 (low)", "发送 reasoning_effort=low"),
    ThinkingOption("medium", "中 (medium)", "发送 reasoning_effort=medium"),
    ThinkingOption("high", "高 (high)", "发送 reasoning_effort=high"),
)

THINKING_OPTIONS_BY_FORMAT: dict[ApiFormat, tuple[ThinkingOption, ...]] = {
    API_FORMAT_OPENAI_COMPATIBLE: _OPENAI_THINKING_OPTIONS,
    API_FORMAT_ANTHROPIC: _ANTHROPIC_THINKING_OPTIONS,
    API_FORMAT_GEMINI: _GEMINI_THINKING_OPTIONS,
}


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    id: str
    label: str
    api_format: ApiFormat
    default_api_base: str
    suggested_models: tuple[str, ...]
    thinking_options: tuple[ThinkingOption, ...] = _OPENAI_THINKING_OPTIONS
    requires_api_key: bool = True
    description: str = ""
    is_custom: bool = False


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="openai",
        label="OpenAI",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="https://api.openai.com/v1",
        suggested_models=("gpt-4.1-mini", "gpt-4.1", "gpt-4o-mini", "gpt-4o"),
        thinking_options=_OPENAI_THINKING_OPTIONS,
        description="OpenAI 官方接口（Chat Completions）",
    ),
    ProviderPreset(
        id="anthropic",
        label="Anthropic (Claude)",
        api_format=API_FORMAT_ANTHROPIC,
        default_api_base="https://api.anthropic.com/v1",
        suggested_models=(
            "claude-sonnet-4-5",
            "claude-haiku-4-5",
            "claude-3-7-sonnet-latest",
        ),
        thinking_options=_ANTHROPIC_THINKING_OPTIONS,
        description="Anthropic 原生 Messages API",
    ),
    ProviderPreset(
        id="gemini",
        label="Google Gemini",
        api_format=API_FORMAT_GEMINI,
        default_api_base="https://generativelanguage.googleapis.com/v1beta",
        suggested_models=("gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"),
        thinking_options=_GEMINI_THINKING_OPTIONS,
        description="Google Gemini 原生 generateContent API",
    ),
    ProviderPreset(
        id="deepseek",
        label="DeepSeek",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="https://api.deepseek.com",
        suggested_models=("deepseek-chat", "deepseek-reasoner"),
        thinking_options=_DEEPSEEK_THINKING_OPTIONS,
        description="DeepSeek 官方接口",
    ),
    ProviderPreset(
        id="glm",
        label="智谱 GLM (BigModel)",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="https://open.bigmodel.cn/api/paas/v4",
        suggested_models=("glm-5.2", "glm-4.5-air", "glm-4-plus"),
        thinking_options=_GLM_THINKING_OPTIONS,
        description="智谱开放平台 BigModel 接口",
    ),
    ProviderPreset(
        id="kimi",
        label="Moonshot (Kimi)",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="https://api.moonshot.cn/v1",
        suggested_models=("kimi-k2-0711-preview", "moonshot-v1-32k", "moonshot-v1-8k"),
        thinking_options=_KIMI_THINKING_OPTIONS,
        description="月之暗面 Moonshot 开放平台",
    ),
    ProviderPreset(
        id="qwen",
        label="阿里云百炼 (Qwen)",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="https://dashscope.aliyuncs.com/compatible-mode/v1",
        suggested_models=("qwen-plus", "qwen-turbo", "qwen-max"),
        thinking_options=_ENABLE_THINKING_OPTIONS,
        description="阿里云 DashScope OpenAI 兼容模式",
    ),
    ProviderPreset(
        id="siliconflow",
        label="硅基流动 (SiliconFlow)",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="https://api.siliconflow.cn/v1",
        suggested_models=(
            "Qwen/Qwen2.5-72B-Instruct",
            "deepseek-ai/DeepSeek-V3",
            "THUDM/GLM-4-32B-0414",
        ),
        thinking_options=_ENABLE_THINKING_OPTIONS,
        description="SiliconFlow 托管推理服务",
    ),
    ProviderPreset(
        id="openrouter",
        label="OpenRouter",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="https://openrouter.ai/api/v1",
        suggested_models=(
            "openai/gpt-4.1-mini",
            "anthropic/claude-sonnet-4",
            "google/gemini-2.5-flash",
            "deepseek/deepseek-chat-v3-0324",
        ),
        thinking_options=_OPENROUTER_THINKING_OPTIONS,
        description="OpenRouter 多模型聚合网关",
    ),
    ProviderPreset(
        id="groq",
        label="Groq",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="https://api.groq.com/openai/v1",
        suggested_models=("llama-3.3-70b-versatile", "openai/gpt-oss-120b"),
        thinking_options=_OPENROUTER_THINKING_OPTIONS,
        description="Groq 低延迟推理接口",
    ),
    ProviderPreset(
        id="volcengine",
        label="火山方舟 (豆包 / Ark)",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="https://ark.cn-beijing.volces.com/api/v3",
        suggested_models=("doubao-1-5-pro-32k-250115",),
        thinking_options=_VOLCENGINE_THINKING_OPTIONS,
        description="字节跳动火山方舟推理接入点",
    ),
    ProviderPreset(
        id="ollama",
        label="Ollama (本地模型)",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="http://127.0.0.1:11434/v1",
        suggested_models=("qwen2.5:14b", "llama3.3:latest", "deepseek-r1:14b"),
        thinking_options=_OLLAMA_THINKING_OPTIONS,
        requires_api_key=False,
        description="本地 Ollama OpenAI 兼容服务（无需真实密钥）",
    ),
    ProviderPreset(
        id="custom",
        label="自定义 Provider",
        api_format=API_FORMAT_OPENAI_COMPATIBLE,
        default_api_base="",
        suggested_models=(),
        thinking_options=_OPENAI_THINKING_OPTIONS,
        description="自定义中转、网关或私有部署服务（支持 OpenAI 兼容 / Anthropic / Gemini）",
        is_custom=True,
    ),
)

PROVIDER_PRESET_MAP: dict[str, ProviderPreset] = {
    preset.id: preset for preset in PROVIDER_PRESETS
}

# Aliases that map to OpenAI-compatible protocol when api_format is not explicitly passed.
_KNOWN_IMPLICIT_OPENAI_COMPATIBLE = frozenset(
    {
        "openai_compatible",
        "openai-compatible",
        "custom",
        "moonshot",
        "dashscope",
        "ark",
        "vllm",
        "lmstudio",
        "oneapi",
        "newapi",
    }
)


def normalize_api_format(
    api_format: str | None,
    *,
    provider: str | None = None,
    strict_provider: bool = False,
) -> ApiFormat:
    """Resolve and validate the wire protocol for a provider."""

    if api_format is not None and api_format.strip():
        candidate = api_format.strip().lower().replace("-", "_")
        if candidate not in SUPPORTED_API_FORMATS:
            raise ValueError(
                "Unsupported API format. Choose one of: openai_compatible, anthropic, gemini."
            )
        return candidate  # type: ignore[return-value]

    normalized_provider = (provider or "").strip().lower()
    preset = PROVIDER_PRESET_MAP.get(normalized_provider)
    if preset is not None:
        return preset.api_format
    if normalized_provider in _KNOWN_IMPLICIT_OPENAI_COMPATIBLE:
        return API_FORMAT_OPENAI_COMPATIBLE
    if strict_provider:
        raise ValueError(f"Unsupported LLM provider: {provider}")
    return API_FORMAT_OPENAI_COMPATIBLE


def default_display_name(provider: str) -> str:
    normalized = provider.strip().lower()
    preset = PROVIDER_PRESET_MAP.get(normalized)
    if preset is not None and not preset.is_custom:
        return preset.label
    return provider.strip() or "Custom Provider"


def normalize_thinking_effort(value: str | None) -> str | None:
    """Validate and normalize an optional per-provider thinking/reasoning effort parameter."""

    if value is None:
        return None
    clean = value.strip()
    if not clean:
        return None
    if len(clean) > 64 or not _THINKING_EFFORT_PATTERN.fullmatch(clean):
        raise ValueError(
            "Thinking effort must be 1 to 64 characters using letters, digits, _, ., :, or -."
        )
    return clean
