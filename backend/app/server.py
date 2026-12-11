"""Run the API, queue worker, setup verifier and bundled Web as one service."""
from __future__ import annotations

import ctypes
import fcntl
import json
import math
import os
import signal
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Event, RLock, Thread
from types import FrameType
from uuid import UUID, uuid4

from sqlalchemy.engine import make_url

from app.infrastructure.worker_pool_control import (
    prepare_private_socket_dir,
    worker_control_socket_path,
)

DEFAULT_STATUS_FILE = Path("/tmp/academate-server-status.json")
SERVER_DEFAULTS = {
    "RUNTIME_EDITION": "SERVER",
    "IDENTITY_MODE": "AUTHENTICATED",
    "DATABASE_PROFILE": "SQLITE_LOCAL",
    "STORAGE_PROFILE": "LOCAL_FILES",
    "TASK_QUEUE_PROFILE": "SQLITE_DB",
    "SECRET_STORE_PROFILE": "ENV_OR_KMS",
    "OS_SECRET_STORE_MODE": "unavailable",
    "RUNTIME_NETWORK_SCOPE": "PRIVATE_COMPOSE",
    "DATABASE_URL": "sqlite:////data/database/workspace.sqlite3",
    "STORAGE_ROOT": "/data",
    "APP_HOST": "0.0.0.0",
    "TOOLCHAIN_MODE": "compose-path",
    "TOOLCHAIN_MANIFEST_PATH": "/opt/texlive/runtime-profile",
    "SINGLE_USER_AUTO_LOGIN_ENABLED": "false",
    # Proof issuance is an explicit operator action, never an automatic log secret.
    "AUTO_ISSUE_SETUP_PROOF": "false",
}


class ServerProcessError(RuntimeError):
    """Bounded diagnostic code only; never include environment or command text."""


def apply_server_defaults(environment: dict[str, str]) -> None:
    for key, value in SERVER_DEFAULTS.items():
        environment.setdefault(key, value)
    if environment.get("SERVER_HTTPS_API_ORIGIN"):
        from app.server_https import any_host_enabled, https_origins, listener_ports

        if any_host_enabled(environment):
            web, _ = https_origins(environment)
            environment["SERVER_HTTPS_WEB_PORTS"] = ",".join(map(str, sorted(listener_ports(web))))
        if any(environment.get(key) for key in ("SERVER_HTTPS_WEB_ALIASES",
                                                "SERVER_HTTPS_API_ALIASES")):
            web, _ = https_origins(environment)
            for setting, required in (("WEB_CLIENT_ORIGINS", web[1:]), ("CORS_ORIGINS", web)):
                existing = [v.strip() for v in environment.get(setting, "").split(",") if v.strip()]
                environment[setting] = ",".join(dict.fromkeys([*existing, *required]))
        environment.update({
            "WEB_SESSION_COOKIE_SECURE": "true", "WEB_ALLOW_INSECURE_HTTP": "false",
            "RUNTIME_NETWORK_SCOPE": "PUBLIC", "SERVER_API_BIND_HOST": "127.0.0.1",
            "SERVER_WEB_BIND_HOST": "127.0.0.1",
        })


def installation_lock_path(database_url: str) -> Path:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise ServerProcessError("SERVER_DATABASE_PROFILE_INVALID")
    database = Path(url.database)
    if not database.is_absolute():
        raise ServerProcessError("SERVER_DATABASE_PATH_INVALID")
    return database.parent / ".academate-server.lock"


@contextmanager
def installation_lock(path: Path) -> Iterator[None]:
    """Keep the inode and exclusive flock for the entire container lifetime.

    Never unlink the file: unlinking lets another instance lock a different inode.
    Children must not inherit the lock, including when the supervisor is killed.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ServerProcessError("SERVER_INSTALLATION_IN_USE") from error
        yield
    finally:
        os.close(fd)


def become_child_subreaper() -> None:
    """Adopt/reap orphan render subprocesses even when running behind docker --init."""
    if sys.platform == "darwin":
        # launchd adopts orphaned processes. Child groups are still drained on shutdown.
        return
    if sys.platform != "linux":
        raise ServerProcessError("SERVER_REQUIRES_LINUX")
    # prctl(PR_SET_CHILD_SUBREAPER, 1), supported by the Linux image's libc/kernel.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:
        raise ServerProcessError("SERVER_SUBREAPER_UNAVAILABLE")


@dataclass(frozen=True)
class Component:
    name: str
    command: Sequence[str]
    required: bool = True
    environment: Mapping[str, str] | None = None


@dataclass
class RunningComponent:
    component: Component
    process: subprocess.Popen[bytes]
    started_at: float


@dataclass
class ManagedWorker:
    worker_id: str
    process: subprocess.Popen[bytes]
    started_at: float
    stopping: bool = False
    stop_requested_at: float | None = None

    def summary(self) -> dict[str, object]:
        return {
            "worker_id": self.worker_id,
            "pid": self.process.pid,
            "started_at": self.started_at,
            "stopping": self.stopping,
            "alive": self.process.poll() is None,
        }


class ServerProcessManager:
    def __init__(
        self,
        *,
        migration_command: Sequence[str],
        components: Sequence[Component],
        status_file: Path = DEFAULT_STATUS_FILE,
        stop_timeout_seconds: float = 30.0,
        poll_seconds: float = 0.2,
        stop_event: Event | None = None,
        environment: Mapping[str, str] | None = None,
        worker_command: Sequence[str] | None = None,
        worker_control_socket: Path | None = None,
        max_workers: int = 16,
    ) -> None:
        if not math.isfinite(stop_timeout_seconds) or not 0 <= stop_timeout_seconds <= 300:
            raise ValueError("invalid server stop timeout")
        if not math.isfinite(poll_seconds) or poll_seconds <= 0:
            raise ValueError("invalid server poll interval")
        if max_workers < 1 or max_workers > 64:
            raise ValueError("invalid max workers")
        names = [component.name for component in components]
        if len(set(names)) != len(names) or "migration" in names:
            raise ValueError("invalid server component names")
        self.migration_command = migration_command
        self.components = components
        self.status_file = status_file
        self.stop_timeout_seconds = stop_timeout_seconds
        self.poll_seconds = poll_seconds
        self.stop_event = stop_event or Event()
        self.environment = dict(environment) if environment is not None else None
        self.worker_command = tuple(worker_command) if worker_command is not None else None
        self.worker_control_socket = worker_control_socket
        self.max_workers = max_workers
        self._lock = RLock()
        self.running: dict[str, RunningComponent] = {}
        self.managed_workers: dict[str, ManagedWorker] = {}
        self._worker_template: Component | None = None
        self._control_stop = Event()
        self._control_thread: Thread | None = None
        self.phase = "starting"

    def request_stop(self, _signum: int = 0, _frame: FrameType | None = None) -> None:
        self.stop_event.set()

    def _base_environment(self) -> dict[str, str]:
        return dict(self.environment) if self.environment is not None else dict(os.environ)

    def _spawn(self, component: Component) -> RunningComponent:
        process = subprocess.Popen(
            component.command,
            env=component.environment if component.environment is not None else self.environment,
            start_new_session=True,
            close_fds=True,
        )
        child = RunningComponent(component, process, time.time())
        self.running[component.name] = child
        return child

    def _spawn_managed_worker(self) -> ManagedWorker:
        with self._lock:
            self._reap()
            alive_count = sum(
                1 for worker in self.managed_workers.values() if worker.process.returncode is None
            )
            if alive_count >= self.max_workers:
                raise ServerProcessError("MAX_WORKERS_REACHED")
            command = self.worker_command
            if command is None and self._worker_template is not None:
                command = tuple(self._worker_template.command)
            if command is None:
                raise ServerProcessError("WORKER_COMMAND_UNAVAILABLE")
            worker_id = str(uuid4())
            env = (
                dict(self._worker_template.environment)
                if self._worker_template is not None
                and self._worker_template.environment is not None
                else self._base_environment()
            )
            env["ACADEMATE_WORKER_ID"] = worker_id
            process = subprocess.Popen(
                command,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
            managed = ManagedWorker(
                worker_id=worker_id,
                process=process,
                started_at=time.time(),
            )
            self.managed_workers[worker_id] = managed
            self._sync_primary_worker_component()
            return managed

    def _stop_managed_worker(self, worker_id: str) -> ManagedWorker:
        try:
            canonical_id = str(UUID(worker_id))
        except (AttributeError, TypeError, ValueError) as error:
            raise ServerProcessError("WORKER_NOT_FOUND") from error
        with self._lock:
            self._reap()
            managed = self.managed_workers.get(canonical_id)
            if managed is None or managed.process.returncode is not None:
                raise ServerProcessError("WORKER_NOT_FOUND")
            if not managed.stopping:
                managed.stopping = True
                managed.stop_requested_at = time.monotonic()
                with suppress(ProcessLookupError):
                    managed.process.send_signal(signal.SIGTERM)
            self._sync_primary_worker_component()
            return managed

    def _list_managed_workers(self) -> list[dict[str, object]]:
        with self._lock:
            self._reap()
            ordered = sorted(
                self.managed_workers.values(),
                key=lambda item: (item.started_at, item.worker_id),
            )
            return [worker.summary() for worker in ordered if worker.process.returncode is None]

    def _sync_primary_worker_component(self) -> None:
        if self.worker_control_socket is None:
            return
        candidates = [
            worker
            for worker in self.managed_workers.values()
            if worker.process.returncode is None
        ]
        preferred = sorted(
            candidates,
            key=lambda item: (item.stopping, item.started_at, item.worker_id),
        )
        if preferred:
            chosen = preferred[0]
            template = self._worker_template or Component(
                "worker",
                self.worker_command or (sys.executable, "-m", "app.workers.main"),
            )
            self.running["worker"] = RunningComponent(
                component=template,
                process=chosen.process,
                started_at=chosen.started_at,
            )
        else:
            self.running.pop("worker", None)

    def _handle_control_request(self, payload: dict[str, object]) -> dict[str, object]:
        action = payload.get("action")
        if action == "list":
            return {
                "ok": True,
                "managed": True,
                "max_workers": self.max_workers,
                "workers": self._list_managed_workers(),
            }
        if action == "start":
            if self.stop_event.is_set() or self.phase != "running":
                return {
                    "ok": False,
                    "code": "SERVER_NOT_RUNNING",
                    "message": "Server is not accepting new workers right now.",
                }
            try:
                worker = self._spawn_managed_worker()
            except ServerProcessError as error:
                code = str(error)
                message = (
                    f"Maximum worker limit ({self.max_workers}) reached."
                    if code == "MAX_WORKERS_REACHED"
                    else code
                )
                return {"ok": False, "code": code, "message": message}
            with suppress(OSError):
                self._write_status()
            return {"ok": True, "worker": worker.summary()}
        if action == "stop":
            worker_id = payload.get("worker_id")
            if not isinstance(worker_id, str) or not worker_id:
                return {
                    "ok": False,
                    "code": "INVALID_WORKER_ID",
                    "message": "worker_id is required.",
                }
            try:
                worker = self._stop_managed_worker(worker_id)
            except ServerProcessError as error:
                return {"ok": False, "code": str(error), "message": str(error)}
            with suppress(OSError):
                self._write_status()
            return {"ok": True, "worker": worker.summary()}
        return {
            "ok": False,
            "code": "UNKNOWN_ACTION",
            "message": "Unsupported worker control command.",
        }

    def _start_worker_control_server(self) -> None:
        if self.worker_control_socket is None:
            return
        socket_path = self.worker_control_socket
        prepare_private_socket_dir(socket_path.parent)
        if socket_path.exists() and not stat.S_ISSOCK(socket_path.lstat().st_mode):
            raise ServerProcessError("WORKER_CONTROL_SOCKET_INVALID")
        socket_path.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(socket_path))
            os.chmod(socket_path, 0o600)
            listener.listen(16)
            listener.settimeout(0.2)
        except Exception:
            listener.close()
            raise

        def serve() -> None:
            with closing(listener):
                while not self._control_stop.is_set():
                    try:
                        conn, _ = listener.accept()
                    except TimeoutError:
                        continue
                    except OSError:
                        break
                    with conn:
                        conn.settimeout(2.0)
                        try:
                            with conn.makefile("rb") as stream:
                                line = stream.readline(4096)
                            request_data = json.loads(line.decode("utf-8"))
                            if not isinstance(request_data, dict):
                                raise ValueError("invalid command")
                            response_data = self._handle_control_request(request_data)
                        except (OSError, ValueError, UnicodeError):
                            response_data = {
                                "ok": False,
                                "code": "INVALID_REQUEST",
                                "message": "Invalid worker control request.",
                            }
                        with suppress(OSError):
                            conn.sendall(
                                (json.dumps(response_data, separators=(",", ":")) + "\n").encode(
                                    "utf-8"
                                )
                            )

        self._control_stop.clear()
        self._control_thread = Thread(
            target=serve,
            name="worker-control-socket",
            daemon=True,
        )
        self._control_thread.start()

    def _stop_worker_control_server(self) -> None:
        self._control_stop.set()
        if self._control_thread is not None:
            self._control_thread.join(timeout=2.0)
            self._control_thread = None
        if self.worker_control_socket is not None:
            with suppress(OSError):
                self.worker_control_socket.unlink(missing_ok=True)

    def _all_tracked_processes(self) -> dict[int, subprocess.Popen[bytes]]:
        by_pid = {child.process.pid: child.process for child in self.running.values()}
        for worker in self.managed_workers.values():
            by_pid[worker.process.pid] = worker.process
        return by_pid

    def _reap(self) -> None:
        # poll() first so Popen records known children.  The subsequent waitpid also
        # collects adopted grandchildren and any known child that exited after poll.
        with self._lock:
            for child in self.running.values():
                child.process.poll()
            for worker in self.managed_workers.values():
                worker.process.poll()
            by_pid = self._all_tracked_processes()
            while True:
                try:
                    pid, status = os.waitpid(-1, os.WNOHANG)
                except ChildProcessError:
                    return
                if pid == 0:
                    return
                if pid in by_pid:
                    by_pid[pid].returncode = os.waitstatus_to_exitcode(status)

    def _maintain_managed_workers(self) -> None:
        if self.worker_control_socket is None:
            return
        with self._lock:
            self._reap()
            now_mono = time.monotonic()
            unexpected_exit = False
            for worker_id, worker in list(self.managed_workers.items()):
                if worker.process.returncode is not None:
                    self._signal_group_pid(worker.process.pid, signal.SIGTERM)
                    del self.managed_workers[worker_id]
                    if not worker.stopping:
                        unexpected_exit = True
                elif (
                    worker.stopping
                    and worker.stop_requested_at is not None
                    and now_mono - worker.stop_requested_at >= self.stop_timeout_seconds
                ):
                    self._signal_group_pid(worker.process.pid, signal.SIGKILL)
            self._sync_primary_worker_component()
            has_live_unstopped = any(
                worker.process.returncode is None and not worker.stopping
                for worker in self.managed_workers.values()
            )
            if unexpected_exit and not has_live_unstopped:
                raise ServerProcessError("SERVER_COMPONENT_EXITED")

    def _write_status(self) -> None:
        with self._lock:
            status: dict[str, object] = {
                "version": 1,
                "supervisor_pid": os.getpid(),
                "observed_at": time.time(),
                "phase": self.phase,
                "components": {
                    name: {
                        "pid": child.process.pid,
                        "started_at": child.started_at,
                        "returncode": child.process.returncode,
                        "required": child.component.required,
                    }
                    for name, child in self.running.items()
                    if name != "migration"
                },
            }
            if self.worker_control_socket is not None:
                status["workers"] = [
                    worker.summary()
                    for worker in sorted(
                        self.managed_workers.values(),
                        key=lambda item: (item.started_at, item.worker_id),
                    )
                ]
        self.status_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self.status_file.with_name(f".{self.status_file.name}.{os.getpid()}.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as output:
            json.dump(status, output)
        os.replace(temporary, self.status_file)

    @staticmethod
    def _signal_group_pid(pid: int, signum: int) -> None:
        with suppress(ProcessLookupError):
            os.killpg(pid, signum)

    @staticmethod
    def _signal_group(child: RunningComponent, signum: int) -> None:
        ServerProcessManager._signal_group_pid(child.process.pid, signum)

    @staticmethod
    def _group_exists_pid(pid: int) -> bool:
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            # Darwin can return EPERM between signal delivery and reaping. The group
            # still exists; the next poll distinguishes exit from a live descendant.
            return True
        return True

    @staticmethod
    def _group_exists(child: RunningComponent) -> bool:
        return ServerProcessManager._group_exists_pid(child.process.pid)

    def _shutdown(self) -> None:
        self.phase = "stopping"
        self._stop_worker_control_server()
        # Let workers stop claims and use their normal bounded drain, rather than
        # terminating an active TeX child immediately with a process-group signal.
        with self._lock:
            all_processes = list(self._all_tracked_processes().values())
        for process in all_processes:
            if process.poll() is None:
                with suppress(ProcessLookupError):
                    process.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + self.stop_timeout_seconds
        while True:
            self._reap()
            for process in all_processes:
                if process.returncode is not None:
                    self._signal_group_pid(process.pid, signal.SIGTERM)
            if not any(self._group_exists_pid(process.pid) for process in all_processes):
                break
            if time.monotonic() >= deadline:
                for process in all_processes:
                    self._signal_group_pid(process.pid, signal.SIGKILL)
                break
            self._write_status()
            time.sleep(self.poll_seconds)
        # SIGKILL is asynchronous. Reap direct and adopted children within a bounded
        # final window; Docker removes any uninterruptible process with the container.
        kill_deadline = time.monotonic() + 2
        while time.monotonic() < kill_deadline:
            self._reap()
            if not any(self._group_exists_pid(process.pid) for process in all_processes):
                break
            time.sleep(self.poll_seconds)
        self._write_status()

    def run(self) -> int:
        try:
            self.phase = "migrating"
            migration = self._spawn(Component("migration", self.migration_command))
            while migration.process.poll() is None:
                self._write_status()
                if self.stop_event.wait(self.poll_seconds):
                    return 0
                self._reap()
            if migration.process.returncode != 0:
                raise ServerProcessError("SERVER_MIGRATION_FAILED")
            if self.stop_event.is_set():
                return 0
            self.phase = "starting"
            for component in self.components:
                if self.stop_event.is_set():
                    return 0
                if component.name == "worker" and self.worker_control_socket is not None:
                    self._worker_template = component
                    self._spawn_managed_worker()
                else:
                    self._spawn(component)
            self._start_worker_control_server()
            self.phase = "running"
            while not self.stop_event.is_set():
                self._reap()
                self._maintain_managed_workers()
                with self._lock:
                    running_snapshot = list(self.running.items())
                for name, child in running_snapshot:
                    if name == "migration":
                        continue
                    if name == "worker" and self.worker_control_socket is not None:
                        continue
                    code = child.process.returncode
                    if code is not None and (child.component.required or code != 0):
                        raise ServerProcessError("SERVER_COMPONENT_EXITED")
                self._write_status()
                self.stop_event.wait(self.poll_seconds)
            return 0
        finally:
            self._shutdown()



def web_environment(
    environment: Mapping[str, str], *, api_port: int, web_port: int,
) -> dict[str, str]:
    """Next receives only its transport token, never credential master/provider keys."""
    allowed = (
        "PATH", "HOME", "INTERNAL_SERVICE_TOKEN", "WEB_PUBLIC_ORIGIN",
        "WEB_CLIENT_ORIGINS", "WEB_ALLOW_INSECURE_HTTP",
    )
    result = {key: environment[key] for key in allowed if key in environment}
    if (environment.get("SERVER_HTTPS_API_ORIGIN")
            and environment.get("SERVER_HTTPS_ANY_HOST", "").lower() == "true"):
        result["SERVER_HTTPS_ANY_HOST"] = "true"
        result["SERVER_HTTPS_WEB_PORTS"] = environment["SERVER_HTTPS_WEB_PORTS"]
    result.update({
        "NODE_ENV": "production",
        "NEXT_TELEMETRY_DISABLED": "1",
        "PORT": str(web_port),
        "HOSTNAME": environment.get("SERVER_WEB_BIND_HOST", "0.0.0.0"),
        "API_INTERNAL_URL": f"http://127.0.0.1:{api_port}",
    })
    return result

def main() -> int:
    try:
        apply_server_defaults(os.environ)
        from app.config import get_settings
        from app.domain.runtime import IdentityMode, RuntimeEdition

        https_enabled = bool(os.environ.get("SERVER_HTTPS_API_ORIGIN"))
        get_settings.cache_clear()
        settings = get_settings()
        profile = settings.validate_runtime_configuration()
        if settings.internal_service_token is None:
            raise ServerProcessError("SERVER_INTERNAL_TRANSPORT_TOKEN_REQUIRED")
        if (
            profile.edition is not RuntimeEdition.SERVER
            or profile.identity_mode is not IdentityMode.AUTHENTICATED
        ):
            raise ServerProcessError("SERVER_PROFILE_INVALID")
        port = int(os.environ.get("SERVER_API_PORT", str(settings.app_port)))
        if not 1 <= port <= 65535:
            raise ValueError("invalid API port")
        timeout = float(os.environ.get("SERVER_STOP_TIMEOUT_SECONDS", "30"))
        web_enabled_value = os.environ.get("SERVER_WEB_ENABLED", "false").lower()
        if web_enabled_value not in {"true", "false"}:
            raise ValueError("invalid web enable flag")
        web_enabled = web_enabled_value == "true"
        if https_enabled and not web_enabled:
            raise ValueError("Bundled HTTPS requires the Web component")
        api_bind_host = os.environ.get(
            "SERVER_API_BIND_HOST", "127.0.0.1" if web_enabled else settings.app_host,
        )
        worker_socket = worker_control_socket_path(
            settings.database_url,
            explicit_path=os.environ.get("SERVER_WORKER_CONTROL_SOCKET"),
        )
        max_workers_default = max(8, (os.cpu_count() or 4) * 2)
        max_workers = int(os.environ.get("SERVER_MAX_WORKERS", str(max_workers_default)))
        api_env = dict(os.environ)
        if worker_socket is not None:
            api_env["SERVER_WORKER_CONTROL_SOCKET"] = str(worker_socket)
        worker_command = (sys.executable, "-m", "app.workers.main")
        components = [
            Component(
                "api",
                (
                    sys.executable, "-m", "uvicorn", "app.main:app",
                    "--host", api_bind_host, "--port", str(port),
                ),
                environment=api_env,
            ),
            Component("worker", worker_command),
            Component(
                "verifier", (sys.executable, "-m", "app.container_setup"), required=False,
            ),
        ]
        if web_enabled:
            web_port = int(os.environ.get("SERVER_WEB_PORT", "3000"))
            if not 1 <= web_port <= 65535 or web_port == port:
                raise ValueError("invalid web port")
            web_root = Path(os.environ.get("SERVER_WEB_ROOT", "/opt/academate-web"))
            web_entry = Path(os.environ.get("SERVER_WEB_ENTRY", str(web_root / "server.js")))
            if not web_entry.is_absolute():
                raise ValueError("invalid Web entry path")
            components.append(Component(
                "web", ("node", str(web_entry)),
                environment=web_environment(os.environ, api_port=port, web_port=web_port),
            ))
            if https_enabled:
                from app.server_https import configure_proxy

                command, proxy_environment = configure_proxy(
                    os.environ, web_port=web_port, api_port=port,
                )
                components.append(Component("https", command, environment=proxy_environment))
        manager = ServerProcessManager(
            migration_command=(sys.executable, "-m", "alembic", "upgrade", "head"),
            components=components,
            status_file=Path(os.environ.get("SERVER_STATUS_FILE", str(DEFAULT_STATUS_FILE))),
            stop_timeout_seconds=timeout,
            worker_command=worker_command,
            worker_control_socket=worker_socket,
            max_workers=max_workers,
        )
        signal.signal(signal.SIGTERM, manager.request_stop)
        signal.signal(signal.SIGINT, manager.request_stop)
        become_child_subreaper()
        with installation_lock(installation_lock_path(settings.database_url)):
            return manager.run()
    except ServerProcessError as error:
        print(f"server failure={error}", file=sys.stderr)
    except (ValueError, OSError):
        print("server failure=SERVER_CONFIGURATION_OR_STORAGE_INVALID", file=sys.stderr)
    except Exception:
        print("server failure=SERVER_STARTUP_UNAVAILABLE", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
