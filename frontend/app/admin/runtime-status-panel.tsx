"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiRequestError,
  getAdminRuntime,
  getAdminTasks,
  getAdminWorkerTasks,
  startAdminWorker,
  stopAdminWorker,
  updateAdminWorkerConcurrency,
  type AdminRuntimeSnapshot,
  type AdminSystemLoadSample,
  type AdminTaskStatus,
  type AdminTasksPage,
  type AdminWorkerItem,
  type AdminWorkerStatus,
  type AdminWorkerTasksPage,
} from "../api";

const POLL_INTERVAL_MS = 5000;
const TASKS_PAGE_SIZE = 15;
const WORKER_TASKS_PAGE_SIZE = 15;

const WORKER_STATUS_LABELS: Record<AdminWorkerStatus, string> = {
  STARTING: "启动中",
  IDLE: "空闲 (idle)",
  WORKING: "工作中 (working)",
  DRAINING: "停止中",
  STOPPED: "已停止",
  STALE: "心跳超时",
};

const TASK_STATUS_LABELS: Record<AdminTaskStatus, string> = {
  QUEUED: "排队中",
  RUNNING: "运行中",
  SUCCEEDED: "成功",
  FAILED: "失败",
  CANCELLED: "已取消",
};

const TASK_STATUS_FILTERS: Array<{ value: AdminTaskStatus | null; label: string }> = [
  { value: null, label: "全部" },
  { value: "RUNNING", label: "运行中" },
  { value: "QUEUED", label: "排队中" },
  { value: "SUCCEEDED", label: "成功" },
  { value: "FAILED", label: "失败" },
  { value: "CANCELLED", label: "已取消" },
];

const TASK_TYPE_LABELS: Record<string, string> = {
  FETCH_METADATA: "抓取元数据",
  FETCH_SOURCE: "下载源码",
  PARSE_SOURCE: "解析论文",
  RENDER_TABLE: "渲染表格",
  RENDER_FIGURE: "渲染图片",
  RENDER_LATEX_BLOCK: "渲染公式块",
  RENDER_LATEX_FORMULA: "渲染公式",
  TRANSLATE_BLOCK: "翻译段落",
  ANSWER_QUESTION: "论文问答",
  PLAN_PAPER_MAP: "生成图谱",
  ANSWER_MAP_QUESTION: "图谱问答",
  REPAIR_RENDER: "修复渲染",
};

function runtimeError(error: unknown): string {
  if (!(error instanceof ApiRequestError)) return "暂时无法获取服务器运行状态，请稍后重试。";
  if (error.status === 401) return "登录会话已失效，请重新登录。";
  if (error.status === 403) return "当前账号没有查看或操作运行状态的权限。";
  if (error.status === 404) return "目标 Worker 不存在或已经退出。";
  if (error.status === 409) return "已达到允许同时运行的 Worker 数量上限。";
  if (error.status === 503) return "当前运行方式未启用进程监督器，暂无法动态启停 Worker。";
  return "运行状态操作失败，请稍后重试。";
}

function formatDateTime(value: string | null): string {
  if (value === null) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "—";
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  const hours = String(date.getHours()).padStart(2, "0");
  const minutes = String(date.getMinutes()).padStart(2, "0");
  const seconds = String(date.getSeconds()).padStart(2, "0");
  return `${year}/${month}/${day} ${hours}:${minutes}:${seconds}`;
}

function formatShortTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "";
  const hours = String(date.getHours()).padStart(2, "0");
  const minutes = String(date.getMinutes()).padStart(2, "0");
  const seconds = String(date.getSeconds()).padStart(2, "0");
  return `${hours}:${minutes}:${seconds}`;
}

function formatRelativeTime(value: string | null): string {
  if (value === null) return "暂无记录";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "暂无记录";
  const diffSeconds = Math.max(0, Math.floor((Date.now() - date.valueOf()) / 1000));
  if (diffSeconds < 45) return "刚刚";
  if (diffSeconds < 3600) return `${Math.floor(diffSeconds / 60)} 分钟前`;
  if (diffSeconds < 86400) return `${Math.floor(diffSeconds / 3600)} 小时前`;
  return `${Math.floor(diffSeconds / 86400)} 天前`;
}

function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days > 0) return `${days} 天 ${hours} 小时`;
  if (hours > 0) return `${hours} 小时 ${minutes} 分钟`;
  if (minutes > 0) return `${minutes} 分钟 ${secs} 秒`;
  return `${secs} 秒`;
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  const digits = value >= 100 || index === 0 ? 0 : value >= 10 ? 1 : 2;
  return `${value.toFixed(digits)} ${units[index]}`;
}

function shortWorkerId(workerId: string): string {
  if (workerId.length <= 14) return workerId;
  return `${workerId.slice(0, 8)}…${workerId.slice(-4)}`;
}

function workerStopTooltip(worker: AdminWorkerItem, managed: boolean): string | undefined {
  if (worker.can_stop) return undefined;
  if (!managed) return "当前运行方式不支持远程关闭 Worker";
  if (worker.status === "DRAINING") return "该 Worker 正在优雅停止中";
  if (worker.status === "STOPPED") return "该 Worker 已停止";
  return "当前无法关闭该 Worker";
}

function workerStatusText(worker: AdminWorkerItem): string {
  if (worker.status === "WORKING") {
    return `${WORKER_STATUS_LABELS.WORKING} · ${worker.active_tasks}/${worker.task_capacity}`;
  }
  return WORKER_STATUS_LABELS[worker.status];
}

function workerTaskSummary(taskTypes: string[]): string | null {
  if (taskTypes.length === 0) return null;
  return taskTypes.map((item) => TASK_TYPE_LABELS[item] ?? item).join("、");
}

function formatDurationMs(durationMs: number | null): string {
  if (durationMs === null || !Number.isFinite(durationMs)) return "—";
  if (durationMs < 1000) return `${Math.max(0, Math.round(durationMs))} ms`;
  if (durationMs < 60_000) return `${(durationMs / 1000).toFixed(1)} s`;
  const totalSeconds = Math.floor(durationMs / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}m ${seconds}s`;
}

function formatTaskPaperLabel(
  arxivId: string | null,
  arxivVersion: string | null,
  paperTitle: string | null,
): { code: string | null; title: string } {
  const code = arxivId ? `${arxivId}${arxivVersion ?? ""}` : null;
  const title = paperTitle?.trim() || code || "系统/未关联论文";
  return { code, title };
}

type ParsedAdminTaskError = {
  kind: "balance" | "rate" | "auth" | "safety" | "request" | "upstream" | "network" | "other";
  badge: string;
  meta: string | null;
  rawMessage: string | null;
  fullText: string;
};

const BALANCE_ERROR_PATTERN =
  /余额不足|无可用资源包|资源包已耗尽|欠费|请充值|额度不足|配额不足|额度已用完|code=111[23]\b|insufficient[_ ]?(?:quota|balance|user_quota)|credit balance is too low|billing[_ ]hard[_ ]limit|exceeded your current quota|arrearage|HTTP 402\b/i;

function parseAdminTaskError(
  errorCode: string | null,
  errorMessage: string | null,
): ParsedAdminTaskError | null {
  if (!errorCode && !errorMessage) return null;
  const normalizedCode = (errorCode ?? "").trim().toUpperCase();
  const message = (errorMessage ?? "").trim();
  const fullText = errorCode && message ? `${errorCode}: ${message}` : (message || errorCode || "");

  const providerMsgMatch = /Provider message:\s*(.+)$/i.exec(message);
  const rawMessage = providerMsgMatch ? providerMsgMatch[1].trim() : (message || null);

  const httpMatch = /HTTP (\d{3})/i.exec(message);
  const codeMatch = /\bcode=([A-Za-z0-9_.-]+)/i.exec(message);
  const metaParts: string[] = [];
  if (httpMatch) metaParts.push(`HTTP ${httpMatch[1]}`);
  if (codeMatch) metaParts.push(`code=${codeMatch[1]}`);
  const meta = metaParts.length > 0 ? metaParts.join(" · ") : null;

  if (normalizedCode === "INSUFFICIENT_BALANCE" || BALANCE_ERROR_PATTERN.test(message)) {
    return { kind: "balance", badge: "余额不足", meta, rawMessage, fullText };
  }
  if (normalizedCode === "CONTENT_REJECTED" || codeMatch?.[1] === "1301") {
    return { kind: "safety", badge: "内容拦截", meta, rawMessage, fullText };
  }
  if (normalizedCode === "RATE_LIMIT") {
    return { kind: "rate", badge: "速率限制", meta, rawMessage, fullText };
  }
  if (normalizedCode === "AUTHENTICATION") {
    return { kind: "auth", badge: "鉴权失败", meta, rawMessage, fullText };
  }
  if (normalizedCode === "REQUEST_REJECTED") {
    return { kind: "request", badge: "请求被拒", meta, rawMessage, fullText };
  }
  if (normalizedCode === "PROVIDER_5XX") {
    return { kind: "upstream", badge: "服务商异常", meta, rawMessage, fullText };
  }
  if (normalizedCode === "TIMEOUT" || normalizedCode === "NETWORK") {
    return {
      kind: "network",
      badge: normalizedCode === "TIMEOUT" ? "请求超时" : "网络错误",
      meta,
      rawMessage,
      fullText,
    };
  }
  return {
    kind: "other",
    badge: errorCode?.trim() || "执行失败",
    meta,
    rawMessage,
    fullText,
  };
}

function AdminTaskErrorCell({
  errorCode,
  errorMessage,
}: {
  errorCode: string | null;
  errorMessage: string | null;
}) {
  const parsed = parseAdminTaskError(errorCode, errorMessage);
  if (parsed === null) {
    return <td className="admin-task-error-cell"><span className="admin-task-muted">—</span></td>;
  }
  const hasExtraDiagnostic = parsed.rawMessage !== null && parsed.fullText !== parsed.rawMessage;
  return (
    <td className="admin-task-error-cell" title={parsed.fullText}>
      <div className="admin-task-error-stack">
        <div className="admin-task-error-head">
          <span className="admin-task-error-badge" data-kind={parsed.kind}>
            {parsed.badge}
          </span>
          {parsed.meta ? <span className="admin-task-error-meta">{parsed.meta}</span> : null}
        </div>
        {parsed.rawMessage ? (
          <div className="admin-task-error-raw">{parsed.rawMessage}</div>
        ) : null}
        {hasExtraDiagnostic ? (
          <details className="admin-task-error-details">
            <summary>完整原始错误</summary>
            <pre>{parsed.fullText}</pre>
          </details>
        ) : null}
      </div>
    </td>
  );
}

function clampPercent(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(100, value));
}

function ServerLoadChart({ history }: { history: AdminSystemLoadSample[] }) {
  const [hoveredIndex, setHoveredIndex] = useState<number | null>(null);
  const width = 720;
  const height = 200;
  const padLeft = 36;
  const padRight = 14;
  const padTop = 14;
  const padBottom = 26;
  const plotWidth = width - padLeft - padRight;
  const plotHeight = height - padTop - padBottom;

  const samples = history;
  const count = samples.length;

  function xFor(index: number): number {
    if (count <= 1) return padLeft + plotWidth / 2;
    return padLeft + (index / (count - 1)) * plotWidth;
  }

  function yFor(percent: number): number {
    return padTop + (1 - clampPercent(percent) / 100) * plotHeight;
  }

  const cpuPoints = samples.map((sample, index) => ({
    x: xFor(index),
    y: yFor(sample.cpu_percent),
  }));
  const memPoints = samples.map((sample, index) => ({
    x: xFor(index),
    y: yFor(sample.memory_percent),
  }));

  function linePath(points: Array<{ x: number; y: number }>): string {
    if (points.length === 0) return "";
    if (points.length === 1) {
      const p = points[0];
      return `M ${padLeft} ${p.y.toFixed(1)} L ${(padLeft + plotWidth).toFixed(1)} ${p.y.toFixed(1)}`;
    }
    return points
      .map((point, index) => `${index === 0 ? "M" : "L"} ${point.x.toFixed(1)} ${point.y.toFixed(1)}`)
      .join(" ");
  }

  function areaPath(points: Array<{ x: number; y: number }>): string {
    if (points.length === 0) return "";
    const baseline = (padTop + plotHeight).toFixed(1);
    if (points.length === 1) {
      const y = points[0].y.toFixed(1);
      return `M ${padLeft} ${baseline} L ${padLeft} ${y} L ${(padLeft + plotWidth).toFixed(1)} ${y} L ${(padLeft + plotWidth).toFixed(1)} ${baseline} Z`;
    }
    const line = linePath(points);
    const firstX = points[0].x.toFixed(1);
    const lastX = points[points.length - 1].x.toFixed(1);
    return `${line} L ${lastX} ${baseline} L ${firstX} ${baseline} Z`;
  }

  const activeIndex = hoveredIndex !== null && hoveredIndex < count ? hoveredIndex : null;
  const activeSample = activeIndex !== null ? samples[activeIndex] : null;
  const xTickIndices = count <= 1
    ? (count === 1 ? [0] : [])
    : Array.from(new Set([0, Math.floor((count - 1) / 2), count - 1]));

  return (
    <div
      className="runtime-chart-frame"
      onMouseLeave={() => setHoveredIndex(null)}
    >
      <svg
        aria-label="服务器运行负载趋势图"
        className="runtime-chart-svg"
        role="img"
        viewBox={`0 0 ${width} ${height}`}
      >
        <defs>
          <linearGradient id="runtime-cpu-fill" x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" stopColor="#1e4d37" stopOpacity="0.22" />
            <stop offset="100%" stopColor="#1e4d37" stopOpacity="0.01" />
          </linearGradient>
          <linearGradient id="runtime-mem-fill" x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" stopColor="#315f7a" stopOpacity="0.18" />
            <stop offset="100%" stopColor="#315f7a" stopOpacity="0.01" />
          </linearGradient>
        </defs>

        {[0, 25, 50, 75, 100].map((tick) => {
          const y = yFor(tick);
          return (
            <g key={tick}>
              <line
                className="runtime-chart-grid"
                x1={padLeft}
                x2={width - padRight}
                y1={y}
                y2={y}
              />
              <text
                className="runtime-chart-axis"
                textAnchor="end"
                x={padLeft - 6}
                y={y + 3.5}
              >
                {tick}%
              </text>
            </g>
          );
        })}

        {count > 0 ? (
          <>
            <path d={areaPath(memPoints)} fill="url(#runtime-mem-fill)" />
            <path d={areaPath(cpuPoints)} fill="url(#runtime-cpu-fill)" />
            <path className="runtime-chart-line-mem" d={linePath(memPoints)} fill="none" />
            <path className="runtime-chart-line-cpu" d={linePath(cpuPoints)} fill="none" />
          </>
        ) : null}

        {xTickIndices.map((idx) => (
          <text
            className="runtime-chart-axis"
            key={idx}
            textAnchor={idx === 0 ? "start" : idx === count - 1 ? "end" : "middle"}
            x={xFor(idx)}
            y={height - 6}
          >
            {formatShortTime(samples[idx].timestamp)}
          </text>
        ))}

        {activeIndex !== null && activeSample !== null ? (
          <g>
            <line
              className="runtime-chart-crosshair"
              x1={xFor(activeIndex)}
              x2={xFor(activeIndex)}
              y1={padTop}
              y2={padTop + plotHeight}
            />
            <circle
              className="runtime-chart-dot-mem"
              cx={memPoints[activeIndex].x}
              cy={memPoints[activeIndex].y}
              r="4"
            />
            <circle
              className="runtime-chart-dot-cpu"
              cx={cpuPoints[activeIndex].x}
              cy={cpuPoints[activeIndex].y}
              r="4.5"
            />
          </g>
        ) : null}

        {samples.map((sample, index) => {
          const step = count <= 1 ? plotWidth : plotWidth / (count - 1);
          const x = count <= 1 ? padLeft : Math.max(padLeft, xFor(index) - step / 2);
          const sliceWidth = count <= 1 ? plotWidth : Math.min(step, width - padRight - x);
          return (
            <rect
              fill="transparent"
              height={plotHeight}
              key={`${sample.timestamp}-${index}`}
              onMouseEnter={() => setHoveredIndex(index)}
              width={Math.max(4, sliceWidth)}
              x={x}
              y={padTop}
            />
          );
        })}
      </svg>

      {activeSample !== null ? (
        <div className="runtime-chart-readout" role="status">
          <strong>{formatShortTime(activeSample.timestamp)}</strong>
          <span>CPU {activeSample.cpu_percent.toFixed(1)}%</span>
          <span>内存 {activeSample.memory_percent.toFixed(1)}%</span>
          <span>Load {activeSample.load_1m.toFixed(2)}</span>
          <span>任务 {activeSample.running_tasks} 运行 / {activeSample.queued_tasks} 排队</span>
          <span>Worker {activeSample.active_workers}</span>
        </div>
      ) : null}
    </div>
  );
}

export function RuntimeStatusPanel() {
  const [snapshot, setSnapshot] = useState<AdminRuntimeSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [startingWorker, setStartingWorker] = useState(false);
  const [stoppingWorkerId, setStoppingWorkerId] = useState<string | null>(null);
  const [concurrencyDraft, setConcurrencyDraft] = useState<number | null>(null);
  const [savingConcurrency, setSavingConcurrency] = useState(false);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [selectedWorkerId, setSelectedWorkerId] = useState<string | null>(null);
  const [workerTasks, setWorkerTasks] = useState<AdminWorkerTasksPage | null>(null);
  const [workerTasksPage, setWorkerTasksPage] = useState(1);
  const [workerTasksLoading, setWorkerTasksLoading] = useState(false);
  const [workerTasksError, setWorkerTasksError] = useState<string | null>(null);

  const [tasksPageData, setTasksPageData] = useState<AdminTasksPage | null>(null);
  const [tasksPage, setTasksPage] = useState(1);
  const [taskStatusFilter, setTaskStatusFilter] = useState<AdminTaskStatus | null>(null);
  const [tasksLoading, setTasksLoading] = useState(true);
  const [tasksError, setTasksError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const workerDetailRef = useRef<HTMLElement | null>(null);

  const loadTasks = useCallback(
    async (page: number, statusFilter: AdminTaskStatus | null, showLoading = false) => {
      if (showLoading) setTasksLoading(true);
      try {
        const next = await getAdminTasks({
          page,
          pageSize: TASKS_PAGE_SIZE,
          status: statusFilter,
        });
        if (!mountedRef.current) return;
        setTasksPageData(next);
        setTasksError(null);
      } catch (caught) {
        if (!mountedRef.current) return;
        setTasksError(runtimeError(caught));
      } finally {
        if (mountedRef.current) setTasksLoading(false);
      }
    },
    [],
  );

  const loadWorkerTasks = useCallback(
    async (workerId: string, page: number, showLoading = false) => {
      if (showLoading) setWorkerTasksLoading(true);
      try {
        const next = await getAdminWorkerTasks(workerId, page, WORKER_TASKS_PAGE_SIZE);
        if (!mountedRef.current) return;
        setWorkerTasks(next);
        setWorkerTasksError(null);
      } catch (caught) {
        if (!mountedRef.current) return;
        setWorkerTasksError(runtimeError(caught));
      } finally {
        if (mountedRef.current) setWorkerTasksLoading(false);
      }
    },
    [],
  );

  const loadRuntime = useCallback(async (manual = false) => {
    if (manual) setRefreshing(true);
    try {
      const next = await getAdminRuntime();
      if (!mountedRef.current) return;
      setSnapshot(next);
      setError(null);
    } catch (caught) {
      if (!mountedRef.current) return;
      setError(runtimeError(caught));
    } finally {
      if (!mountedRef.current) return;
      setLoading(false);
      if (manual) setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    void loadRuntime(false);
    return () => {
      mountedRef.current = false;
    };
  }, [loadRuntime]);

  useEffect(() => {
    void loadTasks(tasksPage, taskStatusFilter, false);
  }, [loadTasks, tasksPage, taskStatusFilter]);

  useEffect(() => {
    if (selectedWorkerId === null) {
      setWorkerTasks(null);
      setWorkerTasksError(null);
      setWorkerTasksLoading(false);
      return;
    }
    void loadWorkerTasks(selectedWorkerId, workerTasksPage, true);
  }, [loadWorkerTasks, selectedWorkerId, workerTasksPage]);

  useEffect(() => {
    const interval = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void loadRuntime(false);
        void loadTasks(tasksPage, taskStatusFilter, false);
        if (selectedWorkerId !== null) {
          void loadWorkerTasks(selectedWorkerId, workerTasksPage, false);
        }
      }
    }, POLL_INTERVAL_MS);
    return () => {
      window.clearInterval(interval);
    };
  }, [
    loadRuntime,
    loadTasks,
    loadWorkerTasks,
    selectedWorkerId,
    taskStatusFilter,
    tasksPage,
    workerTasksPage,
  ]);

  function handleSelectWorker(workerId: string, scrollIntoView = false) {
    if (selectedWorkerId === workerId) {
      if (!scrollIntoView) {
        setSelectedWorkerId(null);
      } else {
        workerDetailRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      return;
    }
    setSelectedWorkerId(workerId);
    setWorkerTasksPage(1);
    if (scrollIntoView) {
      window.setTimeout(() => {
        workerDetailRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }, 40);
    }
  }

  async function handleManualRefresh() {
    await Promise.all([
      loadRuntime(true),
      loadTasks(tasksPage, taskStatusFilter, false),
      selectedWorkerId !== null
        ? loadWorkerTasks(selectedWorkerId, workerTasksPage, false)
        : Promise.resolve(),
    ]);
  }

  async function handleStartWorker() {
    if (startingWorker) return;
    setStartingWorker(true);
    setError(null);
    setActionNotice(null);
    try {
      const created = await startAdminWorker();
      if (!mountedRef.current) return;
      setSnapshot((current) => {
        if (current === null) return current;
        const withoutDup = current.workers.items.filter(
          (item) => item.worker_id !== created.worker.worker_id,
        );
        return {
          ...current,
          workers: {
            ...current.workers,
            items: [...withoutDup, created.worker],
          },
        };
      });
      setActionNotice(`已启动新 Worker（${shortWorkerId(created.worker.worker_id)}），正在完成运行环境校验…`);
    } catch (caught) {
      if (!mountedRef.current) return;
      setError(runtimeError(caught));
    } finally {
      if (mountedRef.current) setStartingWorker(false);
    }
  }

  async function handleStopWorker(worker: AdminWorkerItem) {
    if (!worker.can_stop || stoppingWorkerId !== null) return;
    const activeCount = snapshot?.workers.items.filter(
      (item) => item.can_stop && item.status !== "DRAINING" && item.status !== "STOPPED",
    ).length ?? 0;
    const warning = activeCount <= 1
      ? `“${shortWorkerId(worker.worker_id)}”是当前最后一个运行中的 Worker，关闭后后台论文解析与翻译任务将暂停，直到再次启动新 Worker。确定关闭吗？`
      : `确定关闭 Worker “${shortWorkerId(worker.worker_id)}”吗？系统会在排空在途任务后退出该进程。`;
    if (!window.confirm(warning)) return;

    setStoppingWorkerId(worker.worker_id);
    setError(null);
    setActionNotice(null);
    try {
      const updated = await stopAdminWorker(worker.worker_id);
      if (!mountedRef.current) return;
      setSnapshot((current) => {
        if (current === null) return current;
        return {
          ...current,
          workers: {
            ...current.workers,
            items: current.workers.items.map((item) => (
              item.worker_id === updated.worker.worker_id ? updated.worker : item
            )),
          },
        };
      });
      setActionNotice(`已向 Worker（${shortWorkerId(worker.worker_id)}）发送优雅关闭指令。`);
    } catch (caught) {
      if (!mountedRef.current) return;
      setError(runtimeError(caught));
    } finally {
      if (mountedRef.current) setStoppingWorkerId(null);
    }
  }

  async function handleSaveConcurrency() {
    if (savingConcurrency || snapshot === null) return;
    const min = snapshot.workers.min_llm_concurrency ?? 1;
    const max = snapshot.workers.max_llm_concurrency ?? 8;
    const rawTarget = concurrencyDraft ?? (snapshot.workers.llm_concurrency ?? 1);
    const target = Math.max(min, Math.min(max, Math.round(rawTarget)));
    setSavingConcurrency(true);
    setError(null);
    setActionNotice(null);
    try {
      const updated = await updateAdminWorkerConcurrency(target);
      if (!mountedRef.current) return;
      setSnapshot((current) => {
        if (current === null) return current;
        return {
          ...current,
          workers: {
            ...current.workers,
            llm_concurrency: updated.llm_concurrency,
            min_llm_concurrency: updated.min_llm_concurrency,
            max_llm_concurrency: updated.max_llm_concurrency,
          },
        };
      });
      setConcurrencyDraft(null);
      setActionNotice(
        `已将每 Worker API 并发线程数调整为 ${updated.llm_concurrency}，运行中的 Worker 将在数秒内自动生效（无需重启）。`,
      );
    } catch (caught) {
      if (!mountedRef.current) return;
      setError(runtimeError(caught));
    } finally {
      if (mountedRef.current) setSavingConcurrency(false);
    }
  }

  if (loading && snapshot === null) {
    return <p className="setup-message" role="status">正在读取服务器运行状态与 Worker 列表…</p>;
  }

  if (snapshot === null) {
    return (
      <section className="settings-card administration-denied" role="alert">
        <h3>无法加载运行状态</h3>
        <p>{error ?? "暂时无法获取服务器运行状态，请稍后重试。"}</p>
      </section>
    );
  }

  const { overview, system_load: systemLoad, workers, jobs, scheduler } = snapshot;
  const activeQueuedLanes = scheduler?.active_queued_lanes ?? 0;
  const queuedJobs = jobs.QUEUED ?? 0;
  const runningJobs = jobs.RUNNING ?? 0;
  const succeededJobs = jobs.SUCCEEDED ?? 0;
  const failedJobs = jobs.FAILED ?? 0;
  const workingWorkers = workers.items.filter((item) => item.status === "WORKING").length;
  const idleWorkers = workers.items.filter((item) => item.status === "IDLE").length;
  const aliveWorkers = workers.items.filter((item) => item.status !== "STOPPED").length;
  const maxWorkersReached = workers.managed && workers.max_workers > 0 && aliveWorkers >= workers.max_workers;
  const minConcurrency = workers.min_llm_concurrency ?? 1;
  const maxConcurrency = workers.max_llm_concurrency ?? 8;
  const currentConcurrency = workers.llm_concurrency ?? 1;
  const effectiveConcurrencyDraft = concurrencyDraft ?? currentConcurrency;
  const concurrencyDirty = effectiveConcurrencyDraft !== currentConcurrency;

  return (
    <div className="runtime-status-stack">
      <div className="runtime-toolbar">
        <div className="runtime-live-indicator">
          <span className="runtime-live-dot" aria-hidden="true" />
          <span>每 5 秒自动刷新</span>
          <span className="runtime-toolbar-sep" aria-hidden="true">·</span>
          <span>安装状态：{snapshot.installation_state}</span>
          {systemLoad !== null ? (
            <>
              <span className="runtime-toolbar-sep" aria-hidden="true">·</span>
              <span>已运行 {formatDuration(systemLoad.uptime_seconds)}</span>
            </>
          ) : null}
        </div>
        <button
          className="runtime-refresh-button"
          disabled={refreshing}
          onClick={() => void handleManualRefresh()}
          type="button"
        >
          {refreshing ? "刷新中…" : "立即刷新"}
        </button>
      </div>

      <section aria-label="系统概览仪表大屏" className="runtime-kpi-grid">
        <article className="runtime-kpi-card">
          <span className="runtime-kpi-label">已有论文总数</span>
          <strong className="runtime-kpi-value">{overview.total_papers}</strong>
          <small className="runtime-kpi-meta">
            已就绪 {overview.ready_papers} · 处理中 {overview.processing_papers}
            {overview.failed_papers > 0 ? ` · 失败 ${overview.failed_papers}` : ""}
          </small>
        </article>

        <article className="runtime-kpi-card">
          <span className="runtime-kpi-label">Annotation 总数</span>
          <strong className="runtime-kpi-value">{overview.total_annotations}</strong>
          <small className="runtime-kpi-meta">
            含 {overview.total_annotation_comments} 条标注回复
          </small>
        </article>

        <article className="runtime-kpi-card">
          <span className="runtime-kpi-label">用户总数</span>
          <strong className="runtime-kpi-value">{overview.total_users}</strong>
          <small className="runtime-kpi-meta">
            使用中 {overview.active_users} · 已停用 {overview.disabled_users}
          </small>
        </article>

        <article className="runtime-kpi-card">
          <span className="runtime-kpi-label">最近一次活跃操作</span>
          <strong
            className="runtime-kpi-value runtime-kpi-value-time"
            title={overview.last_activity ? formatDateTime(overview.last_activity.at) : undefined}
          >
            {overview.last_activity ? formatRelativeTime(overview.last_activity.at) : "暂无"}
          </strong>
          <small className="runtime-kpi-meta">
            {overview.last_activity
              ? `${overview.last_activity.actor_username ? `${overview.last_activity.actor_username} · ` : ""}${overview.last_activity.summary}`
              : "尚无用户操作记录"}
          </small>
        </article>
      </section>

      <div className="runtime-queue-strip">
        <span>任务队列</span>
        <strong>排队 {queuedJobs}</strong>
        <strong>运行中 {runningJobs}</strong>
        <span>已完成 {succeededJobs}</span>
        {failedJobs > 0 ? <span className="runtime-queue-failed">失败 {failedJobs}</span> : null}
        <span
          className="runtime-queue-policy"
          title="按用户公平排队（Fair Queuing）：多用户同时提交大批量任务时，按个人队列交替调度队头任务，避免先到用户独占 Worker"
        >
          调度：按用户公平轮询{activeQueuedLanes > 0 ? ` · ${activeQueuedLanes} 路队列` : ""}
        </span>
        <span className="runtime-queue-spacer" />
        <span>Worker：{workers.items.length} 个（工作中 {workingWorkers} / 空闲 {idleWorkers}）</span>
      </div>

      {systemLoad !== null ? (
        <section className="admin-section runtime-load-card">
          <div className="runtime-load-header">
            <div>
              <h3>服务器运行负载</h3>
              <p>
                {systemLoad.cpu_count} 核 CPU · Load Average {systemLoad.load_1m.toFixed(2)} / {systemLoad.load_5m.toFixed(2)} / {systemLoad.load_15m.toFixed(2)}
              </p>
            </div>
            <div className="runtime-chart-legend">
              <span className="runtime-legend-item">
                <i className="runtime-legend-swatch runtime-legend-cpu" aria-hidden="true" />
                CPU {systemLoad.cpu_percent.toFixed(1)}%
              </span>
              <span className="runtime-legend-item">
                <i className="runtime-legend-swatch runtime-legend-mem" aria-hidden="true" />
                内存 {systemLoad.memory_percent.toFixed(1)}%
              </span>
            </div>
          </div>

          <ServerLoadChart history={systemLoad.history} />

          <div className="runtime-resource-grid">
            <div className="runtime-resource-item">
              <div className="runtime-resource-top">
                <span>CPU 使用率</span>
                <strong>{systemLoad.cpu_percent.toFixed(1)}%</strong>
              </div>
              <div className="runtime-meter">
                <span style={{ width: `${clampPercent(systemLoad.cpu_percent)}%` }} />
              </div>
              <small>1m / 5m / 15m 负载：{systemLoad.load_1m.toFixed(2)} / {systemLoad.load_5m.toFixed(2)} / {systemLoad.load_15m.toFixed(2)}</small>
            </div>

            <div className="runtime-resource-item">
              <div className="runtime-resource-top">
                <span>内存占用</span>
                <strong>{systemLoad.memory_percent.toFixed(1)}%</strong>
              </div>
              <div className="runtime-meter runtime-meter-mem">
                <span style={{ width: `${clampPercent(systemLoad.memory_percent)}%` }} />
              </div>
              <small>
                {formatBytes(systemLoad.memory_used_bytes)} / {formatBytes(systemLoad.memory_total_bytes)}
                {systemLoad.container_memory_bytes !== null
                  ? `（容器 ${formatBytes(systemLoad.container_memory_bytes)}）`
                  : ""}
              </small>
            </div>

            <div className="runtime-resource-item">
              <div className="runtime-resource-top">
                <span>存储空间</span>
                <strong>{systemLoad.disk_percent.toFixed(1)}%</strong>
              </div>
              <div className="runtime-meter runtime-meter-disk">
                <span style={{ width: `${clampPercent(systemLoad.disk_percent)}%` }} />
              </div>
              <small>{formatBytes(systemLoad.disk_used_bytes)} / {formatBytes(systemLoad.disk_total_bytes)}</small>
            </div>
          </div>
        </section>
      ) : null}

      <section className="admin-section worker-launch-card">
        <div className="worker-launch-inline">
          <div>
            <h3>启动后台 Worker</h3>
            <p>
              支持多次点击启动多个并发 Worker，共同处理论文解析、LaTeX 渲染与翻译任务。
              {workers.managed
                ? ` 当前运行 ${aliveWorkers} / ${workers.max_workers} 个。`
                : " 当前运行环境未接入进程监督器，仅支持只读监控。"}
            </p>
          </div>
          <button
            className="worker-start-button"
            disabled={!workers.managed || startingWorker || maxWorkersReached}
            onClick={() => void handleStartWorker()}
            type="button"
          >
            {startingWorker ? "正在启动…" : "启动新 Worker"}
          </button>
        </div>

        <div className="worker-concurrency-row">
          <div className="worker-concurrency-copy">
            <label className="worker-concurrency-label" htmlFor="worker-llm-concurrency-input">
              每 Worker API 并发线程数
            </label>
            <p>
              控制单个 Worker 同时发起的 LLM API 调用线程数（默认 1，可调范围 {minConcurrency}–{maxConcurrency}）。调低可减少触发服务商速率限制，保存后运行中的 Worker 无需重启即可在数秒内热生效。
            </p>
          </div>
          <div className="worker-concurrency-controls">
            <div
              aria-label="每 Worker API 并发线程数"
              className="worker-concurrency-stepper"
              role="group"
            >
              <button
                aria-label="减少每 Worker API 并发线程数"
                className="worker-stepper-button"
                disabled={savingConcurrency || effectiveConcurrencyDraft <= minConcurrency}
                onClick={() => setConcurrencyDraft(Math.max(minConcurrency, effectiveConcurrencyDraft - 1))}
                type="button"
              >
                −
              </button>
              <input
                aria-label="每 Worker API 并发线程数"
                className="worker-concurrency-input"
                disabled={savingConcurrency}
                id="worker-llm-concurrency-input"
                max={maxConcurrency}
                min={minConcurrency}
                onChange={(event) => {
                  const parsed = Number.parseInt(event.target.value, 10);
                  if (Number.isFinite(parsed)) {
                    setConcurrencyDraft(Math.max(minConcurrency, Math.min(maxConcurrency, parsed)));
                  }
                }}
                type="number"
                value={effectiveConcurrencyDraft}
              />
              <button
                aria-label="增加每 Worker API 并发线程数"
                className="worker-stepper-button"
                disabled={savingConcurrency || effectiveConcurrencyDraft >= maxConcurrency}
                onClick={() => setConcurrencyDraft(Math.min(maxConcurrency, effectiveConcurrencyDraft + 1))}
                type="button"
              >
                +
              </button>
            </div>
            <button
              className="worker-concurrency-save"
              disabled={savingConcurrency || !concurrencyDirty}
              onClick={() => void handleSaveConcurrency()}
              type="button"
            >
              {savingConcurrency ? "保存中…" : "应用并发"}
            </button>
          </div>
        </div>

        {actionNotice !== null ? (
          <p className="worker-action-notice" role="status">{actionNotice}</p>
        ) : null}
      </section>

      <section className="admin-section worker-list-card">
        <div className="invitation-section-heading">
          <div>
            <h3>Worker 列表</h3>
            <p>每个后台 Worker 独立领取任务并定期上报心跳，点击任意 Worker 可查看其执行过的全部任务明细。</p>
          </div>
          <small>{workers.items.length} 个</small>
        </div>

        {workers.items.length === 0 ? (
          <p className="invitation-empty">当前没有运行中的 Worker，点击上方「启动新 Worker」即可拉起。</p>
        ) : (
          <div className="invitation-table-shell">
            <table className="invitation-table worker-table">
              <thead>
                <tr>
                  <th scope="col">Worker ID</th>
                  <th scope="col">状态</th>
                  <th scope="col">成功/失败/总任务</th>
                  <th scope="col">已启动时间</th>
                  <th scope="col">最近工作时间</th>
                  <th className="invitation-action-column" scope="col">操作</th>
                </tr>
              </thead>
              <tbody>
                {workers.items.map((worker) => {
                  const stopTooltip = workerStopTooltip(worker, workers.managed);
                  const currentTasks = workerTaskSummary(worker.current_task_types);
                  const isSelected = selectedWorkerId === worker.worker_id;
                  const stopButton = (
                    <button
                      className="invitation-revoke-button"
                      disabled={!worker.can_stop || stoppingWorkerId !== null}
                      onClick={(event) => {
                        event.stopPropagation();
                        void handleStopWorker(worker);
                      }}
                      type="button"
                    >
                      {stoppingWorkerId === worker.worker_id ? "关闭中…" : "关闭"}
                    </button>
                  );
                  return (
                    <tr
                      className="worker-row-clickable"
                      data-selected={isSelected ? "true" : "false"}
                      data-status={worker.status}
                      key={worker.worker_id}
                      onClick={() => handleSelectWorker(worker.worker_id)}
                    >
                      <td className="worker-id-cell" title={`点击查看 Worker ${worker.worker_id} 的任务明细`}>
                        <div className="worker-id-wrap">
                          <button
                            aria-expanded={isSelected}
                            className="worker-id-link"
                            onClick={(event) => {
                              event.stopPropagation();
                              handleSelectWorker(worker.worker_id);
                            }}
                            type="button"
                          >
                            <code>{shortWorkerId(worker.worker_id)}</code>
                          </button>
                          {worker.pid !== null ? (
                            <span className="worker-pid-badge">PID {worker.pid}</span>
                          ) : null}
                        </div>
                      </td>
                      <td>
                        <span
                          className="worker-status"
                          data-status={worker.status}
                          title={currentTasks ?? undefined}
                        >
                          {workerStatusText(worker)}
                        </span>
                      </td>
                      <td
                        className="worker-stats-cell"
                        title={`成功 ${worker.succeeded_tasks} · 失败 ${worker.failed_tasks} · 总任务 ${worker.total_tasks}`}
                      >
                        <span className="worker-stat-triad">
                          <strong className="worker-stat-succeeded">{worker.succeeded_tasks}</strong>
                          <span className="worker-stat-sep">/</span>
                          <strong className="worker-stat-failed">{worker.failed_tasks}</strong>
                          <span className="worker-stat-sep">/</span>
                          <strong className="worker-stat-total">{worker.total_tasks}</strong>
                        </span>
                      </td>
                      <td className="invitation-time-cell">{formatDateTime(worker.started_at)}</td>
                      <td className="invitation-time-cell">
                        {worker.last_work_at !== null ? formatDateTime(worker.last_work_at) : "暂无"}
                      </td>
                      <td
                        className="invitation-action-cell"
                        onClick={(event) => event.stopPropagation()}
                      >
                        {stopTooltip === undefined ? (
                          stopButton
                        ) : (
                          <span
                            aria-label={stopTooltip}
                            className="invitation-revoke-tooltip"
                            data-tooltip={stopTooltip}
                          >
                            {stopButton}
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

      {selectedWorkerId !== null ? (() => {
        const activeWorker = workers.items.find((item) => item.worker_id === selectedWorkerId) ?? null;
        const stats = workerTasks?.stats ?? (activeWorker
          ? {
            succeeded_tasks: activeWorker.succeeded_tasks,
            failed_tasks: activeWorker.failed_tasks,
            running_tasks: activeWorker.running_tasks,
            total_tasks: activeWorker.total_tasks,
          }
          : { succeeded_tasks: 0, failed_tasks: 0, running_tasks: 0, total_tasks: 0 });
        return (
          <section
            aria-label="Worker 任务明细"
            className="admin-section worker-detail-card"
            ref={workerDetailRef}
          >
            <div className="worker-detail-header">
              <div>
                <div className="worker-detail-title-row">
                  <h3>Worker 任务明细</h3>
                  <code className="worker-detail-id" title={selectedWorkerId}>{selectedWorkerId}</code>
                  {activeWorker !== null ? (
                    <span className="worker-status" data-status={activeWorker.status}>
                      {workerStatusText(activeWorker)}
                    </span>
                  ) : (
                    <span className="worker-status" data-status="STOPPED">历史 Worker</span>
                  )}
                </div>
                <div className="worker-detail-stats-bar">
                  <span className="worker-detail-stat-pill worker-stat-succeeded">
                    成功 {stats.succeeded_tasks}
                  </span>
                  <span className="worker-detail-stat-pill worker-stat-failed">
                    失败 {stats.failed_tasks}
                  </span>
                  <span className="worker-detail-stat-pill worker-stat-total">
                    总任务 {stats.total_tasks}
                  </span>
                  {stats.running_tasks > 0 ? (
                    <span className="worker-detail-stat-pill worker-stat-running">
                      进行中 {stats.running_tasks}
                    </span>
                  ) : null}
                </div>
              </div>
              <button
                className="runtime-refresh-button"
                onClick={() => setSelectedWorkerId(null)}
                type="button"
              >
                收起明细
              </button>
            </div>

            {workerTasksError !== null ? (
              <p className="setup-error administration-error" role="alert">{workerTasksError}</p>
            ) : workerTasksLoading && workerTasks === null ? (
              <p className="invitation-empty" role="status">正在加载该 Worker 的任务执行记录…</p>
            ) : workerTasks === null || workerTasks.items.length === 0 ? (
              <p className="invitation-empty">该 Worker 尚未处理过任何任务。</p>
            ) : (
              <>
                <div className="invitation-table-shell">
                  <table className="invitation-table admin-task-table">
                    <thead>
                      <tr>
                        <th scope="col">任务类型</th>
                        <th scope="col">所属论文</th>
                        <th scope="col">状态</th>
                        <th scope="col">尝试</th>
                        <th scope="col">开始时间</th>
                        <th scope="col">耗时</th>
                        <th scope="col">错误信息</th>
                      </tr>
                    </thead>
                    <tbody>
                      {workerTasks.items.map((item) => {
                        const paper = formatTaskPaperLabel(
                          item.arxiv_id,
                          item.arxiv_version,
                          item.paper_title,
                        );
                        return (
                          <tr data-status={item.status} key={item.id}>
                            <td className="admin-task-type-cell" title={item.task_type}>
                              <strong>{TASK_TYPE_LABELS[item.task_type] ?? item.task_type}</strong>
                            </td>
                            <td className="admin-task-paper-cell" title={paper.title}>
                              {paper.code !== null ? (
                                <span className="admin-task-arxiv">{paper.code}</span>
                              ) : null}
                              <span className="admin-task-paper-title">{paper.title}</span>
                            </td>
                            <td>
                              <span className="admin-task-status" data-status={item.status}>
                                {TASK_STATUS_LABELS[item.status] ?? item.status}
                              </span>
                            </td>
                            <td className="admin-task-num-cell">#{item.attempt_number}</td>
                            <td className="invitation-time-cell">{formatDateTime(item.started_at)}</td>
                            <td className="admin-task-num-cell">{formatDurationMs(item.duration_ms)}</td>
                            <AdminTaskErrorCell
                              errorCode={item.error_code}
                              errorMessage={item.error_message}
                            />
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>

                {workerTasks.total > WORKER_TASKS_PAGE_SIZE ? (
                  <div className="admin-pagination">
                    <span className="admin-pagination-summary">
                      共 {workerTasks.total} 条 · 第 {workerTasks.page} / {workerTasks.total_pages} 页
                    </span>
                    <div className="admin-pagination-actions">
                      <button
                        className="runtime-refresh-button"
                        disabled={workerTasks.page <= 1}
                        onClick={() => setWorkerTasksPage((p) => Math.max(1, p - 1))}
                        type="button"
                      >
                        上一页
                      </button>
                      <button
                        className="runtime-refresh-button"
                        disabled={workerTasks.page >= workerTasks.total_pages}
                        onClick={() => setWorkerTasksPage((p) => Math.min(workerTasks.total_pages, p + 1))}
                        type="button"
                      >
                        下一页
                      </button>
                    </div>
                  </div>
                ) : null}
              </>
            )}
          </section>
        );
      })() : null}

      <section aria-label="后台任务列表" className="admin-section admin-task-list-card">
        <div className="invitation-section-heading">
          <div>
            <h3>任务列表</h3>
            <p>查看全部后台任务的最新状态与执行详情（按时间倒序排列）。</p>
          </div>
          <small>共 {tasksPageData?.total ?? 0} 条</small>
        </div>

        <div className="admin-task-filter-bar" role="group" aria-label="按任务状态筛选">
          {TASK_STATUS_FILTERS.map((option) => {
            const count = option.value === null
              ? Object.values(tasksPageData?.status_counts ?? {}).reduce((sum, n) => sum + n, 0)
              : (tasksPageData?.status_counts[option.value] ?? 0);
            const active = taskStatusFilter === option.value;
            return (
              <button
                aria-pressed={active}
                className="admin-task-filter-pill"
                data-active={active ? "true" : "false"}
                key={option.label}
                onClick={() => {
                  setTaskStatusFilter(option.value);
                  setTasksPage(1);
                }}
                type="button"
              >
                <span>{option.label}</span>
                <strong>{count}</strong>
              </button>
            );
          })}
        </div>

        {tasksError !== null ? (
          <p className="setup-error administration-error" role="alert">{tasksError}</p>
        ) : tasksLoading && tasksPageData === null ? (
          <p className="invitation-empty" role="status">正在加载后台任务列表…</p>
        ) : tasksPageData === null || tasksPageData.items.length === 0 ? (
          <p className="invitation-empty">当前筛选条件下暂无任务记录。</p>
        ) : (
          <>
            <div className="invitation-table-shell">
              <table className="invitation-table admin-task-table">
                <thead>
                  <tr>
                    <th scope="col">任务类型</th>
                    <th scope="col">所属论文</th>
                    <th scope="col">状态</th>
                    <th scope="col">执行 Worker</th>
                    <th scope="col">尝试</th>
                    <th scope="col">时间 / 耗时</th>
                    <th scope="col">错误信息</th>
                  </tr>
                </thead>
                <tbody>
                  {tasksPageData.items.map((task) => {
                    const paper = formatTaskPaperLabel(
                      task.arxiv_id,
                      task.arxiv_version,
                      task.paper_title,
                    );
                    const primaryTime = task.finished_at ?? task.started_at ?? task.created_at;
                    return (
                      <tr data-status={task.status} key={task.id}>
                        <td className="admin-task-type-cell" title={`${task.task_type} (${task.id})`}>
                          <strong>{TASK_TYPE_LABELS[task.task_type] ?? task.task_type}</strong>
                        </td>
                        <td className="admin-task-paper-cell" title={paper.title}>
                          {paper.code !== null ? (
                            <span className="admin-task-arxiv">{paper.code}</span>
                          ) : null}
                          <span className="admin-task-paper-title">{paper.title}</span>
                        </td>
                        <td>
                          <span className="admin-task-status" data-status={task.status}>
                            {TASK_STATUS_LABELS[task.status] ?? task.status}
                          </span>
                        </td>
                        <td className="worker-id-cell">
                          {task.worker_id !== null ? (
                            <button
                              className="worker-id-link"
                              onClick={() => handleSelectWorker(task.worker_id!, true)}
                              title={`点击查看 Worker ${task.worker_id} 的全部任务`}
                              type="button"
                            >
                              <code>{shortWorkerId(task.worker_id)}</code>
                            </button>
                          ) : (
                            <span className="admin-task-muted">—</span>
                          )}
                        </td>
                        <td className="admin-task-num-cell">
                          {task.attempt_count}/{task.max_attempts}
                        </td>
                        <td className="invitation-time-cell">
                          <div className="admin-task-time-stack">
                            <span>{formatDateTime(primaryTime)}</span>
                            {task.duration_ms !== null ? (
                              <small>{formatDurationMs(task.duration_ms)}</small>
                            ) : null}
                          </div>
                        </td>
                        <AdminTaskErrorCell
                          errorCode={task.error_code}
                          errorMessage={task.error_message}
                        />
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="admin-pagination">
              <span className="admin-pagination-summary">
                共 {tasksPageData.total} 条 · 第 {tasksPageData.page} / {tasksPageData.total_pages} 页
              </span>
              <div className="admin-pagination-actions">
                <button
                  className="runtime-refresh-button"
                  disabled={tasksPageData.page <= 1}
                  onClick={() => setTasksPage(1)}
                  type="button"
                >
                  首页
                </button>
                <button
                  className="runtime-refresh-button"
                  disabled={tasksPageData.page <= 1}
                  onClick={() => setTasksPage((p) => Math.max(1, p - 1))}
                  type="button"
                >
                  上一页
                </button>
                <button
                  className="runtime-refresh-button"
                  disabled={tasksPageData.page >= tasksPageData.total_pages}
                  onClick={() => setTasksPage((p) => Math.min(tasksPageData.total_pages, p + 1))}
                  type="button"
                >
                  下一页
                </button>
                <button
                  className="runtime-refresh-button"
                  disabled={tasksPageData.page >= tasksPageData.total_pages}
                  onClick={() => setTasksPage(tasksPageData.total_pages)}
                  type="button"
                >
                  末页
                </button>
              </div>
            </div>
          </>
        )}
      </section>

      {error !== null ? <p className="setup-error administration-error" role="alert">{error}</p> : null}
    </div>
  );
}
