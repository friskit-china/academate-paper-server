"use client";

import { type FormEvent, useEffect, useRef, useState } from "react";

import {
  ApiRequestError,
  copyInvitationRegistrationUrl,
  createInvitation,
  disableManagedUser,
  getWebSessionStatus,
  listInvitations,
  listManagedUsers,
  revokeInvitation,
  type InvitationStatus,
  type InvitationSummary,
  type ManagedUser,
} from "../api";
import { isCanonicalRegistrationUrl } from "./invitation-url";

export type UserAdministrationSection = "all" | "users" | "invitations";

class UnsafeRegistrationUrlError extends Error {}

const INVITATION_STATUS_LABELS: Record<InvitationStatus, string> = {
  ACTIVE: "可使用",
  EXPIRED: "已过期",
  REDEEMED: "已兑换",
  REVOKED: "已撤销",
};

const DISABLED_REVOKE_TOOLTIPS: Partial<Record<InvitationStatus, string>> = {
  REDEEMED: "已使用的邀请码无法撤销",
  EXPIRED: "已过期的邀请码无法撤销",
  REVOKED: "该邀请码已撤销",
};

const DISABLED_COPY_TOOLTIPS: Partial<Record<InvitationStatus, string>> = {
  REDEEMED: "已使用的邀请码无法复制",
  EXPIRED: "已过期的邀请码无法复制",
  REVOKED: "已撤销的邀请码无法复制",
};

function CopyIcon() {
  return (
    <svg
      aria-hidden="true"
      fill="none"
      height="13"
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth="1.75"
      viewBox="0 0 16 16"
      width="13"
    >
      <rect height="9" rx="1.5" width="9" x="5.5" y="5.5" />
      <path d="M3.5 10.5H3a1.5 1.5 0 0 1-1.5-1.5V3A1.5 1.5 0 0 1 3 1.5h6A1.5 1.5 0 0 1 10.5 3v.5" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg
      aria-hidden="true"
      fill="none"
      height="13"
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth="2"
      viewBox="0 0 16 16"
      width="13"
    >
      <path d="M3 8.5 6.5 12 13 4.5" />
    </svg>
  );
}

function copyButtonTooltip(
  invitation: InvitationSummary,
  canCopy: boolean,
  copied: boolean,
): string {
  if (copied) return "已复制邀请链接";
  if (canCopy) return "复制邀请链接";
  return DISABLED_COPY_TOOLTIPS[invitation.status] ?? "旧邀请码不支持重新复制";
}

const EXPIRATION_OPTIONS = [
  { seconds: 24 * 60 * 60, label: "1 天" },
  { seconds: 7 * 24 * 60 * 60, label: "7 天" },
  { seconds: 30 * 24 * 60 * 60, label: "30 天" },
  { seconds: 90 * 24 * 60 * 60, label: "90 天" },
] as const;

function administrationError(error: unknown): string {
  if (!(error instanceof ApiRequestError)) return "暂时无法连接管理服务，请稍后重试。";
  if (error.status === 401) return "登录会话已失效，请重新登录。";
  if (error.status === 403) return "当前账号或安装模式不允许执行这项管理操作。";
  if (error.status === 404) return "目标记录不属于当前文库，或已经不可用。";
  if (error.status === 409) return "记录状态已经变化，或该受保护账号不能停用。";
  if (error.status === 422) return "提交内容无效，请检查有效期后重试。";
  return "管理操作失败，请稍后重试。";
}

function formatDate(value: string | null): string {
  if (value === null) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "—";
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  const hours = String(date.getHours()).padStart(2, "0");
  const minutes = String(date.getMinutes()).padStart(2, "0");
  return `${year}/${month}/${day} ${hours}:${minutes}`;
}

function formatDateDay(value: string | null): string {
  if (value === null) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "—";
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}/${month}/${day}`;
}

function disabledUserTooltip(user: ManagedUser): string | undefined {
  if (user.is_installation_owner) return "安装所有者账号无法停用";
  if (user.status === "DISABLED") return "该用户已停用";
  return undefined;
}

function redeemedBy(invitation: InvitationSummary): string {
  if (invitation.redeemed_by_user_id === null) return "—";
  return invitation.redeemed_by_username?.trim() || "已注册成员";
}

export function UserAdministrationPanel({
  section = "all",
}: {
  section?: UserAdministrationSection;
}) {
  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [invitations, setInvitations] = useState<InvitationSummary[]>([]);
  const [canManageUsers, setCanManageUsers] = useState(false);
  const [canManageInvitations, setCanManageInvitations] = useState(false);
  const [authorizationResolved, setAuthorizationResolved] = useState(false);
  const [expiresInSeconds, setExpiresInSeconds] = useState(7 * 24 * 60 * 60);
  const [oneTimeRegistrationUrl, setOneTimeRegistrationUrl] = useState<string | null>(null);
  const [oneTimeRegistrationInvitationId, setOneTimeRegistrationInvitationId] = useState<string | null>(null);
  const [sessionRegistrationUrls, setSessionRegistrationUrls] = useState<Record<string, string>>({});
  const [copyingInvitationId, setCopyingInvitationId] = useState<string | null>(null);
  const [copiedInvitationId, setCopiedInvitationId] = useState<string | null>(null);
  const [copyMessage, setCopyMessage] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    void getWebSessionStatus()
      .then(async (session) => {
        if (cancelled) return;
        setCanManageUsers(session.can_manage_users);
        setCanManageInvitations(session.can_manage_invitations);
        setAuthorizationResolved(true);
        const [nextUsers, nextInvitations] = await Promise.all([
          session.can_manage_users ? listManagedUsers() : Promise.resolve([]),
          session.can_manage_invitations ? listInvitations(true) : Promise.resolve([]),
        ]);
        if (cancelled) return;
        setUsers(nextUsers);
        setInvitations(nextInvitations);
        setError(null);
      })
      .catch((caught) => {
        if (!cancelled) setError(administrationError(caught));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function submitInvitation(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting || !canManageInvitations) return;
    setSubmitting(true);
    setError(null);
    setCopyMessage(null);
    setOneTimeRegistrationUrl(null);
    setOneTimeRegistrationInvitationId(null);
    try {
      const created = await createInvitation({
        expires_in_seconds: expiresInSeconds,
      });
      const { registration_url: registrationUrl, ...summary } = created;
      setInvitations((current) => [summary, ...current.filter((item) => item.id !== summary.id)]);
      if (!isCanonicalRegistrationUrl(registrationUrl, window.location.origin)) {
        setError("邀请码已经创建，但注册链接响应不安全，因而没有显示。请从列表撤销后重试。");
        return;
      }
      setSessionRegistrationUrls((current) => ({ ...current, [summary.id]: registrationUrl }));
      setOneTimeRegistrationUrl(registrationUrl);
      setOneTimeRegistrationInvitationId(summary.id);
    } catch (caught) {
      setError(administrationError(caught));
    } finally {
      setSubmitting(false);
    }
  }

  function markInvitationCopied(invitationId: string) {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    setCopiedInvitationId(invitationId);
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedInvitationId((current) => (current === invitationId ? null : current));
      copyTimerRef.current = null;
    }, 2000);
  }

  async function writeInvitationUrlToClipboard(registrationUrl: string, invitationId: string) {
    try {
      await navigator.clipboard.writeText(registrationUrl);
      markInvitationCopied(invitationId);
    } catch {
      setOneTimeRegistrationUrl(registrationUrl);
      setOneTimeRegistrationInvitationId(invitationId);
      setCopyMessage("浏览器未允许自动复制，请手动选择并复制完整链接。");
    }
  }

  async function fetchCanonicalRegistrationUrl(invitationId: string): Promise<string> {
    const copied = await copyInvitationRegistrationUrl(invitationId);
    if (!isCanonicalRegistrationUrl(copied.registration_url, window.location.origin)) {
      throw new UnsafeRegistrationUrlError("Unsafe registration URL returned.");
    }
    return copied.registration_url;
  }

  async function copyInvitation(invitation: InvitationSummary) {
    if (submitting || copyingInvitationId !== null || !canManageInvitations) return;
    if (invitation.status !== "ACTIVE") return;
    const cachedUrl = sessionRegistrationUrls[invitation.id] ?? null;
    if (cachedUrl === null && !invitation.can_copy) return;

    setCopyingInvitationId(invitation.id);
    setError(null);
    setCopyMessage(null);
    try {
      if (cachedUrl !== null) {
        await writeInvitationUrlToClipboard(cachedUrl, invitation.id);
        return;
      }
      const urlPromise = fetchCanonicalRegistrationUrl(invitation.id);
      let copiedViaClipboardItem = false;
      if (
        typeof ClipboardItem !== "undefined"
        && typeof navigator.clipboard?.write === "function"
      ) {
        try {
          const blobPromise = urlPromise.then((url) => new Blob([url], { type: "text/plain" }));
          await navigator.clipboard.write([new ClipboardItem({ "text/plain": blobPromise })]);
          copiedViaClipboardItem = true;
        } catch {
          copiedViaClipboardItem = false;
        }
      }
      const registrationUrl = await urlPromise;
      setSessionRegistrationUrls((current) => ({ ...current, [invitation.id]: registrationUrl }));
      if (copiedViaClipboardItem) {
        markInvitationCopied(invitation.id);
        return;
      }
      await writeInvitationUrlToClipboard(registrationUrl, invitation.id);
    } catch (caught) {
      if (caught instanceof UnsafeRegistrationUrlError) {
        setError("邀请码注册链接响应不安全，已阻止复制。请撤销后重新创建。");
      } else {
        setError(administrationError(caught));
      }
    } finally {
      setCopyingInvitationId(null);
    }
  }

  async function copyRegistrationUrl() {
    if (oneTimeRegistrationUrl === null) return;
    try {
      await navigator.clipboard.writeText(oneTimeRegistrationUrl);
      if (oneTimeRegistrationInvitationId !== null) {
        markInvitationCopied(oneTimeRegistrationInvitationId);
      }
      setCopyMessage("注册链接已复制。请通过可信渠道发给受邀成员。");
    } catch {
      setCopyMessage("浏览器未允许自动复制，请手动选择并复制完整链接。");
    }
  }

  async function revoke(invitation: InvitationSummary) {
    if (submitting || invitation.status !== "ACTIVE" || !canManageInvitations) return;
    if (!window.confirm(`确定撤销邀请码“${invitation.masked_hint}”吗？撤销后无法恢复。`)) return;
    setSubmitting(true);
    setError(null);
    try {
      const revoked = await revokeInvitation(invitation.id);
      setInvitations((current) => current.map((item) => (
        item.id === revoked.id ? revoked : item
      )));
      setSessionRegistrationUrls((current) => {
        if (!(revoked.id in current)) return current;
        const next = { ...current };
        delete next[revoked.id];
        return next;
      });
      if (oneTimeRegistrationInvitationId === revoked.id) {
        setOneTimeRegistrationUrl(null);
        setOneTimeRegistrationInvitationId(null);
        setCopyMessage(null);
      }
    } catch (caught) {
      setError(administrationError(caught));
    } finally {
      setSubmitting(false);
    }
  }

  async function disable(user: ManagedUser) {
    if (submitting || !canManageUsers || user.is_installation_owner || user.status === "DISABLED") {
      return;
    }
    if (!window.confirm(`确定停用“${user.username}”吗？其现有会话会立即失效。`)) {
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const disabled = await disableManagedUser(user.id);
      setUsers((current) => current.map((item) => (
        item.id === disabled.id ? disabled : item
      )));
    } catch (caught) {
      setError(administrationError(caught));
    } finally {
      setSubmitting(false);
    }
  }

  if (loading) return <p className="setup-message" role="status">正在读取管理权限和列表…</p>;
  if (authorizationResolved && !canManageUsers && !canManageInvitations) {
    return (
      <section className="settings-card administration-denied" role="alert">
        <h2>没有管理权限</h2>
        <p>当前账号不能查看或管理成员与邀请码。</p>
      </section>
    );
  }

  const showInvitations = section === "all" || section === "invitations";
  const showUsers = section === "all" || section === "users";

  return (
    <div className="user-admin-stack">
      {showInvitations && canManageInvitations ? (
        <section className="admin-section invitation-create-card">
          <div className="admin-section-heading">
            <div>
              <h3>创建单次邀请码</h3>
              <p>新成员会固定加入当前文库并成为普通成员。邀请码在有效期内可随时从下方列表重新复制。</p>
            </div>
          </div>
          <form className="user-create-form invitation-create-inline" onSubmit={submitInvitation}>
            <label>
              <span>有效期</span>
              <select
                disabled={submitting}
                onChange={(event) => setExpiresInSeconds(Number(event.target.value))}
                value={expiresInSeconds}
              >
                {EXPIRATION_OPTIONS.map((option) => (
                  <option key={option.seconds} value={option.seconds}>{option.label}</option>
                ))}
              </select>
            </label>
            <button disabled={submitting} type="submit">
              {submitting ? "正在创建…" : "创建邀请码"}
            </button>
          </form>

          {oneTimeRegistrationUrl !== null ? (
            <aside className="one-time-invitation" aria-live="polite">
              <strong>现在复制完整注册链接</strong>
              <p>未兑换且未过期前，也可随时在下方邀请码列表中点击复制图标重新复制。</p>
              <div>
                <input
                  aria-label="完整注册链接"
                  onFocus={(event) => event.currentTarget.select()}
                  readOnly
                  value={oneTimeRegistrationUrl}
                />
                <button onClick={() => void copyRegistrationUrl()} type="button">复制链接</button>
              </div>
              {copyMessage !== null ? <small role="status">{copyMessage}</small> : null}
            </aside>
          ) : null}
        </section>
      ) : null}

      {showInvitations && canManageInvitations ? (
        <section className="admin-section invitation-list-card">
          <div className="invitation-section-heading">
            <div>
              <h3>邀请码记录</h3>
              <p>可随时点击有效邀请码旁的复制图标重新复制注册链接；兑换或撤销后自动失效。</p>
            </div>
            <small>{invitations.length} 条</small>
          </div>
          {invitations.length === 0 ? (
            <p className="invitation-empty">尚未创建邀请码。</p>
          ) : (
            <div className="invitation-table-shell">
              <table className="invitation-table">
                <thead>
                  <tr>
                    <th scope="col">邀请码</th>
                    <th scope="col">状态</th>
                    <th scope="col">创建时间</th>
                    <th scope="col">到期时间</th>
                    <th scope="col">兑换时间</th>
                    <th scope="col">兑换用户</th>
                    <th className="invitation-action-column" scope="col">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {invitations.map((invitation) => {
                    const redeemedText = redeemedBy(invitation);
                    const disabledTooltip = DISABLED_REVOKE_TOOLTIPS[invitation.status];
                    const canCopy = invitation.status === "ACTIVE" && (
                      Boolean(invitation.can_copy) || invitation.id in sessionRegistrationUrls
                    );
                    const isCopied = copiedInvitationId === invitation.id;
                    const copyTooltip = copyButtonTooltip(invitation, canCopy, isCopied);
                    const revokeButton = (
                      <button
                        className="invitation-revoke-button"
                        disabled={submitting || invitation.status !== "ACTIVE"}
                        onClick={() => void revoke(invitation)}
                        type="button"
                      >
                        撤销
                      </button>
                    );
                    return (
                      <tr data-status={invitation.status} key={invitation.id}>
                        <td className="invitation-code-cell">
                          <div className="invitation-code-wrap">
                            <code title={invitation.masked_hint}>{invitation.masked_hint}</code>
                            <span
                              className="invitation-copy-tooltip"
                              data-copied={isCopied ? "true" : undefined}
                              data-tooltip={copyTooltip}
                            >
                              <button
                                aria-label={copyTooltip}
                                className="invitation-copy-button"
                                data-copied={isCopied ? "true" : undefined}
                                disabled={submitting || copyingInvitationId !== null || !canCopy}
                                onClick={() => void copyInvitation(invitation)}
                                type="button"
                              >
                                {isCopied ? <CheckIcon /> : <CopyIcon />}
                              </button>
                            </span>
                          </div>
                        </td>
                        <td>
                          <span className="invitation-status" data-status={invitation.status}>
                            {INVITATION_STATUS_LABELS[invitation.status]}
                          </span>
                        </td>
                        <td className="invitation-time-cell">{formatDate(invitation.created_at)}</td>
                        <td className="invitation-time-cell">{formatDate(invitation.expires_at)}</td>
                        <td className="invitation-time-cell">{formatDate(invitation.redeemed_at)}</td>
                        <td className="invitation-user-cell" title={redeemedText}>{redeemedText}</td>
                        <td className="invitation-action-cell">
                          {disabledTooltip === undefined ? (
                            revokeButton
                          ) : (
                            <span
                              aria-label={disabledTooltip}
                              className="invitation-revoke-tooltip"
                              data-tooltip={disabledTooltip}
                            >
                              {revokeButton}
                            </span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : null}

      {showUsers && canManageUsers ? (
        <section className="admin-section managed-users-card">
          <div className="invitation-section-heading">
            <div>
              <h3>当前文库用户</h3>
            </div>
            <small>{users.length} 人</small>
          </div>
          {users.length === 0 ? (
            <p className="invitation-empty">当前没有可显示的用户。</p>
          ) : (
            <div className="invitation-table-shell managed-user-table-shell">
              <table className="invitation-table managed-user-table">
                <thead>
                  <tr>
                    <th scope="col">用户名</th>
                    <th scope="col">显示名称</th>
                    <th scope="col">注册时间</th>
                    <th scope="col">论文数量</th>
                    <th scope="col">最后访问</th>
                    <th scope="col">用户状态</th>
                    <th className="invitation-action-column" scope="col">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((user) => {
                    const disableTooltip = disabledUserTooltip(user);
                    const disableButton = (
                      <button
                        className="invitation-revoke-button"
                        disabled={submitting || user.is_installation_owner || user.status === "DISABLED"}
                        onClick={() => void disable(user)}
                        type="button"
                      >
                        停用
                      </button>
                    );
                    return (
                      <tr data-status={user.status} key={user.id}>
                        <td className="managed-user-username-cell" title={user.username}>
                          <strong>{user.username}</strong>
                        </td>
                        <td className="managed-user-display-cell" title={user.display_name}>
                          {user.display_name}
                        </td>
                        <td className="invitation-time-cell">{formatDateDay(user.created_at)}</td>
                        <td className="managed-user-count-cell">{user.paper_count}</td>
                        <td className="invitation-time-cell">{formatDateDay(user.last_active_at)}</td>
                        <td>
                          <span className="managed-user-status" data-status={user.status}>
                            {user.status === "ACTIVE" ? "使用中" : "已停用"}
                          </span>
                        </td>
                        <td className="invitation-action-cell">
                          {disableTooltip === undefined ? (
                            disableButton
                          ) : (
                            <span
                              aria-label={disableTooltip}
                              className="invitation-revoke-tooltip"
                              data-tooltip={disableTooltip}
                            >
                              {disableButton}
                            </span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : null}
      {error !== null ? <p className="setup-error administration-error" role="alert">{error}</p> : null}
    </div>
  );
}
