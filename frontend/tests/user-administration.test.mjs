import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import { storedKeyPlaceholder } from "../app/credential-hint.ts";

test("MULTI_USER navigation exposes top-right admin console only for administrators", async () => {
  const runtime = await readFile(new URL("../app/runtime-capabilities.ts", import.meta.url), "utf8");
  const navigation = await readFile(new URL("../app/capability-ui.tsx", import.meta.url), "utf8");
  const adminPage = await readFile(new URL("../app/admin/page.tsx", import.meta.url), "utf8");
  const adminConsole = await readFile(new URL("../app/admin/admin-console.tsx", import.meta.url), "utf8");
  const usersPage = await readFile(new URL("../app/users/page.tsx", import.meta.url), "utf8");

  assert.match(runtime, /manifest\.capabilities\.user_management \|\| manifest\.capabilities\.invitations/);
  assert.match(runtime, /path: "\/admin"/);
  assert.match(runtime, /label: "后台管理"/);
  assert.match(runtime, /path: "\/users"/);
  assert.match(navigation, /status\.can_manage_users \|\| status\.can_manage_invitations/);
  assert.match(navigation, /item\.id !== "admin"/);
  assert.match(navigation, /className=\{`topbar-admin-link/);
  assert.match(adminPage, /title: "后台管理"/);
  assert.match(adminConsole, /role="tablist"/);
  assert.match(adminConsole, /role="tab"/);
  assert.match(adminConsole, /role="tabpanel"/);
  assert.match(adminConsole, /id: "runtime"/);
  assert.match(adminConsole, /label: "运行状态"/);
  assert.match(adminConsole, /id: "users"/);
  assert.match(adminConsole, /label: "用户管理"/);
  assert.match(adminConsole, /id: "invitations"/);
  assert.match(adminConsole, /label: "邀请码管理"/);
  assert.match(adminConsole, /<RuntimeStatusPanel \/>/);
  assert.match(adminConsole, /<UserAdministrationPanel section=\{currentTab\.id\} \/>/);
  assert.match(adminConsole, /authorizationResolved && !canManageAdministration/);
  assert.match(usersPage, /redirect\("\/admin"\)/);
});

test("runtime status panel renders dashboard metrics, server load chart, and multi-worker controls", async () => {
  const runtimePanel = await readFile(
    new URL("../app/admin/runtime-status-panel.tsx", import.meta.url),
    "utf8",
  );
  const api = await readFile(new URL("../app/api.ts", import.meta.url), "utf8");

  for (const copy of [
    "已有论文总数",
    "Annotation 总数",
    "用户总数",
    "最近一次活跃操作",
    "服务器运行负载",
    "启动后台 Worker",
    "启动新 Worker",
    "每 Worker API 并发线程数",
    "应用并发",
    "调度：按用户公平轮询",
    "Worker 列表",
    "Worker ID",
    "状态",
    "成功/失败/总任务",
    "已启动时间",
    "最近工作时间",
    "空闲 (idle)",
    "工作中 (working)",
    "关闭",
    "Worker 任务明细",
    "任务列表",
    "上一页",
    "下一页",
  ]) assert.match(runtimePanel, new RegExp(copy.replace(/[()]/g, "\\$&")));

  assert.match(runtimePanel, /getAdminRuntime\(\)/);
  assert.match(runtimePanel, /getAdminWorkerTasks\(/);
  assert.match(runtimePanel, /getAdminTasks\(/);
  assert.match(runtimePanel, /startAdminWorker\(\)/);
  assert.match(runtimePanel, /stopAdminWorker\(worker\.worker_id\)/);
  assert.match(runtimePanel, /updateAdminWorkerConcurrency\(target\)/);
  assert.match(runtimePanel, /className="worker-stat-succeeded"/);
  assert.match(runtimePanel, /className="worker-stat-failed"/);
  assert.match(runtimePanel, /className="worker-stat-total"/);
  assert.match(runtimePanel, /aria-label="服务器运行负载趋势图"/);
  assert.match(runtimePanel, /<table className="invitation-table worker-table">/);
  assert.match(runtimePanel, /<table className="invitation-table admin-task-table">/);
  assert.doesNotMatch(runtimePanel, /window\.(?:localStorage|sessionStorage)|console\.|document\.cookie/);

  for (const path of [
    "admin/runtime",
    "admin/workers",
    "admin/workers/concurrency",
    "admin/workers/${encodeURIComponent(workerId)}/stop",
    "admin/workers/${encodeURIComponent(workerId)}/tasks",
    "admin/tasks",
  ]) assert.match(api, new RegExp(path.replace(/[${}()]/g, "\\$&")));
});

test("administrator UI uses invitations as the only ordinary account creation flow with compact multi-column list", async () => {
  const panel = await readFile(
    new URL("../app/users/user-administration-panel.tsx", import.meta.url),
    "utf8",
  );
  const api = await readFile(new URL("../app/api.ts", import.meta.url), "utf8");

  for (const copy of [
    "创建单次邀请码",
    "有效期",
    "现在复制完整注册链接",
    "邀请码记录",
    "邀请码",
    "状态",
    "创建时间",
    "到期时间",
    "兑换时间",
    "兑换用户",
    "撤销",
    "当前文库用户",
    "用户名",
    "显示名称",
    "注册时间",
    "论文数量",
    "最后访问",
    "用户状态",
    "安装所有者账号无法停用",
    "停用",
  ]) assert.match(panel, new RegExp(copy.replace(/[()]/g, "\\$&")));

  assert.doesNotMatch(panel, /备注|签发渠道|redeemed_by_display_name|不可撤销/);
  assert.match(panel, /REDEEMED: "已使用的邀请码无法撤销"/);
  assert.match(panel, /REDEEMED: "已使用的邀请码无法复制"/);
  assert.match(panel, /旧邀请码不支持重新复制/);
  assert.match(panel, /className="invitation-revoke-tooltip"/);
  assert.match(panel, /className="invitation-copy-tooltip"/);
  assert.match(panel, /className="invitation-copy-button"/);
  assert.match(panel, /copyInvitationRegistrationUrl\(invitationId\)/);
  assert.match(panel, /<table className="invitation-table">/);
  assert.match(panel, /<table className="invitation-table managed-user-table">/);
  assert.match(panel, /formatDateDay\(user\.created_at\)/);
  assert.match(panel, /formatDateDay\(user\.last_active_at\)/);
  assert.match(panel, /user\.paper_count/);
  assert.match(panel, /<tr data-status=\{invitation\.status\} key=\{invitation\.id\}>/);
  assert.doesNotMatch(panel, /<dl>/);
  assert.match(panel, /createInvitation\(\{/);
  assert.match(panel, /expires_in_seconds: expiresInSeconds/);
  assert.match(panel, /registration_url: registrationUrl/);
  assert.match(panel, /navigator\.clipboard\.writeText\(oneTimeRegistrationUrl\)/);
  assert.match(panel, /listInvitations\(true\)/);
  assert.match(panel, /revokeInvitation\(invitation\.id\)/);
  assert.match(panel, /disableManagedUser\(user\.id\)/);
  assert.doesNotMatch(panel, /createManagedUser|initialPassword|initial_password|type="password"/);
  assert.doesNotMatch(panel, /window\.(?:localStorage|sessionStorage)|console\.|document\.cookie/);

  for (const path of [
    "admin/invitations",
    "include_inactive=",
    "admin/invitations/${encodeURIComponent(invitationId)}/copy",
    "admin/invitations/${encodeURIComponent(invitationId)}/revoke",
    "admin/users/${encodeURIComponent(userId)}/disable",
  ]) assert.match(api, new RegExp(path.replace(/[${}()]/g, "\\$&")));
});

test("member session renders no management lists or mutation controls", async () => {
  const panel = await readFile(
    new URL("../app/users/user-administration-panel.tsx", import.meta.url),
    "utf8",
  );
  const statusCall = panel.indexOf("getWebSessionStatus()");
  const userCall = panel.indexOf("session.can_manage_users ? listManagedUsers()");
  const invitationCall = panel.indexOf("session.can_manage_invitations ? listInvitations(true)");
  assert.ok(statusCall >= 0 && userCall > statusCall && invitationCall > statusCall);
  assert.match(panel, /authorizationResolved && !canManageUsers && !canManageInvitations/);
  assert.match(panel, /当前账号不能查看或管理成员与邀请码/);
  assert.match(panel, /\{showInvitations && canManageInvitations \? \(/);
  assert.match(panel, /\{showUsers && canManageUsers \? \(/);
});

test("settings describe user-scoped preferences and credentials", async () => {
  const settings = await readFile(new URL("../app/settings/page.tsx", import.meta.url), "utf8");
  const credential = await readFile(new URL("../app/llm-credential-form.tsx", import.meta.url), "utf8");
  assert.match(settings, /<h1>个人设置<\/h1>/);
  assert.match(settings, /个人翻译系统提示词/);
  assert.match(credential, /个人 LLM 凭据/);
  assert.doesNotMatch(`${settings}\n${credential}`, /Workspace settings|Global translation system prompt|Local owner LLM credential/);
});

test("saved API credential hints stay in the placeholder and replacement starts empty", async () => {
  assert.equal(storedKeyPlaceholder(null), undefined);
  assert.equal(storedKeyPlaceholder({ masked_suffix: "••••9AbC" }), "********9AbC");
  assert.equal(storedKeyPlaceholder({ masked_suffix: "••••" }), "********");
  assert.equal(storedKeyPlaceholder({ masked_suffix: null }), "********");
  assert.equal(storedKeyPlaceholder({ masked_suffix: "unexpected-unmasked-value" }), "********");

  const form = await readFile(new URL("../app/llm-credential-form.tsx", import.meta.url), "utf8");
  assert.match(form, /placeholder=\{keyPlaceholder\}/);
  assert.match(form, /value=\{value\.api_key\}/);
  assert.match(form, /keyPlaceholder=\{storedKeyPlaceholder\(metadata\)\}/);
  assert.match(form, /setDraft\(\(current\) => \(\{ \.\.\.current, api_key: "" \}\)\)/);
  const onboarding = await readFile(new URL("../app/onboarding/onboarding-wizard.tsx", import.meta.url), "utf8");
  assert.match(onboarding, /placeholder=\{storedKeyPlaceholder\(status\.default_credential\)\}/);
  assert.match(onboarding, /value=\{credential\.api_key\}/);
});
