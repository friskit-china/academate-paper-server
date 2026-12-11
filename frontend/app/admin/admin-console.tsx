"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ApiRequestError, getWebSessionStatus } from "../api";
import { UserAdministrationPanel } from "../users/user-administration-panel";
import { RuntimeStatusPanel } from "./runtime-status-panel";

export type AdminTabId = "runtime" | "users" | "invitations";

export type AdminTabDefinition = Readonly<{
  id: AdminTabId;
  label: string;
  subtitle: string;
}>;

export const ADMIN_TABS: readonly AdminTabDefinition[] = [
  {
    id: "runtime",
    label: "运行状态",
    subtitle: "查看系统核心指标、服务器运行负载与后台 Worker 进程管理。",
  },
  {
    id: "users",
    label: "用户管理",
    subtitle: "查看当前工作区成员账号，或停用不再需要的成员。",
  },
  {
    id: "invitations",
    label: "邀请码管理",
    subtitle: "按有效期创建单次注册邀请码，查看兑换记录或撤销未使用邀请。",
  },
] as const;

function RuntimeTabIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 20 20" fill="none">
      <path
        d="M2.75 11h3.1l2.15-5.25 3.4 8.5 2.15-4.75h3.7"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="1.6"
      />
    </svg>
  );
}

function UsersTabIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 20 20" fill="none">
      <path
        d="M7.5 9.5a3 3 0 1 0 0-6 3 3 0 0 0 0 6Zm6 1a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5ZM2.75 16.25c0-2.35 2.13-4.25 4.75-4.25s4.75 1.9 4.75 4.25M12.75 12.2c1.82.22 3.5 1.48 3.5 3.3"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="1.6"
      />
    </svg>
  );
}

function InvitationsTabIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 20 20" fill="none">
      <path
        d="M3.5 6.5A1.5 1.5 0 0 1 5 5h10a1.5 1.5 0 0 1 1.5 1.5v2a1.5 1.5 0 0 0 0 3v2A1.5 1.5 0 0 1 15 15H5a1.5 1.5 0 0 1-1.5-1.5v-2a1.5 1.5 0 0 0 0-3v-2ZM9.5 5v10"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="1.6"
      />
    </svg>
  );
}

function accessErrorMessage(error: unknown): string {
  if (!(error instanceof ApiRequestError)) return "暂时无法验证管理权限，请稍后重试。";
  if (error.status === 401) return "登录会话已失效，请重新登录。";
  if (error.status === 403) return "当前账号没有后台管理权限。";
  return "暂时无法读取管理权限，请稍后重试。";
}

export function AdminConsole() {
  const [activeTab, setActiveTab] = useState<AdminTabId>("runtime");
  const [canManageUsers, setCanManageUsers] = useState(false);
  const [canManageInvitations, setCanManageInvitations] = useState(false);
  const [authorizationResolved, setAuthorizationResolved] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void getWebSessionStatus()
      .then((session) => {
        if (cancelled) return;
        setCanManageUsers(session.can_manage_users);
        setCanManageInvitations(session.can_manage_invitations);
        if (!session.can_manage_users && session.can_manage_invitations) {
          setActiveTab("invitations");
        }
        setAuthorizationResolved(true);
        setError(null);
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setCanManageUsers(false);
        setCanManageInvitations(false);
        setError(accessErrorMessage(caught));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (loading) {
    return (
      <div className="admin-console-page">
        <p className="setup-message" role="status">正在验证后台管理权限…</p>
      </div>
    );
  }

  if (error !== null) {
    return (
      <div className="admin-console-page">
        <section className="settings-card administration-denied" role="alert">
          <h1>无法进入后台管理</h1>
          <p>{error}</p>
        </section>
      </div>
    );
  }

  const canManageAdministration = canManageUsers || canManageInvitations;

  if (authorizationResolved && !canManageAdministration) {
    return (
      <div className="admin-console-page">
        <section className="settings-card administration-denied" role="alert">
          <h1>没有管理权限</h1>
          <p>当前账号不能访问多用户后台管理页面，请返回文库继续阅读。</p>
          <p>
            <Link className="admin-denied-back" href="/library">返回文库</Link>
          </p>
        </section>
      </div>
    );
  }

  const visibleTabs = ADMIN_TABS.filter((tab) => (
    tab.id === "invitations" ? canManageInvitations : canManageUsers
  ));
  const currentTab = visibleTabs.find((tab) => tab.id === activeTab) ?? visibleTabs[0];

  return (
    <div className="admin-console-page">
      <div className="admin-split-view">
        <aside aria-label="后台管理导航" className="admin-sidebar">
          <div className="admin-sidebar-header">
            <p className="eyebrow">多用户部署</p>
            <h1>后台管理</h1>
          </div>
          <div
            aria-label="后台管理菜单"
            aria-orientation="vertical"
            className="admin-tab-list"
            role="tablist"
          >
            {visibleTabs.map((tab) => {
              const selected = tab.id === currentTab.id;
              return (
                <button
                  aria-controls={`admin-panel-${tab.id}`}
                  aria-selected={selected}
                  className={`admin-tab-button${selected ? " is-active" : ""}`}
                  id={`admin-tab-${tab.id}`}
                  key={tab.id}
                  onClick={() => setActiveTab(tab.id)}
                  role="tab"
                  type="button"
                >
                  <span className="admin-tab-icon" aria-hidden="true">
                    {tab.id === "runtime"
                      ? <RuntimeTabIcon />
                      : tab.id === "users"
                        ? <UsersTabIcon />
                        : <InvitationsTabIcon />}
                  </span>
                  <span className="admin-tab-label">{tab.label}</span>
                </button>
              );
            })}
          </div>
          <div className="admin-sidebar-footer">
            <Link className="admin-back-link" href="/library">← 返回文库</Link>
          </div>
        </aside>

        <section
          aria-labelledby={`admin-tab-${currentTab.id}`}
          className="admin-content-pane"
          id={`admin-panel-${currentTab.id}`}
          role="tabpanel"
        >
          <header className="admin-pane-header">
            <h2>{currentTab.label}</h2>
            <p>{currentTab.subtitle}</p>
          </header>
          {currentTab.id === "runtime" ? (
            <RuntimeStatusPanel />
          ) : (
            <UserAdministrationPanel section={currentTab.id} />
          )}
        </section>
      </div>
    </div>
  );
}
