import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const readerSource = await readFile(
  new URL("../app/papers/[paperId]/paper-detail-client.tsx", import.meta.url),
  "utf8",
);
const adminSource = await readFile(
  new URL("../app/admin/runtime-status-panel.tsx", import.meta.url),
  "utf8",
);
const apiSource = await readFile(new URL("../app/api.ts", import.meta.url), "utf8");
const stylesSource = await readFile(new URL("../app/styles.css", import.meta.url), "utf8");

test("provider rejections expose complete diagnostics without hiding the user-facing reason", () => {
  assert.match(readerSource, /function ProviderErrorDetails/);
  assert.match(readerSource, /INSUFFICIENT_BALANCE/);
  assert.match(readerSource, /模型服务商余额或额度不足/);
  assert.match(readerSource, /provider-raw-error-inline/);
  assert.match(readerSource, /内容安全策略拒绝了这次请求/);
  assert.match(readerSource, /完整 API 错误/);
  assert.match(readerSource, /translation\.provider_request_id/);
  assert.match(readerSource, /task-api-error/);
  assert.match(apiSource, /provider_request_id: string \| null/);
  assert.match(stylesSource, /\.provider-error-details pre/);
  assert.match(stylesSource, /white-space: pre-wrap/);
});

test("admin task list distinguishes insufficient balance from rate limits and displays raw errors inline", () => {
  assert.match(adminSource, /function AdminTaskErrorCell/);
  assert.match(adminSource, /INSUFFICIENT_BALANCE/);
  assert.match(adminSource, /badge: "余额不足"/);
  assert.match(adminSource, /badge: "速率限制"/);
  assert.match(adminSource, /admin-task-error-raw/);
  assert.match(adminSource, /完整原始错误/);
  assert.match(stylesSource, /\.admin-task-error-badge\[data-kind="balance"\]/);
});
