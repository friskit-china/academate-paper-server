import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const apiSource = readFileSync(new URL("../app/api.ts", import.meta.url), "utf8");
const formSource = readFileSync(new URL("../app/llm-credential-form.tsx", import.meta.url), "utf8");

test("api client exposes multi-provider CRUD, preset catalog, test and feature routing endpoints", () => {
  assert.match(apiSource, /\/credentials\/providers/);
  assert.match(apiSource, /export async function listLlmCredentials\(\)/);
  assert.match(apiSource, /export async function createLlmCredential\(/);
  assert.match(apiSource, /export async function updateLlmCredential\(/);
  assert.match(apiSource, /export async function deleteLlmCredential\(/);
  assert.match(apiSource, /export async function testLlmCredential\(/);
  assert.match(apiSource, /\/credentials\/\$\{encodeURIComponent\(credentialId\)\}\/test/);
  assert.match(apiSource, /export async function discoverProviderModels\(/);
  assert.match(apiSource, /\/credentials\/discover-models/);
  assert.match(apiSource, /export async function getLlmProviderRouting\(\)/);
  assert.match(apiSource, /export async function updateLlmProviderRouting\(/);
  assert.match(apiSource, /is_shared\?: boolean/);
  assert.match(apiSource, /can_edit\?: boolean/);
  assert.match(apiSource, /can_manage_shared: boolean/);
  assert.match(apiSource, /export async function listLlmCredentialsWithAccess\(/);
  assert.match(apiSource, /\/settings\/llm-routing/);
});

test("multi-provider settings UI supports presets, custom providers, testing, and separate Translation/Ask AI routing", () => {
  assert.match(formSource, /getProviderCatalog\(\)/);
  assert.match(formSource, /listLlmCredentialsWithAccess\(\)/);
  assert.match(formSource, /createLlmCredential\(/);
  assert.match(formSource, /updateLlmCredential\(/);
  assert.match(formSource, /deleteLlmCredential\(/);
  assert.match(formSource, /testLlmCredential\(/);
  assert.match(formSource, /discoverProviderModels\(/);
  assert.match(formSource, /设为全局共享（仅管理员）/);
  assert.match(formSource, /关闭共享/);
  assert.match(formSource, /全局共享/);
  assert.match(formSource, /管理员共享（已加密）/);
  assert.match(formSource, /toggleSharedProvider/);
  assert.match(formSource, /自动探测模型/);
  assert.match(formSource, /aria-label="自动探测到的可用模型"/);
  assert.match(formSource, /aria-label="筛选已探测到的模型"/);
  assert.match(formSource, /getLlmProviderRouting\(\)/);
  assert.match(formSource, /updateLlmProviderRouting\(/);

  // Preset & custom provider selection without static recommended-model strip
  assert.match(formSource, /自定义 Provider/);
  assert.match(formSource, /OpenAI 兼容/);
  assert.match(formSource, /Anthropic/);
  assert.match(formSource, /Gemini/);
  assert.match(formSource, /aria-label="常见 LLM 服务商预设"/);
  assert.doesNotMatch(formSource, /常用推荐/);

  // Custom unified dropdown instead of raw browser <select>
  assert.match(formSource, /role="listbox"/);
  assert.doesNotMatch(formSource, /<select\b/);

  // Per-provider dynamic thinking effort selector + custom value input
  assert.match(apiSource, /thinking_effort\?: string \| null/);
  assert.match(apiSource, /thinking_options_by_format\?:/);
  assert.match(formSource, /ariaLabel="思考强度"/);
  assert.match(formSource, /自定义参数值…/);
  assert.match(formSource, /aria-label="自定义思考强度参数"/);

  // Separate per-feature routing selectors for Translation and Ask AI
  assert.match(formSource, /按功能分配 Provider/);
  assert.match(formSource, /ariaLabel="默认 Provider"/);
  assert.match(formSource, /ariaLabel="论文翻译 Provider"/);
  assert.match(formSource, /ariaLabel="Ask AI Provider"/);
  assert.match(formSource, /ariaLabel="论文导图 Provider"/);
  assert.match(formSource, /ariaLabel="AI 排版修复 Provider"/);
});
