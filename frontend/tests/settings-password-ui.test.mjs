import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const apiSource = readFileSync(new URL("../app/api.ts", import.meta.url), "utf8");
const bffSource = readFileSync(new URL("../app/api/v2/runtime-bff.ts", import.meta.url), "utf8");
const settingsSource = readFileSync(new URL("../app/settings/page.tsx", import.meta.url), "utf8");

test("settings password change API and BFF enforce authenticated JSON POST flow", () => {
  assert.match(apiSource, /export async function changeAccountPassword\(/);
  assert.match(apiSource, /\$\{API_BASE\}\/auth\/password/);
  assert.match(bffSource, /"auth\/password"/);
});

test("settings page renders new password and confirmation fields for authenticated server users", () => {
  assert.match(settingsSource, /isServerOnlyUiRegistered\(runtimeCapabilities, "login"\)/);
  assert.match(settingsSource, /<strong>修改登录密码<\/strong>/);
  assert.match(settingsSource, /<span>设置新密码<\/span>/);
  assert.match(settingsSource, /<span>再次输入新密码<\/span>/);
  assert.match(settingsSource, /aria-label="设置新密码"/);
  assert.match(settingsSource, /aria-label="再次输入新密码"/);
  assert.match(settingsSource, /autoComplete="new-password"/);
  assert.match(settingsSource, /validatePassword\(newPassword\)/);
  assert.match(settingsSource, /newPassword !== confirmPassword/);
  assert.match(settingsSource, /changeAccountPassword\(/);
  assert.match(settingsSource, /setNewPassword\(""\);\s*setConfirmPassword\(""\);/);
});
