"""Private Unix-socket control client for managing Server worker processes."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import stat
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url


class WorkerPoolControlError(RuntimeError):
    def __init__(self, code: str, message: str | None = None) -> None:
        self.code = code
        self.message = message or code
        super().__init__(self.message)


@dataclass(frozen=True, slots=True)
class ManagedWorkerProcess:
    worker_id: str
    pid: int
    started_at: datetime
    stopping: bool
    alive: bool


@dataclass(frozen=True, slots=True)
class WorkerPoolSnapshot:
    managed: bool
    max_workers: int
    workers: tuple[ManagedWorkerProcess, ...]


def worker_control_socket_path(
    database_url: str,
    *,
    explicit_path: str | None = None,
) -> Path | None:
    configured = (explicit_path or "").strip()
    if configured:
        return Path(configured)
    try:
        url = make_url(database_url)
    except Exception:
        return None
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    database = Path(url.database)
    if not database.is_absolute():
        return None
    lock_identity = str((database.parent / ".academate-server.lock").resolve())
    digest = hashlib.sha256(os.fsencode(lock_identity)).hexdigest()[:32]
    return Path("/tmp") / f"amp-{os.geteuid()}-{digest}" / "workers.sock"


def prepare_private_socket_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = path.lstat()
    if not stat.S_ISDIR(entry.st_mode) or entry.st_uid != os.geteuid() or entry.st_mode & 0o077:
        raise WorkerPoolControlError(
            "WORKER_CONTROL_DIRECTORY_NOT_PRIVATE",
            "Worker control socket directory permissions are not private.",
        )


def _parse_worker(payload: dict[str, Any]) -> ManagedWorkerProcess:
    return ManagedWorkerProcess(
        worker_id=str(payload["worker_id"]),
        pid=int(payload["pid"]),
        started_at=datetime.fromtimestamp(float(payload["started_at"]), tz=UTC),
        stopping=bool(payload.get("stopping", False)),
        alive=bool(payload.get("alive", True)),
    )


class WorkerPoolControlClient:
    """Thin client talking to ServerProcessManager's private Unix control socket."""

    def __init__(self, socket_path: Path | None, *, timeout_seconds: float = 3.0) -> None:
        self._socket_path = socket_path
        self._timeout_seconds = timeout_seconds

    @property
    def socket_path(self) -> Path | None:
        return self._socket_path

    def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._socket_path is None or not self._socket_path.exists():
            raise WorkerPoolControlError(
                "WORKER_SUPERVISOR_UNAVAILABLE",
                "Worker process supervisor is unavailable in this runtime.",
            )
        prepare_private_socket_dir(self._socket_path.parent)
        encoded = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        with closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as client:
            client.settimeout(self._timeout_seconds)
            try:
                client.connect(str(self._socket_path))
                client.sendall(encoded)
                with client.makefile("rb") as response_stream:
                    raw = response_stream.readline(65536)
            except OSError as error:
                raise WorkerPoolControlError(
                    "WORKER_SUPERVISOR_UNAVAILABLE",
                    "Worker process supervisor is unavailable in this runtime.",
                ) from error
        if not raw:
            raise WorkerPoolControlError(
                "WORKER_SUPERVISOR_UNAVAILABLE",
                "Worker process supervisor closed the control connection.",
            )
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError) as error:
            raise WorkerPoolControlError(
                "WORKER_SUPERVISOR_INVALID_RESPONSE",
                "Worker process supervisor returned an invalid response.",
            ) from error
        if not isinstance(data, dict):
            raise WorkerPoolControlError(
                "WORKER_SUPERVISOR_INVALID_RESPONSE",
                "Worker process supervisor returned an invalid response.",
            )
        if not data.get("ok"):
            raise WorkerPoolControlError(
                str(data.get("code") or "WORKER_CONTROL_FAILED"),
                str(data.get("message") or data.get("code") or "Worker control command failed."),
            )
        return data

    def list_workers(self) -> WorkerPoolSnapshot:
        try:
            data = self._request({"action": "list"})
        except WorkerPoolControlError as error:
            if error.code == "WORKER_SUPERVISOR_UNAVAILABLE":
                return WorkerPoolSnapshot(managed=False, max_workers=0, workers=())
            raise
        workers = tuple(_parse_worker(item) for item in data.get("workers", []))
        return WorkerPoolSnapshot(
            managed=bool(data.get("managed", True)),
            max_workers=int(data.get("max_workers", max(1, len(workers)))),
            workers=workers,
        )

    def start_worker(self) -> ManagedWorkerProcess:
        data = self._request({"action": "start"})
        return _parse_worker(data["worker"])

    def stop_worker(self, worker_id: str) -> ManagedWorkerProcess:
        data = self._request({"action": "stop", "worker_id": worker_id})
        return _parse_worker(data["worker"])
