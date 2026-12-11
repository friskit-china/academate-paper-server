"""Workspace overview metrics and live worker pool status aggregation."""

from __future__ import annotations

from datetime import UTC, datetime
from math import ceil
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.application.settings import WORKER_LLM_CONCURRENCY_MAX, WORKER_LLM_CONCURRENCY_MIN
from app.domain.enums import ProcessingHealth, ProcessingStage, TaskStatus
from app.domain.worker_runtime import WorkerHeartbeat, WorkerRuntimeState
from app.infrastructure.db.audit_models import AuditEventModel
from app.infrastructure.db.client_models import ClientSessionModel
from app.infrastructure.db.models import (
    AnnotationCommentModel,
    AnnotationModel,
    LibraryItemModel,
    PaperModel,
    ProcessingTaskModel,
    UserModel,
    WebSessionModel,
    WorkerTaskExecutionModel,
    WorkspaceInvitationModel,
    WorkspaceMembershipModel,
)
from app.infrastructure.db.sync_models import ReadingStateModel
from app.infrastructure.worker_pool_control import (
    ManagedWorkerProcess,
    WorkerPoolControlClient,
)
from app.infrastructure.worker_runtime import DatabaseWorkerHeartbeatStore

_AUDIT_OPERATION_LABELS: dict[str, str] = {
    "POST create_invitation": "创建邀请码",
    "POST copy_invitation": "复制邀请码链接",
    "POST revoke_invitation": "撤销邀请码",
    "POST disable_managed_user": "停用成员账号",
    "PUT roles": "更新成员角色",
    "PATCH user_status": "更新成员状态",
    "POST start_admin_worker": "启动新 Worker",
    "POST stop_admin_worker": "关闭 Worker",
    "PUT update_admin_worker_concurrency": "调整 Worker API 并发数",
    "POST create_annotation": "新增标注",
    "PATCH update_annotation": "更新标注",
    "DELETE delete_annotation": "删除标注",
    "POST create_comment": "发表标注回复",
    "POST import_paper": "导入论文",
    "POST create_library_import": "导入论文",
    "POST create_library": "新建文库",
    "POST create_session": "客户端登录",
    "POST register_session": "邀请注册",
    "POST login": "网页登录",
    "POST retry_failed_paper": "重试论文任务",
    "POST processing_command": "发起论文处理",
    "POST translate_remaining_paper": "发起论文翻译",
    "POST generate_visual_map": "生成论文图谱",
}


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    normalized = _as_utc(value)
    return normalized.isoformat() if normalized is not None else None


def _duration_ms(started_at: datetime | None, finished_at: datetime | None) -> int | None:
    start = _as_utc(started_at)
    finish = _as_utc(finished_at)
    if start is None or finish is None:
        return None
    return max(0, int((finish - start).total_seconds() * 1000))


def _empty_worker_task_stats() -> dict[str, int]:
    return {
        "succeeded_tasks": 0,
        "failed_tasks": 0,
        "running_tasks": 0,
        "total_tasks": 0,
    }


def load_worker_task_stats(
    session: Session,
    worker_ids: list[str] | set[str],
) -> dict[str, dict[str, int]]:
    normalized = sorted({worker_id for worker_id in worker_ids if worker_id})
    if not normalized:
        return {}
    rows = session.execute(
        select(
            WorkerTaskExecutionModel.worker_id,
            WorkerTaskExecutionModel.status,
            func.count(),
        )
        .where(WorkerTaskExecutionModel.worker_id.in_(normalized))
        .group_by(WorkerTaskExecutionModel.worker_id, WorkerTaskExecutionModel.status)
    ).all()
    stats: dict[str, dict[str, int]] = {
        worker_id: _empty_worker_task_stats() for worker_id in normalized
    }
    for worker_id, status_value, count in rows:
        bucket = stats.setdefault(str(worker_id), _empty_worker_task_stats())
        n = int(count)
        bucket["total_tasks"] += n
        status_str = str(status_value)
        if status_str == TaskStatus.SUCCEEDED.value:
            bucket["succeeded_tasks"] += n
        elif status_str == TaskStatus.FAILED.value:
            bucket["failed_tasks"] += n
        elif status_str == TaskStatus.RUNNING.value:
            bucket["running_tasks"] += n
    return stats


def _describe_audit_operation(operation: str) -> str:
    if operation in _AUDIT_OPERATION_LABELS:
        return _AUDIT_OPERATION_LABELS[operation]
    lowered = operation.lower()
    if "worker" in lowered:
        return "Worker 管理操作"
    if "invitation" in lowered:
        return "邀请码管理"
    if "annotation" in lowered or "comment" in lowered:
        return "标注操作"
    if "paper" in lowered or "import" in lowered:
        return "论文操作"
    if "library" in lowered:
        return "文库操作"
    if "user" in lowered or "role" in lowered:
        return "用户管理"
    if "session" in lowered or "login" in lowered or "register" in lowered:
        return "账号会话操作"
    if "setting" in lowered or "credential" in lowered:
        return "偏好与凭据更新"
    return "系统操作"


def collect_workspace_overview(
    session: Session,
    *,
    workspace_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = now or datetime.now(UTC)
    paper_rows = session.execute(
        select(PaperModel.processing_stage, PaperModel.processing_health, func.count())
        .join(LibraryItemModel, LibraryItemModel.paper_id == PaperModel.id)
        .where(LibraryItemModel.workspace_id == workspace_id)
        .group_by(PaperModel.processing_stage, PaperModel.processing_health)
    ).all()
    ready_stages = {
        ProcessingStage.READING_READY.value,
        ProcessingStage.SEMANTIC_READY.value,
        ProcessingStage.KNOWLEDGE_READY.value,
    }
    total_papers = 0
    ready_papers = 0
    failed_papers = 0
    for stage, health, count in paper_rows:
        n = int(count)
        total_papers += n
        if str(health) == ProcessingHealth.FAILED.value:
            failed_papers += n
        elif str(stage) in ready_stages:
            ready_papers += n
    processing_papers = max(0, total_papers - ready_papers - failed_papers)

    total_annotations = int(
        session.scalar(
            select(func.count())
            .select_from(AnnotationModel)
            .where(
                AnnotationModel.workspace_id == workspace_id,
                AnnotationModel.deleted_at.is_(None),
            )
        )
        or 0
    )
    total_annotation_comments = int(
        session.scalar(
            select(func.count())
            .select_from(AnnotationCommentModel)
            .where(
                AnnotationCommentModel.workspace_id == workspace_id,
                AnnotationCommentModel.deleted_at.is_(None),
            )
        )
        or 0
    )

    user_rows = session.execute(
        select(UserModel.status, func.count())
        .join(WorkspaceMembershipModel, WorkspaceMembershipModel.user_id == UserModel.id)
        .where(WorkspaceMembershipModel.workspace_id == workspace_id)
        .group_by(UserModel.status)
    ).all()
    user_status_counts = {str(status): int(count) for status, count in user_rows}
    active_users = user_status_counts.get("ACTIVE", 0)
    disabled_users = user_status_counts.get("DISABLED", 0)
    total_users = sum(user_status_counts.values())

    active_invitations = int(
        session.scalar(
            select(func.count())
            .select_from(WorkspaceInvitationModel)
            .where(
                WorkspaceInvitationModel.workspace_id == workspace_id,
                WorkspaceInvitationModel.redeemed_at.is_(None),
                WorkspaceInvitationModel.revoked_at.is_(None),
                WorkspaceInvitationModel.expires_at > current,
            )
        )
        or 0
    )

    candidates: list[tuple[datetime, str | None, str]] = []

    latest_audit = session.execute(
        select(AuditEventModel.created_at, AuditEventModel.actor_user_id, AuditEventModel.operation)
        .where(AuditEventModel.workspace_id == workspace_id)
        .order_by(AuditEventModel.created_at.desc(), AuditEventModel.id.desc())
        .limit(1)
    ).first()
    if latest_audit is not None and latest_audit[0] is not None:
        audit_at = _as_utc(latest_audit[0])
        if audit_at is not None:
            candidates.append(
                (audit_at, latest_audit[1], _describe_audit_operation(str(latest_audit[2])))
            )

    latest_annotation = session.execute(
        select(AnnotationModel.updated_at, AnnotationModel.creator_user_id)
        .where(
            AnnotationModel.workspace_id == workspace_id,
            AnnotationModel.deleted_at.is_(None),
        )
        .order_by(AnnotationModel.updated_at.desc())
        .limit(1)
    ).first()
    if latest_annotation is not None and latest_annotation[0] is not None:
        annotation_at = _as_utc(latest_annotation[0])
        if annotation_at is not None:
            candidates.append((annotation_at, latest_annotation[1], "标注更新"))

    latest_comment = session.execute(
        select(AnnotationCommentModel.updated_at, AnnotationCommentModel.creator_user_id)
        .where(
            AnnotationCommentModel.workspace_id == workspace_id,
            AnnotationCommentModel.deleted_at.is_(None),
        )
        .order_by(AnnotationCommentModel.updated_at.desc())
        .limit(1)
    ).first()
    if latest_comment is not None and latest_comment[0] is not None:
        comment_at = _as_utc(latest_comment[0])
        if comment_at is not None:
            candidates.append((comment_at, latest_comment[1], "标注回复"))

    latest_reading = session.execute(
        select(ReadingStateModel.updated_at, ReadingStateModel.user_id)
        .join(LibraryItemModel, LibraryItemModel.id == ReadingStateModel.library_item_id)
        .where(LibraryItemModel.workspace_id == workspace_id)
        .order_by(ReadingStateModel.updated_at.desc())
        .limit(1)
    ).first()
    if latest_reading is not None and latest_reading[0] is not None:
        reading_at = _as_utc(latest_reading[0])
        if reading_at is not None:
            candidates.append((reading_at, latest_reading[1], "阅读进度更新"))

    latest_paper_import = session.scalar(
        select(func.max(LibraryItemModel.created_at)).where(
            LibraryItemModel.workspace_id == workspace_id
        )
    )
    if latest_paper_import is not None:
        import_at = _as_utc(latest_paper_import)
        if import_at is not None:
            candidates.append((import_at, None, "添加论文"))

    latest_client_session = session.execute(
        select(ClientSessionModel.last_seen_at, ClientSessionModel.user_id)
        .where(ClientSessionModel.active_workspace_id == workspace_id)
        .order_by(ClientSessionModel.last_seen_at.desc())
        .limit(1)
    ).first()
    if latest_client_session is not None and latest_client_session[0] is not None:
        seen_at = _as_utc(latest_client_session[0])
        if seen_at is not None:
            candidates.append((seen_at, latest_client_session[1], "会话活跃"))

    latest_web_session = session.execute(
        select(WebSessionModel.created_at, WebSessionModel.user_id)
        .where(WebSessionModel.active_workspace_id == workspace_id)
        .order_by(WebSessionModel.created_at.desc())
        .limit(1)
    ).first()
    if latest_web_session is not None and latest_web_session[0] is not None:
        login_at = _as_utc(latest_web_session[0])
        if login_at is not None:
            candidates.append((login_at, latest_web_session[1], "网页登录"))

    last_activity: dict[str, Any] | None = None
    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        latest_at, actor_user_id, summary = candidates[0]
        actor_username: str | None = None
        if actor_user_id is not None:
            user = session.get(UserModel, actor_user_id)
            if user is not None:
                actor_username = user.username
        last_activity = {
            "at": latest_at.isoformat(),
            "actor_username": actor_username,
            "summary": summary,
        }

    return {
        "total_papers": total_papers,
        "ready_papers": ready_papers,
        "processing_papers": processing_papers,
        "failed_papers": failed_papers,
        "total_annotations": total_annotations,
        "total_annotation_comments": total_annotation_comments,
        "total_users": total_users,
        "active_users": active_users,
        "disabled_users": disabled_users,
        "active_invitations": active_invitations,
        "last_activity": last_activity,
    }


def _derive_worker_status(
    *,
    process: ManagedWorkerProcess | None,
    heartbeat: WorkerHeartbeat | None,
    running_task_count: int,
    now: datetime,
    stale_after_seconds: float,
) -> str:
    if process is not None and process.stopping:
        return "DRAINING"
    if heartbeat is not None:
        age = (now - heartbeat.observed_at.astimezone(UTC)).total_seconds()
        if heartbeat.state is WorkerRuntimeState.DRAINING:
            return "DRAINING"
        if heartbeat.state in {WorkerRuntimeState.STOPPED, WorkerRuntimeState.DRAIN_TIMEOUT}:
            return "STOPPED"
        if heartbeat.state is WorkerRuntimeState.STARTING:
            return "STARTING"
        if heartbeat.state is WorkerRuntimeState.READY:
            if age > stale_after_seconds:
                return "STALE"
            if heartbeat.active_tasks > 0 or running_task_count > 0:
                return "WORKING"
            return "IDLE"
    if process is not None:
        return "STARTING"
    return "STALE"


def serialize_managed_worker(
    process: ManagedWorkerProcess,
    *,
    heartbeat: WorkerHeartbeat | None = None,
    current_task_types: list[str] | None = None,
    task_stats: dict[str, int] | None = None,
    default_capacity: int = 1,
    now: datetime | None = None,
    stale_after_seconds: float = 15.0,
) -> dict[str, Any]:
    current = now or datetime.now(UTC)
    task_types = current_task_types or []
    stats = task_stats or _empty_worker_task_stats()
    status = _derive_worker_status(
        process=process,
        heartbeat=heartbeat,
        running_task_count=len(task_types),
        now=current,
        stale_after_seconds=stale_after_seconds,
    )
    active_tasks = max(
        heartbeat.active_tasks if heartbeat is not None else 0,
        len(task_types),
    )
    task_capacity = max(
        heartbeat.task_capacity if heartbeat is not None else default_capacity,
        active_tasks,
        1,
    )
    last_work_at = heartbeat.last_work_at if heartbeat is not None else None
    if last_work_at is None and active_tasks > 0:
        last_work_at = current
    return {
        "worker_id": process.worker_id,
        "status": status,
        "pid": process.pid,
        "started_at": process.started_at.isoformat(),
        "last_work_at": last_work_at.isoformat() if last_work_at is not None else None,
        "last_heartbeat_at": (
            heartbeat.observed_at.isoformat() if heartbeat is not None else None
        ),
        "active_tasks": active_tasks,
        "task_capacity": task_capacity,
        "current_task_types": sorted(set(task_types)),
        "succeeded_tasks": int(stats.get("succeeded_tasks", 0)),
        "failed_tasks": int(stats.get("failed_tasks", 0)),
        "running_tasks": int(stats.get("running_tasks", 0)),
        "total_tasks": int(stats.get("total_tasks", 0)),
        "can_stop": process.alive and not process.stopping,
    }


def collect_workers_status(
    session_factory: sessionmaker[Session],
    *,
    control_client: WorkerPoolControlClient | None,
    stale_after_seconds: float = 15.0,
    default_capacity: int = 1,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = now or datetime.now(UTC)
    snapshot = control_client.list_workers() if control_client is not None else None
    heartbeats = DatabaseWorkerHeartbeatStore(session_factory).list_recent(limit=64)
    heartbeats_by_id = {hb.instance_id: hb for hb in heartbeats}

    candidate_worker_ids: set[str] = set(heartbeats_by_id.keys())
    if snapshot is not None and snapshot.managed:
        candidate_worker_ids.update(process.worker_id for process in snapshot.workers)

    with session_factory() as session:
        running_rows = session.execute(
            select(ProcessingTaskModel.worker_id, ProcessingTaskModel.task_type).where(
                ProcessingTaskModel.visibility != "SYSTEM",
                ProcessingTaskModel.status == TaskStatus.RUNNING,
                ProcessingTaskModel.worker_id.is_not(None),
            )
        ).all()
        stats_by_worker = load_worker_task_stats(session, candidate_worker_ids)
    tasks_by_worker: dict[str, list[str]] = {}
    for worker_id, task_type in running_rows:
        if worker_id:
            tasks_by_worker.setdefault(str(worker_id), []).append(str(task_type))

    items: list[dict[str, Any]] = []
    if snapshot is not None and snapshot.managed:
        for process in snapshot.workers:
            items.append(
                serialize_managed_worker(
                    process,
                    heartbeat=heartbeats_by_id.get(process.worker_id),
                    current_task_types=tasks_by_worker.get(process.worker_id, []),
                    task_stats=stats_by_worker.get(process.worker_id),
                    default_capacity=default_capacity,
                    now=current,
                    stale_after_seconds=stale_after_seconds,
                )
            )
        return {
            "managed": True,
            "max_workers": snapshot.max_workers,
            "llm_concurrency": default_capacity,
            "min_llm_concurrency": WORKER_LLM_CONCURRENCY_MIN,
            "max_llm_concurrency": WORKER_LLM_CONCURRENCY_MAX,
            "items": items,
        }

    # Unmanaged fallback (e.g., standalone uvicorn + separate worker process): surface fresh
    # heartbeat-reported workers as read-only rows.
    for heartbeat in heartbeats:
        if heartbeat.state in {WorkerRuntimeState.STOPPED, WorkerRuntimeState.DRAIN_TIMEOUT}:
            continue
        age = (current - heartbeat.observed_at.astimezone(UTC)).total_seconds()
        if age > max(60.0, stale_after_seconds * 4):
            continue
        task_types = tasks_by_worker.get(heartbeat.instance_id, [])
        stats = stats_by_worker.get(heartbeat.instance_id, _empty_worker_task_stats())
        status = _derive_worker_status(
            process=None,
            heartbeat=heartbeat,
            running_task_count=len(task_types),
            now=current,
            stale_after_seconds=stale_after_seconds,
        )
        active_tasks = max(heartbeat.active_tasks, len(task_types))
        last_work_at = heartbeat.last_work_at or (current if active_tasks > 0 else None)
        started_at = heartbeat.started_at or heartbeat.observed_at
        items.append(
            {
                "worker_id": heartbeat.instance_id,
                "status": status,
                "pid": None,
                "started_at": started_at.isoformat(),
                "last_work_at": last_work_at.isoformat() if last_work_at is not None else None,
                "last_heartbeat_at": heartbeat.observed_at.isoformat(),
                "active_tasks": active_tasks,
                "task_capacity": max(heartbeat.task_capacity, active_tasks, 1),
                "current_task_types": sorted(set(task_types)),
                "succeeded_tasks": int(stats.get("succeeded_tasks", 0)),
                "failed_tasks": int(stats.get("failed_tasks", 0)),
                "running_tasks": int(stats.get("running_tasks", 0)),
                "total_tasks": int(stats.get("total_tasks", 0)),
                "can_stop": False,
            }
        )
    return {
        "managed": False,
        "max_workers": 0,
        "llm_concurrency": default_capacity,
        "min_llm_concurrency": WORKER_LLM_CONCURRENCY_MIN,
        "max_llm_concurrency": WORKER_LLM_CONCURRENCY_MAX,
        "items": items,
    }


def list_worker_task_executions(
    session: Session,
    *,
    worker_id: str,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    stats = load_worker_task_stats(session, [worker_id]).get(
        worker_id, _empty_worker_task_stats()
    )
    total = int(stats["total_tasks"])
    total_pages = max(1, ceil(total / page_size)) if total > 0 else 1
    offset = (page - 1) * page_size
    rows = session.execute(
        select(
            WorkerTaskExecutionModel,
            PaperModel.title,
            PaperModel.arxiv_id,
            PaperModel.arxiv_version,
        )
        .outerjoin(PaperModel, PaperModel.id == WorkerTaskExecutionModel.paper_id)
        .where(WorkerTaskExecutionModel.worker_id == worker_id)
        .order_by(
            WorkerTaskExecutionModel.started_at.desc(),
            WorkerTaskExecutionModel.id.desc(),
        )
        .offset(offset)
        .limit(page_size)
    ).all()
    items = [
        {
            "id": execution.id,
            "task_id": execution.task_id,
            "worker_id": execution.worker_id,
            "task_type": execution.task_type,
            "status": execution.status,
            "attempt_number": execution.attempt_number,
            "paper_id": execution.paper_id,
            "paper_title": paper_title,
            "arxiv_id": arxiv_id,
            "arxiv_version": arxiv_version,
            "started_at": _iso(execution.started_at),
            "finished_at": _iso(execution.finished_at),
            "duration_ms": _duration_ms(execution.started_at, execution.finished_at),
            "error_code": execution.error_code,
            "error_message": execution.error_message,
        }
        for execution, paper_title, arxiv_id, arxiv_version in rows
    ]
    return {
        "worker_id": worker_id,
        "stats": stats,
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
        "items": items,
    }


def list_admin_tasks(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
    worker_id: str | None = None,
) -> dict[str, Any]:
    base_filters = [ProcessingTaskModel.visibility != "SYSTEM"]
    if worker_id:
        base_filters.append(
            or_(
                ProcessingTaskModel.worker_id == worker_id,
                exists(
                    select(WorkerTaskExecutionModel.id).where(
                        WorkerTaskExecutionModel.task_id == ProcessingTaskModel.id,
                        WorkerTaskExecutionModel.worker_id == worker_id,
                    )
                ),
            )
        )

    count_rows = session.execute(
        select(ProcessingTaskModel.status, func.count())
        .where(*base_filters)
        .group_by(ProcessingTaskModel.status)
    ).all()
    status_counts = {str(row_status): int(count) for row_status, count in count_rows}

    filters = list(base_filters)
    if status:
        filters.append(ProcessingTaskModel.status == status)

    total = int(
        session.scalar(select(func.count()).select_from(ProcessingTaskModel).where(*filters)) or 0
    )
    total_pages = max(1, ceil(total / page_size)) if total > 0 else 1
    offset = (page - 1) * page_size

    sort_time = func.coalesce(
        ProcessingTaskModel.finished_at,
        ProcessingTaskModel.started_at,
        ProcessingTaskModel.created_at,
    )
    rows = session.execute(
        select(
            ProcessingTaskModel,
            PaperModel.title,
            PaperModel.arxiv_id,
            PaperModel.arxiv_version,
        )
        .outerjoin(PaperModel, PaperModel.id == ProcessingTaskModel.paper_id)
        .where(*filters)
        .order_by(
            sort_time.desc(),
            ProcessingTaskModel.created_at.desc(),
            ProcessingTaskModel.id.desc(),
        )
        .offset(offset)
        .limit(page_size)
    ).all()

    task_ids = [task.id for task, _, _, _ in rows]
    latest_worker_by_task: dict[str, str] = {}
    if task_ids:
        exec_rows = session.execute(
            select(
                WorkerTaskExecutionModel.task_id,
                WorkerTaskExecutionModel.worker_id,
            )
            .where(WorkerTaskExecutionModel.task_id.in_(task_ids))
            .order_by(
                WorkerTaskExecutionModel.lease_generation.desc(),
                WorkerTaskExecutionModel.started_at.desc(),
            )
        ).all()
        for task_id, exec_worker_id in exec_rows:
            latest_worker_by_task.setdefault(str(task_id), str(exec_worker_id))

    items = [
        {
            "id": task.id,
            "task_type": task.task_type,
            "status": task.status,
            "priority": task.priority,
            "attempt_count": task.attempt_count,
            "max_attempts": task.max_attempts,
            "worker_id": task.worker_id or latest_worker_by_task.get(task.id),
            "paper_id": task.paper_id,
            "paper_title": paper_title,
            "arxiv_id": arxiv_id,
            "arxiv_version": arxiv_version,
            "created_at": _iso(task.created_at),
            "started_at": _iso(task.started_at),
            "finished_at": _iso(task.finished_at),
            "duration_ms": _duration_ms(task.started_at, task.finished_at),
            "error_code": task.error_code,
            "error_message": task.error_message,
        }
        for task, paper_title, arxiv_id, arxiv_version in rows
    ]
    return {
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
        "status_counts": status_counts,
        "items": items,
    }
