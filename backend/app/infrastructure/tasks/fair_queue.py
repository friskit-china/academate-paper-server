"""Multi-tenant Fair Queuing helpers for per-user / per-paper round-robin task scheduling.

Algorithm: Two-Band Multi-Worker Fair Queuing (Least-Recently-Dispatched + In-Flight Balancing).

* Each task belongs to a logical queue lane:
  - ``user:<requested_by_user_id>`` for any user-owned or workspace-derived task
    (translations, Ask AI, paper maps, render repairs).
  - ``paper:<paper_id>`` for global paper-pipeline tasks without a requester
    (arXiv fetch, parse, LaTeX table/figure/formula rendering).
  - ``scope:<scope_key>`` fallback for unscoped tasks.
* Inside a single lane, tasks strictly follow ``(priority, available_at, created_at, id)``.
* Across lanes, tasks are partitioned into two coarse priority bands:
  - Band 0 (interactive / urgent, ``priority <= 10``): Ask AI, metadata lookup.
  - Band 1 (background / bulk, ``priority > 10``): rendering, paper maps, translations.
* Within the active band, the winning lane minimizes
  ``(in_flight_count, last_dispatched_seq, head_priority, head_available_at, head_created_at)``.
  - ``in_flight_count`` balances concurrent worker slots across users/papers so a single
    slow or bursty tenant cannot monopolize a multi-worker pool.
  - ``last_dispatched_seq`` (persisted durably in ``application_settings``) guarantees strict
    round-robin alternation across restarts and across independent worker processes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import case, literal
from sqlalchemy.orm import Session

from app.infrastructure.db.models import ApplicationSettingModel, ProcessingTaskModel

FAIR_DISPATCH_STATE_KEY = "task_queue.fair_dispatch_state"
INTERACTIVE_PRIORITY_THRESHOLD = 10
MAX_TRACKED_LANES = 512


@dataclass(frozen=True, slots=True)
class FairDispatchState:
    seq: int
    lanes: dict[str, int]


def fair_queue_lane_key(
    *,
    requested_by_user_id: str | None,
    paper_id: str | None,
    scope_key: str,
) -> str:
    if requested_by_user_id:
        return f"user:{requested_by_user_id}"
    if paper_id:
        return f"paper:{paper_id}"
    return f"scope:{scope_key}"


def fair_queue_priority_band(priority: int) -> int:
    return 0 if priority <= INTERACTIVE_PRIORITY_THRESHOLD else 1


def utc_sort_timestamp(value: datetime | None) -> float:
    if value is None:
        return 0.0
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC).timestamp()
    return value.astimezone(UTC).timestamp()


def sql_fair_queue_lane_expr():
    return case(
        (
            ProcessingTaskModel.requested_by_user_id.is_not(None),
            literal("user:").concat(ProcessingTaskModel.requested_by_user_id),
        ),
        (
            ProcessingTaskModel.paper_id.is_not(None),
            literal("paper:").concat(ProcessingTaskModel.paper_id),
        ),
        else_=literal("scope:").concat(ProcessingTaskModel.scope_key),
    )


def sql_priority_band_expr():
    return case(
        (ProcessingTaskModel.priority <= INTERACTIVE_PRIORITY_THRESHOLD, literal(0)),
        else_=literal(1),
    )


def load_fair_dispatch_state(session: Session) -> FairDispatchState:
    row = session.get(ApplicationSettingModel, FAIR_DISPATCH_STATE_KEY)
    if row is None or not row.value_text:
        return FairDispatchState(seq=0, lanes={})
    try:
        parsed = json.loads(row.value_text)
    except (TypeError, ValueError):
        return FairDispatchState(seq=0, lanes={})
    if not isinstance(parsed, dict):
        return FairDispatchState(seq=0, lanes={})
    raw_seq = parsed.get("seq", 0)
    seq = (
        raw_seq
        if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) and raw_seq >= 0
        else 0
    )
    raw_lanes = parsed.get("lanes")
    lanes: dict[str, int] = {}
    if isinstance(raw_lanes, dict):
        for key, val in raw_lanes.items():
            if (
                isinstance(key, str)
                and key
                and isinstance(val, int)
                and not isinstance(val, bool)
                and val >= 0
            ):
                lanes[key] = val
    return FairDispatchState(seq=seq, lanes=lanes)


def record_fair_dispatch(
    session: Session,
    state: FairDispatchState,
    lane_key: str,
) -> FairDispatchState:
    next_seq = state.seq + 1
    lanes = dict(state.lanes)
    lanes[lane_key] = next_seq
    if len(lanes) > MAX_TRACKED_LANES:
        newest = sorted(lanes.items(), key=lambda item: item[1], reverse=True)[:MAX_TRACKED_LANES]
        lanes = dict(newest)
    payload = json.dumps({"seq": next_seq, "lanes": lanes}, separators=(",", ":"), sort_keys=True)
    row = session.get(ApplicationSettingModel, FAIR_DISPATCH_STATE_KEY)
    if row is None:
        session.add(ApplicationSettingModel(key=FAIR_DISPATCH_STATE_KEY, value_text=payload))
    else:
        row.value_text = payload
    return FairDispatchState(seq=next_seq, lanes=lanes)
