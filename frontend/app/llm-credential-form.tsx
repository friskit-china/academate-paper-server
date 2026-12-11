"use client";

import { useEffect, useRef, useState } from "react";

import { storedKeyPlaceholder } from "./credential-hint";

import {
  createLlmCredential,
  deleteLlmCredential,
  discoverProviderModels,
  getDefaultLlmCredential,
  getLlmProviderRouting,
  getProviderCatalog,
  listLlmCredentialsWithAccess,
  testLlmCredential,
  updateLlmCredential,
  updateLlmProviderRouting,
  type ApiFormatOption,
  type CredentialConnectionTestResult,
  type DiscoveredModelItem,
  type LlmCredentialMetadata,
  type LlmCredentialUpdate,
  type LlmCredentialWrite,
  type LlmProviderRouting,
  type ProviderCatalog,
  type ProviderPreset,
  type ThinkingOption,
} from "./api";

export const EMPTY_LLM_CREDENTIAL: LlmCredentialWrite = {
  provider: "glm",
  api_key: "",
  api_base: "https://open.bigmodel.cn/api/paas/v4",
  model: "glm-5.2",
};

const EMPTY_ROUTING: LlmProviderRouting = {
  default_credential_id: null,
  translation_credential_id: null,
  qa_credential_id: null,
  paper_map_credential_id: null,
  render_repair_credential_id: null,
};

const API_FORMAT_SHORT_LABELS: Record<string, string> = {
  openai_compatible: "OpenAI 兼容",
  anthropic: "Anthropic",
  gemini: "Gemini",
};

const CUSTOM_THINKING_SENTINEL = "__custom__";

const FALLBACK_THINKING_OPTIONS_BY_FORMAT: Record<string, ThinkingOption[]> = {
  openai_compatible: [
    {
      value: "auto",
      label: "默认（不传思考参数）",
      description: "使用模型默认行为，不发送 thinking/reasoning 字段，兼容所有不支持关闭思考的模型",
    },
    { value: "none", label: "关闭推理 (none)", description: "发送 reasoning_effort=none" },
    { value: "low", label: "低 (low)", description: "发送 reasoning_effort=low" },
    { value: "medium", label: "中 (medium)", description: "发送 reasoning_effort=medium" },
    { value: "high", label: "高 (high)", description: "发送 reasoning_effort=high" },
  ],
  anthropic: [
    {
      value: "auto",
      label: "默认（不传思考参数）",
      description: "使用模型默认行为，不发送 thinking 字段",
    },
    { value: "disabled", label: "关闭思考 (disabled)", description: "发送 thinking.type=disabled" },
    { value: "low", label: "低思考预算 (2048 tokens)", description: "budget_tokens=2048" },
    { value: "medium", label: "中思考预算 (8192 tokens)", description: "budget_tokens=8192" },
    { value: "high", label: "高思考预算 (16384 tokens)", description: "budget_tokens=16384" },
  ],
  gemini: [
    {
      value: "auto",
      label: "默认（不传思考参数）",
      description: "使用模型默认行为，不发送 thinkingConfig 字段",
    },
    { value: "disabled", label: "关闭思考 (budget=0)", description: "thinkingBudget=0" },
    { value: "enabled", label: "动态思考 (auto budget)", description: "thinkingBudget=-1" },
    { value: "low", label: "低思考预算 (1024)", description: "thinkingBudget=1024" },
    { value: "medium", label: "中思考预算 (8192)", description: "thinkingBudget=8192" },
    { value: "high", label: "高思考预算 (24576)", description: "thinkingBudget=24576" },
  ],
};

function thinkingEffortLabel(value: string | null | undefined): string {
  const clean = value?.trim();
  if (!clean || clean.toLowerCase() === "auto") return "默认（不传）";
  const labels: Record<string, string> = {
    disabled: "关闭 (disabled)",
    off: "关闭 (off)",
    none: "关闭 (none)",
    enabled: "开启 (enabled)",
    minimal: "极低 (minimal)",
    low: "低 (low)",
    medium: "中 (medium)",
    high: "高 (high)",
    xhigh: "极高 (xhigh)",
  };
  return labels[clean.toLowerCase()] ?? clean;
}

const FALLBACK_API_FORMATS: ApiFormatOption[] = [
  {
    id: "openai_compatible",
    label: "OpenAI 兼容 (Chat Completions)",
    description: "兼容 OpenAI、DeepSeek、智谱 GLM、Kimi、Qwen、硅基流动、OpenRouter、Ollama 及大多数中转接口",
  },
  {
    id: "anthropic",
    label: "Anthropic (Messages API)",
    description: "适用于 Anthropic Claude 官方接口及兼容 /v1/messages 的代理服务",
  },
  {
    id: "gemini",
    label: "Google Gemini (generateContent)",
    description: "适用于 Google Gemini 原生 REST API 及兼容网关",
  },
];

const FALLBACK_PRESETS: ProviderPreset[] = [
  {
    id: "openai",
    label: "OpenAI",
    api_format: "openai_compatible",
    default_api_base: "https://api.openai.com/v1",
    suggested_models: ["gpt-4.1", "gpt-4.1-mini", "gpt-4o", "o4-mini"],
    requires_api_key: true,
    description: "OpenAI 官方接口（GPT-4.1 / GPT-4o / o 系列）",
    is_custom: false,
  },
  {
    id: "anthropic",
    label: "Anthropic Claude",
    api_format: "anthropic",
    default_api_base: "https://api.anthropic.com/v1",
    suggested_models: ["claude-sonnet-4-20250514", "claude-3-7-sonnet-latest", "claude-3-5-haiku-latest"],
    requires_api_key: true,
    description: "Anthropic Claude 原生 Messages API",
    is_custom: false,
  },
  {
    id: "gemini",
    label: "Google Gemini",
    api_format: "gemini",
    default_api_base: "https://generativelanguage.googleapis.com/v1beta",
    suggested_models: ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.0-flash"],
    requires_api_key: true,
    description: "Google AI Studio Gemini 原生 API",
    is_custom: false,
  },
  {
    id: "deepseek",
    label: "DeepSeek",
    api_format: "openai_compatible",
    default_api_base: "https://api.deepseek.com",
    suggested_models: ["deepseek-chat", "deepseek-reasoner"],
    requires_api_key: true,
    description: "DeepSeek 官方 OpenAI 兼容接口",
    is_custom: false,
  },
  {
    id: "glm",
    label: "智谱 GLM",
    api_format: "openai_compatible",
    default_api_base: "https://open.bigmodel.cn/api/paas/v4",
    suggested_models: ["glm-5.2", "glm-4.5", "glm-4-plus"],
    requires_api_key: true,
    description: "智谱开放平台 BigModel API",
    is_custom: false,
  },
  {
    id: "custom",
    label: "自定义 Provider",
    api_format: "openai_compatible",
    default_api_base: "",
    suggested_models: [],
    requires_api_key: true,
    description: "任意 OpenAI 兼容 / Anthropic / Gemini 私有代理、中转站或自部署网关",
    is_custom: true,
  },
];

type ProviderSelectOption = {
  value: string;
  label: string;
  description?: string;
  badge?: string;
};

function ProviderSelect({
  ariaLabel,
  value,
  options,
  disabled = false,
  onChange,
}: {
  ariaLabel: string;
  value: string;
  options: ProviderSelectOption[];
  disabled?: boolean;
  onChange: (nextValue: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const selected = options.find((item) => item.value === value) ?? options[0] ?? null;

  useEffect(() => {
    if (!open) return;
    function handleOutsideClick(event: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    }
    function handleEscape(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", handleOutsideClick);
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("mousedown", handleOutsideClick);
      document.removeEventListener("keydown", handleEscape);
    };
  }, [open]);

  function selectValue(nextValue: string) {
    onChange(nextValue);
    setOpen(false);
  }

  function handleTriggerKeyDown(event: React.KeyboardEvent<HTMLButtonElement>) {
    if (disabled) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!open) {
        setOpen(true);
        return;
      }
      const currentIndex = Math.max(0, options.findIndex((item) => item.value === value));
      const delta = event.key === "ArrowDown" ? 1 : -1;
      const nextIndex = (currentIndex + delta + options.length) % options.length;
      if (options[nextIndex]) onChange(options[nextIndex].value);
    }
  }

  return (
    <div className={open ? "provider-select open" : "provider-select"} ref={rootRef}>
      <button
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-label={ariaLabel}
        className="provider-select-trigger"
        disabled={disabled}
        onClick={() => setOpen((current) => !current)}
        onKeyDown={handleTriggerKeyDown}
        type="button"
      >
        <span className="provider-select-trigger-text">
          <span className="provider-select-trigger-label">{selected?.label ?? "请选择"}</span>
          {selected?.badge ? (
            <span className="provider-select-trigger-badge">{selected.badge}</span>
          ) : null}
        </span>
        <svg
          aria-hidden="true"
          className="provider-select-chevron"
          fill="none"
          height="14"
          viewBox="0 0 16 16"
          width="14"
        >
          <path
            d="M4 6.25L8 10.25L12 6.25"
            stroke="currentColor"
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth="1.7"
          />
        </svg>
      </button>
      {open ? (
        <div className="provider-select-menu" role="listbox" aria-label={ariaLabel}>
          {options.map((option) => {
            const isSelected = option.value === value;
            return (
              <button
                aria-selected={isSelected}
                className={isSelected ? "provider-select-option selected" : "provider-select-option"}
                key={option.value || "__default__"}
                onClick={() => selectValue(option.value)}
                role="option"
                type="button"
              >
                <span className="provider-select-option-body">
                  <span className="provider-select-option-head">
                    <span className="provider-select-option-label">{option.label}</span>
                    {option.badge ? (
                      <span className="provider-select-option-badge">{option.badge}</span>
                    ) : null}
                  </span>
                  {option.description ? (
                    <span className="provider-select-option-desc">{option.description}</span>
                  ) : null}
                </span>
                <span aria-hidden="true" className="provider-select-option-check">
                  {isSelected ? "✓" : ""}
                </span>
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

type CredentialFieldsProps = {
  value: LlmCredentialWrite;
  onChange: (value: LlmCredentialWrite) => void;
  disabled?: boolean;
  keyPlaceholder?: string;
  locale?: "en" | "zh-CN";
  showExtendedFields?: boolean;
  apiFormatOptions?: ApiFormatOption[];
  thinkingOptions?: ThinkingOption[];
  apiKeyOptional?: boolean;
  apiKeyHelp?: string;
  onDiscoverModels?: () => void;
  discoveringModels?: boolean;
  canDiscoverModels?: boolean;
  discoverDisabledReason?: string;
  discoveredModels?: DiscoveredModelItem[];
  discoverMessage?: string | null;
  discoverOk?: boolean | null;
};

const CREDENTIAL_FIELD_LABELS = {
  en: {
    displayName: "Display name",
    apiFormat: "API protocol",
    provider: "Provider identifier",
    model: "Model",
    apiBase: "API base URL",
    apiCredential: "API credential",
    thinkingEffort: "Thinking / Reasoning effort",
  },
  "zh-CN": {
    displayName: "显示名称",
    apiFormat: "协议格式",
    provider: "服务商标识",
    model: "模型名称",
    apiBase: "API 基础地址",
    apiCredential: "API 密钥",
    thinkingEffort: "思考强度",
  },
} as const;

export function LlmCredentialFields({
  value,
  onChange,
  disabled,
  keyPlaceholder,
  locale = "en",
  showExtendedFields = false,
  apiFormatOptions,
  thinkingOptions,
  apiKeyOptional = false,
  apiKeyHelp,
  onDiscoverModels,
  discoveringModels = false,
  canDiscoverModels = false,
  discoverDisabledReason,
  discoveredModels,
  discoverMessage,
  discoverOk,
}: CredentialFieldsProps) {
  const labels = CREDENTIAL_FIELD_LABELS[locale];
  const [modelFilter, setModelFilter] = useState("");
  const [customThinkingActive, setCustomThinkingActive] = useState(false);
  const formatOptions = apiFormatOptions && apiFormatOptions.length > 0
    ? apiFormatOptions
    : FALLBACK_API_FORMATS;
  const resolvedThinkingOptions = thinkingOptions && thinkingOptions.length > 0
    ? thinkingOptions
    : (FALLBACK_THINKING_OPTIONS_BY_FORMAT[value.api_format ?? "openai_compatible"]
      ?? FALLBACK_THINKING_OPTIONS_BY_FORMAT.openai_compatible);

  const rawThinkingValue = (value.thinking_effort ?? "").trim() || "auto";
  const matchesPresetThinking = resolvedThinkingOptions.some(
    (opt) => opt.value === rawThinkingValue,
  );
  const isCustomThinking = customThinkingActive || !matchesPresetThinking;

  useEffect(() => {
    setModelFilter("");
  }, [discoveredModels]);

  useEffect(() => {
    if (matchesPresetThinking && rawThinkingValue === "auto") {
      setCustomThinkingActive(false);
    }
  }, [matchesPresetThinking, rawThinkingValue]);

  function update(field: keyof LlmCredentialWrite, nextValue: string) {
    onChange({ ...value, [field]: nextValue });
  }

  function handleThinkingSelectChange(nextValue: string) {
    if (nextValue === CUSTOM_THINKING_SENTINEL) {
      setCustomThinkingActive(true);
      if (matchesPresetThinking) {
        update("thinking_effort", "");
      }
      return;
    }
    setCustomThinkingActive(false);
    update("thinking_effort", nextValue);
  }

  const normalizedFilter = modelFilter.trim().toLowerCase();
  const filteredDiscovered = discoveredModels
    ? discoveredModels.filter((item) => {
      if (!normalizedFilter) return true;
      return (
        item.id.toLowerCase().includes(normalizedFilter)
        || (item.label?.toLowerCase().includes(normalizedFilter) ?? false)
        || (item.owned_by?.toLowerCase().includes(normalizedFilter) ?? false)
      );
    })
    : [];

  if (!showExtendedFields) {
    return (
      <div className="credential-fields">
        <div className="setup-form-grid">
          <label>
            <span>{labels.provider}</span>
            <input
              disabled={disabled}
              maxLength={64}
              onChange={(event) => update("provider", event.target.value)}
              required
              value={value.provider}
            />
          </label>
          <label>
            <span>{labels.model}</span>
            <input
              disabled={disabled}
              maxLength={128}
              onChange={(event) => update("model", event.target.value)}
              required
              value={value.model}
            />
          </label>
        </div>
        <label>
          <span>{labels.apiBase}</span>
          <input
            disabled={disabled}
            inputMode="url"
            onChange={(event) => update("api_base", event.target.value)}
            required
            type="url"
            value={value.api_base}
          />
        </label>
        <label>
          <span>{labels.apiCredential}</span>
          <input
            autoComplete="new-password"
            disabled={disabled}
            minLength={8}
            onChange={(event) => update("api_key", event.target.value)}
            placeholder={keyPlaceholder}
            required
            type="password"
            value={value.api_key}
          />
        </label>
      </div>
    );
  }

  return (
    <div className="credential-fields">
      <div className="setup-form-grid">
        <label>
          <span>{labels.displayName}</span>
          <input
            disabled={disabled}
            maxLength={120}
            onChange={(event) => update("display_name", event.target.value)}
            placeholder="例如：DeepSeek 翻译 / Claude 问答"
            value={value.display_name ?? ""}
          />
        </label>
        <div className="provider-select-field">
          <span>{labels.apiFormat}</span>
          <ProviderSelect
            ariaLabel={labels.apiFormat}
            disabled={disabled}
            onChange={(nextFormat) => update("api_format", nextFormat)}
            options={formatOptions.map((option) => ({
              value: option.id,
              label: option.label,
              description: option.description,
            }))}
            value={value.api_format ?? "openai_compatible"}
          />
        </div>
      </div>

      <div className="setup-form-grid">
        <label>
          <span>{labels.provider}</span>
          <input
            disabled={disabled}
            maxLength={64}
            onChange={(event) => update("provider", event.target.value)}
            placeholder="例如：openai / anthropic / my-gateway"
            required
            value={value.provider}
          />
        </label>
        <label>
          <span>{labels.apiBase}</span>
          <input
            disabled={disabled}
            inputMode="url"
            onChange={(event) => update("api_base", event.target.value)}
            placeholder="https://api.openai.com/v1"
            required
            type="url"
            value={value.api_base}
          />
        </label>
      </div>

      <label>
        <span>{labels.apiCredential}</span>
        <input
          autoComplete="new-password"
          disabled={disabled}
          minLength={apiKeyOptional ? undefined : 1}
          onChange={(event) => update("api_key", event.target.value)}
          placeholder={keyPlaceholder}
          required={!apiKeyOptional}
          type="password"
          value={value.api_key}
        />
        {apiKeyHelp ? <small className="provider-field-help">{apiKeyHelp}</small> : null}
      </label>

      <div className="provider-model-field">
        <div className="provider-model-label-row">
          <label className="provider-model-label" htmlFor="provider-model-input">
            {labels.model}
          </label>
          {onDiscoverModels ? (
            <button
              className="provider-discover-button"
              disabled={disabled || !canDiscoverModels || discoveringModels}
              onClick={onDiscoverModels}
              title={!canDiscoverModels ? discoverDisabledReason : "请求服务商接口自动拉取可用模型列表"}
              type="button"
            >
              {discoveringModels ? "正在探测模型…" : "自动探测模型"}
            </button>
          ) : null}
        </div>
        <input
          disabled={disabled}
          id="provider-model-input"
          maxLength={128}
          onChange={(event) => update("model", event.target.value)}
          placeholder="例如：gpt-4.1 / deepseek-chat / claude-sonnet-4-20250514"
          required
          value={value.model}
        />

        {discoverMessage ? (
          <p
            className={
              discoverOk === false
                ? "provider-test-result error"
                : "provider-test-result ok"
            }
            role="status"
          >
            {discoverOk === false ? "✕ " : "✓ "}
            {discoverMessage}
          </p>
        ) : null}

        {discoveredModels && discoveredModels.length > 0 ? (
          <div className="provider-discovered-panel" aria-label="自动探测到的可用模型">
            {discoveredModels.length > 8 ? (
              <div className="provider-discovered-toolbar">
                <input
                  aria-label="筛选已探测到的模型"
                  className="provider-discovered-search"
                  onChange={(event) => setModelFilter(event.target.value)}
                  placeholder={`筛选已探测到的模型（共 ${discoveredModels.length} 个）…`}
                  type="search"
                  value={modelFilter}
                />
                <small>
                  显示 {filteredDiscovered.length}/{discoveredModels.length}
                </small>
              </div>
            ) : null}
            {filteredDiscovered.length > 0 ? (
              <div className="provider-discovered-grid">
                {filteredDiscovered.map((item) => (
                  <button
                    className={
                      value.model === item.id ? "provider-model-chip active" : "provider-model-chip"
                    }
                    disabled={disabled}
                    key={item.id}
                    onClick={() => update("model", item.id)}
                    title={item.label ? `${item.label} (${item.id})` : item.id}
                    type="button"
                  >
                    {item.id}
                  </button>
                ))}
              </div>
            ) : (
              <p className="provider-field-help">没有匹配「{modelFilter}」的模型，可直接上方手动输入。</p>
            )}
          </div>
        ) : null}
      </div>

      <div className="provider-select-field">
        <span>{labels.thinkingEffort}</span>
        <ProviderSelect
          ariaLabel="思考强度"
          disabled={disabled}
          onChange={handleThinkingSelectChange}
          options={[
            ...resolvedThinkingOptions.map((option) => ({
              value: option.value,
              label: option.label,
              description: option.description,
            })),
            {
              value: CUSTOM_THINKING_SENTINEL,
              label: "自定义参数值…",
              description: "手动输入该模型支持的思考强度或预算参数（如 low / high / xhigh / budget:4096）",
            },
          ]}
          value={isCustomThinking ? CUSTOM_THINKING_SENTINEL : rawThinkingValue}
        />
        {isCustomThinking ? (
          <input
            aria-label="自定义思考强度参数"
            disabled={disabled}
            maxLength={64}
            onChange={(event) => update("thinking_effort", event.target.value)}
            placeholder="例如：low / medium / high / xhigh / enabled / disabled / budget:4096"
            value={value.thinking_effort ?? ""}
          />
        ) : null}
        <small className="provider-field-help">
          选「默认（不传思考参数）」时不会附加 thinking/reasoning 字段，可直接兼容不支持关闭思考的模型（如部分智谱 GLM、DeepSeek 推理模型）；也可按需选择档位或填写自定义参数。
        </small>
      </div>
    </div>
  );
}

function credentialLabel(item: LlmCredentialMetadata): string {
  const title = item.display_name?.trim() || item.provider;
  const model = item.model?.trim();
  return model ? `${title} · ${model}` : title;
}

function formatBadgeLabel(apiFormat: string | undefined): string {
  if (!apiFormat) return "OpenAI 兼容";
  return API_FORMAT_SHORT_LABELS[apiFormat] ?? apiFormat;
}

function routingEqual(a: LlmProviderRouting, b: LlmProviderRouting): boolean {
  return (
    a.default_credential_id === b.default_credential_id
    && a.translation_credential_id === b.translation_credential_id
    && a.qa_credential_id === b.qa_credential_id
    && a.paper_map_credential_id === b.paper_map_credential_id
    && a.render_repair_credential_id === b.render_repair_credential_id
  );
}

export function ProtectedLlmCredentialSettings({
  onSaved,
}: {
  onSaved?: (metadata?: LlmCredentialMetadata) => void;
}) {
  const [storageMode, setStorageMode] = useState<"protected" | "environment" | null>(null);
  const [credentials, setCredentials] = useState<LlmCredentialMetadata[]>([]);
  const [canManageShared, setCanManageShared] = useState(false);
  const [catalog, setCatalog] = useState<ProviderCatalog>({
    presets: FALLBACK_PRESETS,
    api_formats: FALLBACK_API_FORMATS,
  });
  const [routing, setRouting] = useState<LlmProviderRouting>({ ...EMPTY_ROUTING });
  const [routingDraft, setRoutingDraft] = useState<LlmProviderRouting>({ ...EMPTY_ROUTING });
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingCredential, setEditingCredential] = useState<LlmCredentialMetadata | null>(null);
  const [selectedPresetId, setSelectedPresetId] = useState<string>("openai");
  const [draft, setDraft] = useState<LlmCredentialWrite>({
    provider: "openai",
    display_name: "OpenAI",
    api_format: "openai_compatible",
    api_base: "https://api.openai.com/v1",
    model: "",
    api_key: "",
    thinking_effort: "auto",
    is_shared: false,
  });
  const [saving, setSaving] = useState(false);
  const [routingSaving, setRoutingSaving] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [togglingSharedId, setTogglingSharedId] = useState<string | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, CredentialConnectionTestResult>>({});
  const [discoveringModels, setDiscoveringModels] = useState(false);
  const [discoveredModels, setDiscoveredModels] = useState<DiscoveredModelItem[]>([]);
  const [discoverMessage, setDiscoverMessage] = useState<string | null>(null);
  const [discoverOk, setDiscoverOk] = useState<boolean | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [routingMessage, setRoutingMessage] = useState<string | null>(null);

  const presets = catalog.presets.length > 0 ? catalog.presets : FALLBACK_PRESETS;
  const apiFormats = catalog.api_formats.length > 0 ? catalog.api_formats : FALLBACK_API_FORMATS;
  const selectedPreset = presets.find((item) => item.id === selectedPresetId)
    ?? presets.find((item) => item.is_custom)
    ?? null;
  const activeThinkingOptions: ThinkingOption[] = (
    selectedPreset && !selectedPreset.is_custom && selectedPreset.thinking_options?.length
      ? selectedPreset.thinking_options
      : (catalog.thinking_options_by_format?.[draft.api_format || "openai_compatible"]
        ?? FALLBACK_THINKING_OPTIONS_BY_FORMAT[draft.api_format || "openai_compatible"]
        ?? FALLBACK_THINKING_OPTIONS_BY_FORMAT.openai_compatible)
  );
  const metadata = editingCredential;

  function resetDiscoveryState() {
    setDiscoveredModels([]);
    setDiscoverMessage(null);
    setDiscoverOk(null);
  }

  function applyPreset(preset: ProviderPreset, preserveApiKey = true) {
    setSelectedPresetId(preset.id);
    resetDiscoveryState();
    if (preset.is_custom) {
      setDraft((current) => ({
        provider: editingCredential ? current.provider : "custom",
        display_name: editingCredential ? (current.display_name ?? "") : "自定义 Provider",
        api_format: current.api_format || "openai_compatible",
        api_base: editingCredential ? current.api_base : "",
        model: editingCredential ? current.model : "",
        api_key: preserveApiKey ? current.api_key : "",
        thinking_effort: editingCredential ? (current.thinking_effort ?? "auto") : "auto",
        is_shared: canManageShared ? Boolean(current.is_shared) : false,
      }));
      return;
    }
    setDraft((current) => ({
      provider: preset.id,
      display_name: preset.label,
      api_format: preset.api_format,
      api_base: preset.default_api_base,
      model: editingCredential ? current.model : "",
      api_key: preserveApiKey ? current.api_key : "",
      thinking_effort: "auto",
      is_shared: canManageShared ? Boolean(current.is_shared) : false,
    }));
  }

  function openCreateEditor(availablePresets = presets) {
    const initialPreset = availablePresets[0] ?? FALLBACK_PRESETS[0];
    setEditingCredential(null);
    setSelectedPresetId(initialPreset.id);
    resetDiscoveryState();
    setDraft({
      provider: initialPreset.is_custom ? "custom" : initialPreset.id,
      display_name: initialPreset.label,
      api_format: initialPreset.api_format,
      api_base: initialPreset.default_api_base,
      model: "",
      api_key: "",
      thinking_effort: "auto",
      is_shared: false,
    });
    setEditorOpen(true);
    setMessage(null);
  }

  function openEditEditor(item: LlmCredentialMetadata) {
    if (item.can_edit === false) return;
    const matchedPreset = presets.find(
      (preset) => !preset.is_custom && preset.id === item.provider.toLowerCase(),
    );
    setEditingCredential(item);
    setSelectedPresetId(matchedPreset ? matchedPreset.id : "custom");
    resetDiscoveryState();
    setDraft({
      provider: item.provider,
      display_name: item.display_name ?? item.provider,
      api_format: item.api_format ?? "openai_compatible",
      api_base: item.api_base ?? "",
      model: item.model ?? "",
      api_key: "",
      thinking_effort: item.thinking_effort ?? "auto",
      is_shared: Boolean(item.is_shared),
    });
    setEditorOpen(true);
    setMessage(null);
  }

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const defaultInfo = await getDefaultLlmCredential();
        if (!active) return;
        setStorageMode(defaultInfo.storage_mode);
        if (defaultInfo.storage_mode === "environment") return;
        const [credResult, providerCatalog, savedRouting] = await Promise.all([
          listLlmCredentialsWithAccess(),
          getProviderCatalog().catch(() => ({
            presets: FALLBACK_PRESETS,
            api_formats: FALLBACK_API_FORMATS,
          })),
          getLlmProviderRouting().catch(() => ({ ...EMPTY_ROUTING })),
        ]);
        if (!active) return;
        setCredentials(credResult.credentials);
        setCanManageShared(credResult.can_manage_shared);
        setCatalog(providerCatalog);
        setRouting(savedRouting);
        setRoutingDraft(savedRouting);
        if (credResult.credentials.length === 0) {
          const initialPreset = providerCatalog.presets[0] ?? FALLBACK_PRESETS[0];
          setSelectedPresetId(initialPreset.id);
          setDraft({
            provider: initialPreset.is_custom ? "custom" : initialPreset.id,
            display_name: initialPreset.label,
            api_format: initialPreset.api_format,
            api_base: initialPreset.default_api_base,
            model: "",
            api_key: "",
            thinking_effort: "auto",
            is_shared: false,
          });
          setEditorOpen(true);
        }
      } catch (reason) {
        if (!active) return;
        setMessage(reason instanceof Error ? reason.message : "暂时无法加载个人 LLM 凭据状态。");
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, []);

  const requiresApiKeyOnCreate = selectedPreset ? selectedPreset.requires_api_key : true;
  const apiKeyOptional = editingCredential !== null || !requiresApiKeyOnCreate;
  const canDiscoverModels = !saving
    && !discoveringModels
    && storageMode === "protected"
    && draft.api_base.trim().length > 0
    && (editingCredential !== null || !requiresApiKeyOnCreate || draft.api_key.trim().length > 0);
  const discoverDisabledReason = draft.api_base.trim().length === 0
    ? "请先填写 API 基础地址后再自动探测模型"
    : "请先填写 API 密钥后再自动探测模型";
  const canSubmit = !saving
    && storageMode === "protected"
    && draft.provider.trim().length > 0
    && draft.api_base.trim().length > 0
    && draft.model.trim().length > 0
    && (apiKeyOptional || draft.api_key.trim().length > 0);

  async function runModelDiscovery() {
    if (!canDiscoverModels) return;
    setDiscoveringModels(true);
    setDiscoverMessage(null);
    setDiscoverOk(null);
    try {
      const result = await discoverProviderModels({
        provider: draft.provider.trim() || "custom",
        api_format: draft.api_format || "openai_compatible",
        api_base: draft.api_base.trim(),
        ...(draft.api_key.trim().length > 0
          ? { api_key: draft.api_key.trim() }
          : editingCredential !== null
            ? { credential_id: editingCredential.id }
            : {}),
      });
      setDiscoveredModels(result.models);
      setDiscoverOk(result.ok);
      setDiscoverMessage(result.message);
      if (result.ok && result.models.length > 0 && !draft.model.trim()) {
        setDraft((current) => (
          current.model.trim() ? current : { ...current, model: result.models[0].id }
        ));
      }
    } catch (reason) {
      setDiscoveredModels([]);
      setDiscoverOk(false);
      setDiscoverMessage(reason instanceof Error ? reason.message : "自动探测模型失败，请检查地址与密钥。");
    } finally {
      setDiscoveringModels(false);
    }
  }

  async function saveProvider() {
    if (!canSubmit) return;
    setSaving(true);
    setMessage(null);
    try {
      let saved: LlmCredentialMetadata;
      const cleanDisplayName = draft.display_name?.trim() || undefined;
      const cleanApiFormat = draft.api_format || "openai_compatible";
      const cleanThinkingEffort = draft.thinking_effort?.trim() || "auto";
      if (editingCredential !== null) {
        const updatePayload: LlmCredentialUpdate = {
          provider: draft.provider.trim(),
          display_name: cleanDisplayName,
          api_format: cleanApiFormat,
          api_base: draft.api_base.trim(),
          model: draft.model.trim(),
          thinking_effort: cleanThinkingEffort,
          ...(canManageShared ? { is_shared: Boolean(draft.is_shared) } : {}),
          ...(draft.api_key.trim().length > 0 ? { api_key: draft.api_key.trim() } : {}),
        };
        saved = await updateLlmCredential(editingCredential.id, updatePayload);
        setMessage(
          `已更新 Provider「${saved.display_name || saved.provider}」${saved.is_shared ? "（全局共享）" : ""}。`,
        );
      } else {
        const resolvedApiKey = draft.api_key.trim() || (!requiresApiKeyOnCreate ? "ollama-local" : "");
        saved = await createLlmCredential({
          provider: draft.provider.trim(),
          display_name: cleanDisplayName,
          api_format: cleanApiFormat,
          api_base: draft.api_base.trim(),
          model: draft.model.trim(),
          thinking_effort: cleanThinkingEffort,
          api_key: resolvedApiKey,
          ...(canManageShared ? { is_shared: Boolean(draft.is_shared) } : {}),
        });
        setMessage(
          `已添加 Provider「${saved.display_name || saved.provider}」${saved.is_shared ? "（已全局共享）" : ""}。`,
        );
      }
      setDraft((current) => ({ ...current, api_key: "" }));
      const [refreshedResult, refreshedRouting] = await Promise.all([
        listLlmCredentialsWithAccess(),
        getLlmProviderRouting().catch(() => routing),
      ]);
      setCredentials(refreshedResult.credentials);
      setCanManageShared(refreshedResult.can_manage_shared);
      setRouting(refreshedRouting);
      setRoutingDraft(refreshedRouting);
      setEditingCredential(null);
      setEditorOpen(false);
      resetDiscoveryState();
      onSaved?.(saved);
    } catch (reason) {
      setMessage(reason instanceof Error ? reason.message : "保存 Provider 失败，请检查配置。");
    } finally {
      setSaving(false);
    }
  }

  async function toggleSharedProvider(item: LlmCredentialMetadata) {
    if (!canManageShared || item.can_edit === false || togglingSharedId !== null) return;
    const nextShared = !item.is_shared;
    const label = item.display_name?.trim() || item.provider;
    if (
      !nextShared
      && !window.confirm(
        `确认关闭 Provider「${label}」的全局共享？关闭后其他用户将无法再看到或使用它，正在使用该 Provider 的其他用户路由会自动清空。`,
      )
    ) {
      return;
    }
    setTogglingSharedId(item.id);
    setMessage(null);
    try {
      const updated = await updateLlmCredential(item.id, {
        provider: item.provider,
        display_name: item.display_name ?? undefined,
        api_format: item.api_format ?? "openai_compatible",
        api_base: item.api_base ?? "",
        model: item.model ?? "",
        thinking_effort: item.thinking_effort ?? "auto",
        is_shared: nextShared,
      });
      const [refreshedResult, refreshedRouting] = await Promise.all([
        listLlmCredentialsWithAccess(),
        getLlmProviderRouting().catch(() => routing),
      ]);
      setCredentials(refreshedResult.credentials);
      setCanManageShared(refreshedResult.can_manage_shared);
      setRouting(refreshedRouting);
      setRoutingDraft(refreshedRouting);
      if (editingCredential?.id === item.id) {
        if (!updated.is_shared && updated.is_owner === false) {
          setEditingCredential(null);
          setEditorOpen(false);
        } else {
          setEditingCredential(updated);
          setDraft((current) => ({ ...current, is_shared: Boolean(updated.is_shared) }));
        }
      }
      onSaved?.(updated);
      setMessage(
        updated.is_shared
          ? `已将 Provider「${label}」设为全局共享，所有用户现已可见并使用（普通用户只读）。`
          : `已关闭 Provider「${label}」的全局共享。`,
      );
    } catch (reason) {
      setMessage(reason instanceof Error ? reason.message : "更新全局共享状态失败。");
    } finally {
      setTogglingSharedId(null);
    }
  }

  async function removeProvider(item: LlmCredentialMetadata) {
    if (item.can_edit === false) return;
    const label = item.display_name?.trim() || item.provider;
    const confirmText = item.is_shared
      ? `确认删除全局共享 Provider「${label}」？删除后系统内所有正在使用它的用户将自动回退到各自默认 Provider。`
      : `确认删除 Provider「${label}」？如有功能正在使用它，将自动回退到默认 Provider。`;
    if (!window.confirm(confirmText)) {
      return;
    }
    setDeletingId(item.id);
    setMessage(null);
    try {
      await deleteLlmCredential(item.id);
      const [refreshedResult, refreshedRouting] = await Promise.all([
        listLlmCredentialsWithAccess(),
        getLlmProviderRouting().catch(() => ({ ...EMPTY_ROUTING })),
      ]);
      setCredentials(refreshedResult.credentials);
      setCanManageShared(refreshedResult.can_manage_shared);
      setRouting(refreshedRouting);
      setRoutingDraft(refreshedRouting);
      setTestResults((current) => {
        const next = { ...current };
        delete next[item.id];
        return next;
      });
      if (editingCredential?.id === item.id) {
        setEditingCredential(null);
        setEditorOpen(false);
      }
      if (refreshedResult.credentials.length === 0) {
        openCreateEditor();
      }
      onSaved?.();
      setMessage(`已删除 Provider「${label}」。`);
    } catch (reason) {
      setMessage(reason instanceof Error ? reason.message : "删除 Provider 失败。");
    } finally {
      setDeletingId(null);
    }
  }

  async function runConnectionTest(item: LlmCredentialMetadata) {
    setTestingId(item.id);
    setMessage(null);
    try {
      const result = await testLlmCredential(item.id);
      setTestResults((current) => ({ ...current, [item.id]: result }));
    } catch (reason) {
      setTestResults((current) => ({
        ...current,
        [item.id]: {
          ok: false,
          provider: item.provider,
          model: item.model ?? "",
          api_format: item.api_format ?? "openai_compatible",
          latency_ms: null,
          message: reason instanceof Error ? reason.message : "测试连接失败。",
        },
      }));
    } finally {
      setTestingId(null);
    }
  }

  async function saveRouting() {
    setRoutingSaving(true);
    setRoutingMessage(null);
    try {
      const saved = await updateLlmProviderRouting(routingDraft);
      setRouting(saved);
      setRoutingDraft(saved);
      onSaved?.();
      setRoutingMessage("功能 Provider 分配已保存，新发起的翻译和 Ask AI 任务将按此配置执行。");
    } catch (reason) {
      setRoutingMessage(reason instanceof Error ? reason.message : "保存功能分配失败。");
    } finally {
      setRoutingSaving(false);
    }
  }

  if (storageMode === "environment") {
    return (
      <section className="settings-card credential-settings-card">
        <strong>个人 LLM 凭据</strong>
        <p>当前服务使用预配置的受保护凭据；浏览器不会读取密钥明文。</p>
      </section>
    );
  }

  const effectiveDefaultId = routing.default_credential_id
    ?? credentials.find((item) => item.configured && !item.requires_reentry)?.id
    ?? null;
  const anyReentryRequired = credentials.some((item) => item.requires_reentry);
  const routingDirty = !routingEqual(routing, routingDraft);

  function featureBadgesFor(credentialId: string): string[] {
    const badges: string[] = [];
    if (routing.default_credential_id === credentialId) {
      badges.push("默认");
    } else if (routing.default_credential_id === null && effectiveDefaultId === credentialId) {
      badges.push("默认（自动）");
    }
    if (routing.translation_credential_id === credentialId) badges.push("翻译");
    if (routing.qa_credential_id === credentialId) badges.push("Ask AI");
    if (routing.paper_map_credential_id === credentialId) badges.push("论文导图");
    if (routing.render_repair_credential_id === credentialId) badges.push("排版修复");
    return badges;
  }

  const credentialSelectOptions: ProviderSelectOption[] = credentials.map((item) => ({
    value: item.id,
    label: credentialLabel(item),
    badge: item.is_shared
      ? `全局共享 · ${formatBadgeLabel(item.api_format)}`
      : formatBadgeLabel(item.api_format),
    description: item.api_base ?? item.provider,
  }));
  const defaultRoutingOptions: ProviderSelectOption[] = [
    {
      value: "",
      label: "自动（使用首个可用 Provider）",
      description: "按已配置列表顺序自动选择",
    },
    ...credentialSelectOptions,
  ];
  const featureRoutingOptions: ProviderSelectOption[] = [
    {
      value: "",
      label: "跟随默认 Provider",
      description: "未单独指定时自动继承默认服务商",
    },
    ...credentialSelectOptions,
  ];

  return (
    <section className="settings-card credential-settings-card">
      <div className="prompt-settings-heading">
        <div>
          <strong>个人 LLM 凭据与多 Provider 管理</strong>
          <p>
            支持从常见服务商快捷添加，或自定义任意 OpenAI 兼容、Anthropic、Google Gemini 接口，
            并分别为翻译、Ask AI、论文导图和排版修复指定不同的模型服务商。
          </p>
        </div>
        <div className="provider-header-actions">
          <small>
            {credentials.length > 0 ? `已配置 ${credentials.length} 个 Provider` : "未配置"}
          </small>
          {storageMode === "protected" && (!editorOpen || editingCredential !== null) ? (
            <button
              className="provider-add-button"
              onClick={() => openCreateEditor()}
              type="button"
            >
              + 添加 Provider
            </button>
          ) : null}
        </div>
      </div>

      {anyReentryRequired ? (
        <p className="provider-alert" role="alert">
          部分已保存的密钥暂时无法读取，请点击对应 Provider 的「编辑」重新输入密钥并保存；已有论文和译文会保留。
        </p>
      ) : null}

      {credentials.length > 0 ? (
        <div className="provider-list" aria-label="已配置的 LLM Provider 列表">
          {credentials.map((item) => {
            const badges = featureBadgesFor(item.id);
            const testResult = testResults[item.id];
            const isTesting = testingId === item.id;
            const isDeleting = deletingId === item.id;
            const isTogglingShared = togglingSharedId === item.id;
            const isShared = Boolean(item.is_shared);
            const canEdit = item.can_edit ?? true;
            const isEditingThis = editingCredential?.id === item.id && editorOpen;
            const cardClasses = [
              "provider-card",
              isShared ? "provider-card-shared" : "",
              isEditingThis ? "provider-card-editing" : "",
            ].filter(Boolean).join(" ");
            return (
              <article
                className={cardClasses}
                key={item.id}
              >
                <div className="provider-card-header">
                  <div className="provider-card-title-group">
                    <div className="provider-card-title-row">
                      <strong>{item.display_name?.trim() || item.provider}</strong>
                      <span className="provider-protocol-badge">
                        {formatBadgeLabel(item.api_format)}
                      </span>
                      {isShared ? (
                        <span className="provider-badge provider-badge-shared">全局共享</span>
                      ) : null}
                      {isShared && !canEdit ? (
                        <span className="provider-badge provider-badge-readonly">只读</span>
                      ) : null}
                      {item.requires_reentry ? (
                        <span className="provider-badge provider-badge-warn">需重填密钥</span>
                      ) : null}
                      {badges.map((badge) => (
                        <span className="provider-badge provider-badge-role" key={badge}>
                          {badge}
                        </span>
                      ))}
                    </div>
                    <div className="provider-card-meta">
                      <span>标识：{item.provider}</span>
                      <span>模型：{item.model || "未指定"}</span>
                      <span>思考：{thinkingEffortLabel(item.thinking_effort)}</span>
                      <span>
                        密钥：{isShared && !canEdit ? "管理员共享（已加密）" : (item.masked_suffix || "已加密保存")}
                      </span>
                    </div>
                    {item.api_base ? (
                      <div className="provider-card-url">{item.api_base}</div>
                    ) : null}
                  </div>
                  <div className="provider-card-actions">
                    <button
                      className="provider-secondary-button"
                      disabled={isTesting || isDeleting || isTogglingShared}
                      onClick={() => void runConnectionTest(item)}
                      type="button"
                    >
                      {isTesting ? "测试中…" : "测试连接"}
                    </button>
                    {canManageShared && canEdit ? (
                      <button
                        className={isShared ? "provider-share-button active" : "provider-share-button"}
                        disabled={isDeleting || isTesting || isTogglingShared}
                        onClick={() => void toggleSharedProvider(item)}
                        type="button"
                      >
                        {isTogglingShared ? "更新中…" : isShared ? "关闭共享" : "设为全局共享"}
                      </button>
                    ) : null}
                    {canEdit ? (
                      <>
                        <button
                          className="provider-secondary-button"
                          disabled={isDeleting || isTogglingShared}
                          onClick={() => openEditEditor(item)}
                          type="button"
                        >
                          编辑
                        </button>
                        <button
                          className="provider-danger-button"
                          disabled={isDeleting || isTesting || isTogglingShared}
                          onClick={() => void removeProvider(item)}
                          type="button"
                        >
                          {isDeleting ? "删除中…" : "删除"}
                        </button>
                      </>
                    ) : null}
                  </div>
                </div>
                {testResult ? (
                  <p
                    className={testResult.ok ? "provider-test-result ok" : "provider-test-result error"}
                    role="status"
                  >
                    {testResult.ok ? "✓ " : "✕ "}
                    {testResult.message}
                  </p>
                ) : null}
              </article>
            );
          })}
        </div>
      ) : null}

      {editorOpen ? (
        <div className="provider-editor-panel">
          <div className="provider-editor-header">
            <div>
              <strong>
                {editingCredential === null
                  ? "添加 LLM Provider"
                  : `编辑 Provider：${editingCredential.display_name || editingCredential.provider}`}
              </strong>
              <p>
                {editingCredential === null
                  ? "先从常见服务商中选择预设自动填充参数，或选择「自定义 Provider」自由配置。"
                  : "修改模型、地址或协议时无需重新输入密钥；如需更换密钥，在下方输入新密钥即可。"}
              </p>
            </div>
            {credentials.length > 0 ? (
              <button
                className="provider-secondary-button"
                disabled={saving}
                onClick={() => {
                  setEditorOpen(false);
                  setEditingCredential(null);
                }}
                type="button"
              >
                收起
              </button>
            ) : null}
          </div>

          <div className="provider-preset-section">
            <span className="provider-section-label">选择常见服务商或自定义</span>
            <div className="provider-preset-grid" role="group" aria-label="常见 LLM 服务商预设">
              {presets.map((preset) => (
                <button
                  className={selectedPresetId === preset.id ? "provider-preset-chip active" : "provider-preset-chip"}
                  disabled={saving}
                  key={preset.id}
                  onClick={() => applyPreset(preset)}
                  type="button"
                >
                  <span>{preset.label}</span>
                  <small>{preset.is_custom ? "任意协议" : formatBadgeLabel(preset.api_format)}</small>
                </button>
              ))}
            </div>
            {selectedPreset ? (
              <p className="provider-preset-description">{selectedPreset.description}</p>
            ) : null}
          </div>

          <LlmCredentialFields
            apiFormatOptions={apiFormats}
            apiKeyHelp={
              editingCredential !== null
                ? "留空将保留当前已加密保存的密钥；填写新密钥会替换原密钥。自动探测模型会自动复用已保存密钥。"
                : !requiresApiKeyOnCreate
                  ? "本地服务无需真实密钥，留空会自动使用占位符，请求时不发送 Authorization 头。"
                  : "密钥会通过加密凭据库保护，浏览器保存后不再展示明文。"
            }
            apiKeyOptional={apiKeyOptional}
            canDiscoverModels={canDiscoverModels}
            disabled={saving || storageMode === null}
            discoverDisabledReason={discoverDisabledReason}
            discoveredModels={discoveredModels}
            discoveringModels={discoveringModels}
            discoverMessage={discoverMessage}
            discoverOk={discoverOk}
            keyPlaceholder={storedKeyPlaceholder(metadata)}
            locale="zh-CN"
            onChange={setDraft}
            onDiscoverModels={() => void runModelDiscovery()}
            showExtendedFields
            thinkingOptions={activeThinkingOptions}
            value={draft}
          />

          {canManageShared ? (
            <label className="provider-share-toggle-box" htmlFor="provider-is-shared-toggle">
              <input
                checked={Boolean(draft.is_shared)}
                disabled={saving}
                id="provider-is-shared-toggle"
                onChange={(event) => setDraft((current) => ({
                  ...current,
                  is_shared: event.target.checked,
                }))}
                type="checkbox"
              />
              <div>
                <strong>设为全局共享（仅管理员）</strong>
                <small>
                  开启后，系统内所有用户均可在设置中看到并选用此 Provider 进行翻译与 Ask AI；普通用户仅可使用（只读），无法查看密钥尾号、编辑或删除。你可随时关闭共享或修改配置。
                </small>
              </div>
            </label>
          ) : null}

          <div className="prompt-settings-actions">
            <button
              disabled={!canSubmit}
              onClick={() => void saveProvider()}
              type="button"
            >
              {saving
                ? "正在保存…"
                : editingCredential === null
                  ? "添加 Provider"
                  : "保存修改"}
            </button>
            {credentials.length > 0 ? (
              <button
                className="prompt-reset-button"
                disabled={saving}
                onClick={() => {
                  setEditorOpen(false);
                  setEditingCredential(null);
                }}
                type="button"
              >
                取消
              </button>
            ) : null}
            {message !== null ? <span role="status">{message}</span> : null}
          </div>
        </div>
      ) : message !== null ? (
        <p className="provider-status-inline" role="status">{message}</p>
      ) : null}

      {credentials.length > 0 ? (
        <div className="provider-routing-panel">
          <div className="provider-routing-header">
            <div>
              <strong>按功能分配 Provider</strong>
              <p>
                分别为「论文翻译」和「Ask AI」等场景指定想用的 Provider；未单独指定的功能会自动使用默认 Provider。
              </p>
            </div>
            {routingDirty ? <span className="provider-dirty-pill">有未保存更改</span> : null}
          </div>

          <div className="provider-routing-grid">
            <div className="provider-routing-row">
              <span>默认 Provider</span>
              <small>未单独指定时的兜底服务商</small>
              <ProviderSelect
                ariaLabel="默认 Provider"
                disabled={routingSaving}
                onChange={(nextValue) => setRoutingDraft((current) => ({
                  ...current,
                  default_credential_id: nextValue || null,
                }))}
                options={defaultRoutingOptions}
                value={routingDraft.default_credential_id ?? ""}
              />
            </div>

            <div className="provider-routing-row">
              <span>论文翻译（Translation）</span>
              <small>用于自动翻译、整篇翻译和单块重译</small>
              <ProviderSelect
                ariaLabel="论文翻译 Provider"
                disabled={routingSaving}
                onChange={(nextValue) => setRoutingDraft((current) => ({
                  ...current,
                  translation_credential_id: nextValue || null,
                }))}
                options={featureRoutingOptions}
                value={routingDraft.translation_credential_id ?? ""}
              />
            </div>

            <div className="provider-routing-row">
              <span>Ask AI（问答与讨论）</span>
              <small>用于选中文本提问、批注追问与论文问答</small>
              <ProviderSelect
                ariaLabel="Ask AI Provider"
                disabled={routingSaving}
                onChange={(nextValue) => setRoutingDraft((current) => ({
                  ...current,
                  qa_credential_id: nextValue || null,
                }))}
                options={featureRoutingOptions}
                value={routingDraft.qa_credential_id ?? ""}
              />
            </div>

            <div className="provider-routing-row">
              <span>论文导图（Paper Map）</span>
              <small>用于生成论文脉络图与结构化导读</small>
              <ProviderSelect
                ariaLabel="论文导图 Provider"
                disabled={routingSaving}
                onChange={(nextValue) => setRoutingDraft((current) => ({
                  ...current,
                  paper_map_credential_id: nextValue || null,
                }))}
                options={featureRoutingOptions}
                value={routingDraft.paper_map_credential_id ?? ""}
              />
            </div>

            <div className="provider-routing-row">
              <span>AI 排版修复（Render Repair）</span>
              <small>用于表格或公式排版异常时的 AI 修复</small>
              <ProviderSelect
                ariaLabel="AI 排版修复 Provider"
                disabled={routingSaving}
                onChange={(nextValue) => setRoutingDraft((current) => ({
                  ...current,
                  render_repair_credential_id: nextValue || null,
                }))}
                options={featureRoutingOptions}
                value={routingDraft.render_repair_credential_id ?? ""}
              />
            </div>
          </div>

          <div className="prompt-settings-actions">
            <button
              disabled={routingSaving || !routingDirty}
              onClick={() => void saveRouting()}
              type="button"
            >
              {routingSaving ? "正在保存…" : "保存功能分配"}
            </button>
            {routingMessage !== null ? <span role="status">{routingMessage}</span> : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}
