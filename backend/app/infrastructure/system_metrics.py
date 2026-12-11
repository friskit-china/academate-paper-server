"""Lightweight, dependency-free rolling server load metrics sampler."""

from __future__ import annotations

import os
import shutil
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, RLock, Thread
from typing import Any


@dataclass(frozen=True, slots=True)
class SystemLoadSample:
    timestamp: datetime
    cpu_percent: float
    memory_percent: float
    load_1m: float
    queued_tasks: int
    running_tasks: int
    active_workers: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "cpu_percent": round(self.cpu_percent, 1),
            "memory_percent": round(self.memory_percent, 1),
            "load_1m": round(self.load_1m, 2),
            "queued_tasks": self.queued_tasks,
            "running_tasks": self.running_tasks,
            "active_workers": self.active_workers,
        }


@dataclass(frozen=True, slots=True)
class SystemLoadSnapshot:
    cpu_count: int
    load_1m: float
    load_5m: float
    load_15m: float
    cpu_percent: float
    memory_percent: float
    memory_used_bytes: int
    memory_total_bytes: int
    container_memory_bytes: int | None
    disk_percent: float
    disk_used_bytes: int
    disk_total_bytes: int
    uptime_seconds: float
    sample_interval_seconds: int
    history: tuple[SystemLoadSample, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cpu_count": self.cpu_count,
            "load_1m": round(self.load_1m, 2),
            "load_5m": round(self.load_5m, 2),
            "load_15m": round(self.load_15m, 2),
            "cpu_percent": round(self.cpu_percent, 1),
            "memory_percent": round(self.memory_percent, 1),
            "memory_used_bytes": self.memory_used_bytes,
            "memory_total_bytes": self.memory_total_bytes,
            "container_memory_bytes": self.container_memory_bytes,
            "disk_percent": round(self.disk_percent, 1),
            "disk_used_bytes": self.disk_used_bytes,
            "disk_total_bytes": self.disk_total_bytes,
            "uptime_seconds": round(self.uptime_seconds, 1),
            "sample_interval_seconds": self.sample_interval_seconds,
            "history": [sample.to_dict() for sample in self.history],
        }


def _read_proc_stat_cpu_totals() -> tuple[int, int] | None:
    try:
        with Path("/proc/stat").open("r", encoding="utf-8") as stream:
            first_line = stream.readline()
    except OSError:
        return None
    parts = first_line.split()
    if len(parts) < 5 or parts[0] != "cpu":
        return None
    try:
        values = [int(value) for value in parts[1:]]
    except ValueError:
        return None
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    total = sum(values)
    return total - idle, total


def _read_proc_meminfo() -> tuple[int, int] | None:
    try:
        content = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return None
    fields: dict[str, int] = {}
    for line in content.splitlines():
        if ":" not in line:
            continue
        key, raw_value = line.split(":", 1)
        tokens = raw_value.strip().split()
        if not tokens:
            continue
        try:
            fields[key.strip()] = int(tokens[0]) * 1024
        except ValueError:
            continue
    total = fields.get("MemTotal")
    if not total or total <= 0:
        return None
    available = fields.get("MemAvailable")
    if available is None:
        available = (
            fields.get("MemFree", 0)
            + fields.get("Buffers", 0)
            + fields.get("Cached", 0)
        )
    used = max(0, total - available)
    return used, total


def _read_cgroup_memory() -> tuple[int | None, int | None]:
    current: int | None = None
    limit: int | None = None
    for path in (
        Path("/sys/fs/cgroup/memory.current"),
        Path("/sys/fs/cgroup/memory/memory.usage_in_bytes"),
    ):
        try:
            current = int(path.read_text(encoding="utf-8").strip())
            break
        except (OSError, ValueError):
            continue
    for path in (
        Path("/sys/fs/cgroup/memory.max"),
        Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
    ):
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if raw != "max":
                parsed = int(raw)
                # Ignore synthetic kernel "unlimited" sentinel values (> 1 PiB).
                if 0 < parsed < (1 << 50):
                    limit = parsed
            break
        except (OSError, ValueError):
            continue
    return current, limit


def _read_load_average() -> tuple[float, float, float]:
    try:
        one, five, fifteen = os.getloadavg()
        return float(one), float(five), float(fifteen)
    except OSError:
        return 0.0, 0.0, 0.0


def _read_disk_usage(storage_root: Path) -> tuple[int, int, float]:
    target = storage_root
    while not target.exists() and target.parent != target:
        target = target.parent
    try:
        usage = shutil.disk_usage(target)
    except OSError:
        return 0, 0, 0.0
    total = int(usage.total)
    used = int(usage.used)
    percent = (used / total * 100.0) if total > 0 else 0.0
    return used, total, min(100.0, max(0.0, percent))


class ServerMetricsCollector:
    """Samples host/container CPU, memory, disk and task-queue load into a ring buffer."""

    def __init__(
        self,
        *,
        storage_root: Path,
        queue_probe: Callable[[], tuple[int, int, int]] | None = None,
        sample_interval_seconds: float = 5.0,
        max_samples: int = 60,
    ) -> None:
        self._storage_root = storage_root
        self._queue_probe = queue_probe
        self._sample_interval_seconds = max(1.0, float(sample_interval_seconds))
        self._started_monotonic = time.monotonic()
        self._lock = RLock()
        self._history: deque[SystemLoadSample] = deque(maxlen=max(10, max_samples))
        self._last_cpu_totals: tuple[int, int] | None = _read_proc_stat_cpu_totals()
        self._stop = Event()
        self._thread: Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._capture_locked()
            self._thread = Thread(
                target=self._run,
                name="server-metrics-sampler",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.5)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(self._sample_interval_seconds):
            try:
                with self._lock:
                    self._capture_locked()
            except Exception:
                continue

    def _sample_cpu_percent(self, *, load_1m: float, cpu_count: int) -> float:
        current = _read_proc_stat_cpu_totals()
        previous = self._last_cpu_totals
        if current is not None:
            self._last_cpu_totals = current
            if previous is not None:
                busy_delta = current[0] - previous[0]
                total_delta = current[1] - previous[1]
                if total_delta > 0 and busy_delta >= 0:
                    return min(100.0, max(0.0, busy_delta / total_delta * 100.0))
        return min(100.0, max(0.0, (load_1m / max(1, cpu_count)) * 100.0))

    @staticmethod
    def _sample_memory() -> tuple[int, int, float, int | None]:
        cgroup_used, cgroup_limit = _read_cgroup_memory()
        proc_mem = _read_proc_meminfo()
        if cgroup_used is not None and cgroup_limit is not None:
            used = cgroup_used
            total = cgroup_limit
        elif proc_mem is not None:
            used, total = proc_mem
        elif cgroup_used is not None:
            used = cgroup_used
            total = max(cgroup_used, 1)
        else:
            return 0, 0, 0.0, cgroup_used
        percent = (used / total * 100.0) if total > 0 else 0.0
        return used, total, min(100.0, max(0.0, percent)), cgroup_used

    def _probe_queue(self) -> tuple[int, int, int]:
        if self._queue_probe is None:
            return 0, 0, 0
        try:
            return self._queue_probe()
        except Exception:
            return 0, 0, 0

    def _capture_locked(
        self,
    ) -> tuple[
        SystemLoadSample,
        tuple[int, int, float, int | None],
        tuple[float, float, float],
    ]:
        cpu_count = max(1, os.cpu_count() or 1)
        load_1m, load_5m, load_15m = _read_load_average()
        cpu_percent = self._sample_cpu_percent(load_1m=load_1m, cpu_count=cpu_count)
        mem_used, mem_total, mem_percent, container_mem = self._sample_memory()
        queued, running, active_workers = self._probe_queue()
        sample = SystemLoadSample(
            timestamp=datetime.now(UTC),
            cpu_percent=cpu_percent,
            memory_percent=mem_percent,
            load_1m=load_1m,
            queued_tasks=queued,
            running_tasks=running,
            active_workers=active_workers,
        )
        self._history.append(sample)
        return (
            sample,
            (mem_used, mem_total, mem_percent, container_mem),
            (load_1m, load_5m, load_15m),
        )

    def snapshot(self) -> SystemLoadSnapshot:
        cpu_count = max(1, os.cpu_count() or 1)
        disk_used, disk_total, disk_percent = _read_disk_usage(self._storage_root)
        with self._lock:
            now = datetime.now(UTC)
            if not self._history or (now - self._history[-1].timestamp).total_seconds() >= (
                self._sample_interval_seconds
            ):
                latest, mem_stats, loads = self._capture_locked()
            else:
                latest = self._history[-1]
                mem_stats = self._sample_memory()
                loads = _read_load_average()
            history = tuple(self._history)
        mem_used, mem_total, mem_percent, container_mem = mem_stats
        load_1m, load_5m, load_15m = loads
        return SystemLoadSnapshot(
            cpu_count=cpu_count,
            load_1m=load_1m,
            load_5m=load_5m,
            load_15m=load_15m,
            cpu_percent=latest.cpu_percent,
            memory_percent=mem_percent,
            memory_used_bytes=mem_used,
            memory_total_bytes=mem_total,
            container_memory_bytes=container_mem,
            disk_percent=disk_percent,
            disk_used_bytes=disk_used,
            disk_total_bytes=disk_total,
            uptime_seconds=max(0.0, time.monotonic() - self._started_monotonic),
            sample_interval_seconds=int(round(self._sample_interval_seconds)),
            history=history,
        )
