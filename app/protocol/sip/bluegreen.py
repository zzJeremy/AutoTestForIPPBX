"""R-01-B 离线实现：SipManager 蓝绿双 cell / 零中断 socket 切换。

设计要点（详见 docs/design/bluegreen-sip-cell.md）：
- 每个 generation 独占一个 socket：``<socket_dir>/manager.<gen>.sock``；
- 当前入口 ``current_path``（默认 ``IPPBX_SIP_SOCKET_PATH`` 或
  ``<socket_dir>/manager.sock``）由符号链接指向当前 cell，切换使用
  “临时符号链接 + os.replace” 原子替换；文件系统不支持符号链接时退回
  原子替换的指针文件；
- 新 cell 必须先通过健康探测（默认 ``SipClient`` connect/ping）才允许切换；
  失败时清理新 cell，旧 current 保持不变；
- 切换成功后旧 cell 由注入的 ``drain_old(old_gen)`` 异步/显式排空
  （默认仅标记 draining，不强制终止，避免打断在途呼叫）；
- generation 分配使用目录内锁文件（``fcntl.flock``）串行化，单调递增，
  跨进程/并发安全。

本模块不读取任何凭据、不直接调用 systemctl，也不会自动操作真实服务；
默认 launcher 仅在显式调用（非 dry-run）时通过 subprocess.Popen 启动
``python -m app.protocol.sip.sip_manager``。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:  # POSIX（181 Linux）
    import fcntl
except ImportError:  # pragma: no cover - 非 POSIX 平台降级
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]

DEFAULT_SOCKET_DIR = "/run/sipp"
DEFAULT_CURRENT_FILENAME = "manager.sock"
SOCKET_FILE_RE = re.compile(r"^manager\.(\d+)\.sock$")
STATE_FILENAME = "bluegreen-state.json"
LOCK_FILENAME = ".bluegreen.lock"

ENV_SOCKET_DIR = "IPPBX_SIP_SOCKET_DIR"
ENV_SOCKET_PATH = "IPPBX_SIP_SOCKET_PATH"
ENV_READY_TIMEOUT = "IPPBX_SIP_BG_READY_TIMEOUT"
ENV_POLL_INTERVAL = "IPPBX_SIP_BG_POLL_INTERVAL"
ENV_REQUIRE_HEALTH = "IPPBX_SIP_BG_REQUIRE_HEALTH"
ENV_PROBE_TIMEOUT = "IPPBX_SIP_BG_PROBE_TIMEOUT"
ENV_STOP_TIMEOUT = "IPPBX_SIP_BG_STOP_TIMEOUT"

DEFAULT_READY_TIMEOUT = 15.0
DEFAULT_POLL_INTERVAL = 0.2
DEFAULT_PROBE_TIMEOUT = 2.0
DEFAULT_STOP_TIMEOUT = 3.0
DEFAULT_REQUIRE_HEALTH = True


# ---------------------------------------------------------------------------
# 异常（供 CLI 映射退出码）
# ---------------------------------------------------------------------------


class BlueGreenError(Exception):
    """蓝绿控制基础异常。"""


class InvalidInputError(BlueGreenError, ValueError):
    """非法参数/路径/generation（CLI exit 3）。"""


class EnvironmentBlockedError(BlueGreenError):
    """环境/ socket 不可用或未就绪（CLI exit 2）。"""


class ProvisionError(EnvironmentBlockedError):
    """新 cell 启动或健康等待失败。"""

    def __init__(self, message: str, *, generation: int | None = None, socket_path: str | None = None):
        super().__init__(message)
        self.generation = generation
        self.socket_path = socket_path


class SwitchError(EnvironmentBlockedError):
    """当前指针切换失败（旧 current 保持不变）。"""


# ---------------------------------------------------------------------------
# 纯工具函数
# ---------------------------------------------------------------------------


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("invalid %s; using default %.3f", name, default)
        return default
    if value != value or value in (float("inf"), float("-inf")) or value < minimum:
        logger.warning("out-of-range %s; using default %.3f", name, default)
        return default
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    logger.warning("invalid boolean %s; using default %s", name, default)
    return default


def _validate_generation(generation: Any) -> int:
    if isinstance(generation, bool) or not isinstance(generation, int):
        raise InvalidInputError(f"generation must be a positive integer: {generation!r}")
    if generation < 1:
        raise InvalidInputError(f"generation must be >= 1: {generation}")
    return generation


def _validate_path(raw: str | os.PathLike[str], label: str) -> Path:
    if raw is None:
        raise InvalidInputError(f"{label} is required")
    text = os.fspath(raw)
    if not isinstance(text, str) or not text.strip():
        raise InvalidInputError(f"{label} must be a non-empty path")
    if "\x00" in text:
        raise InvalidInputError(f"{label} contains NUL byte")
    # 拒绝路径穿越（在 abspath 规范化之前检查原始组成部分）
    raw_path = Path(text)
    if any(part == ".." for part in raw_path.parts):
        raise InvalidInputError(f"{label} must not contain '..': {text}")
    return Path(os.path.abspath(os.path.expanduser(text)))


def _parse_generation_from_name(name: str) -> int | None:
    match = SOCKET_FILE_RE.match(name)
    return int(match.group(1)) if match else None


def _parse_generation_from_target(target: str) -> int | None:
    if not target:
        return None
    return _parse_generation_from_name(Path(target).name)


def _format_command(command: str | Iterable[str] | None, generation: int, socket_path: str) -> list[str]:
    if command is None:
        return [sys.executable, "-m", "app.protocol.sip.sip_manager"]
    parts = shlex.split(command) if isinstance(command, str) else list(command)
    formatted: list[str] = []
    for part in parts:
        text = str(part)
        if "{" in text:
            try:
                text = text.format(generation=generation, socket_path=socket_path)
            except (KeyError, IndexError, ValueError):
                logger.warning("launcher command placeholder formatting failed; using raw argument")
        formatted.append(text)
    return formatted


def subprocess_launcher(
    command: str | Iterable[str] | None = None,
    *,
    cwd: str | os.PathLike[str] | None = None,
) -> Callable[[int, str], subprocess.Popen]:
    """返回默认 Popen launcher：启动独立 SipManager 进程并注入 cell socket 环境变量。

    诊断 generation 通过 IPPBX_SIP_BG_GENERATION 透传（只读/无敏感信息）。
    """

    def launcher(generation: int, socket_path: str) -> subprocess.Popen:
        cmd = _format_command(command, generation, socket_path)
        env = os.environ.copy()
        env[ENV_SOCKET_PATH] = str(socket_path)
        env[ENV_SOCKET_DIR] = str(Path(socket_path).parent)
        env["IPPBX_SIP_BG_GENERATION"] = str(generation)
        logger.info("launching SipManager generation=%s socket=%s", generation, socket_path)
        return subprocess.Popen(cmd, env=env, cwd=str(cwd or PROJECT_ROOT))

    return launcher


async def _default_probe_async(socket_path: str, timeout: float) -> bool:
    from app.protocol.sip.sip_client import SipClient

    client = SipClient(socket_path)
    try:
        await asyncio.wait_for(client.connect(), timeout=timeout)
        if not getattr(client, "_connected", False):
            return False
        response = await asyncio.wait_for(client.ping(), timeout=timeout)
        if response is None:
            return False
        if isinstance(response, Mapping):
            if response.get("running") is False:
                return False
            if response.get("exit_requested") is True:
                return False
        return True
    except Exception as exc:  # 探测失败只记录类型，避免日志泄露细节
        logger.info("probe failed socket=%s error=%s", socket_path, type(exc).__name__)
        return False
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


def default_probe(socket_path: str, *, timeout: float = DEFAULT_PROBE_TIMEOUT) -> bool:
    """默认健康探测：SipClient connect + ping + disconnect。"""
    async def _run() -> bool:
        return await _default_probe_async(str(socket_path), timeout)

    try:
        return bool(_run_sync(_run()))
    except Exception as exc:
        logger.info("probe invocation failed socket=%s error=%s", socket_path, type(exc).__name__)
        return False


def _run_sync(awaitable: Any) -> Any:
    """在同步 API 中运行 awaitable；若当前线程已有事件循环则转到工作线程。"""
    if not inspect.isawaitable(awaitable):
        return awaitable

    async def _await() -> Any:
        return await awaitable

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_await())

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(_await())).result()


def _atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    parent = path.parent
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _stop_handle(handle: Any, timeout: float = DEFAULT_STOP_TIMEOUT) -> bool:
    """尽力停止 launcher 返回的进程句柄（不用于未由本控制器启动的 PID）。"""
    if handle is None or isinstance(handle, (str, bytes)):
        return False
    stopped = False
    stop = getattr(handle, "stop", None)
    terminate = getattr(handle, "terminate", None)
    kill = getattr(handle, "kill", None)
    if callable(stop) and not callable(terminate):
        try:
            stop()
            stopped = True
        except Exception as exc:
            logger.warning("stop handle failed error=%s", type(exc).__name__)
        return stopped
    if callable(terminate):
        try:
            terminate()
            stopped = True
        except Exception as exc:
            logger.warning("terminate handle failed error=%s", type(exc).__name__)
    wait = getattr(handle, "wait", None)
    timed_out = False
    if callable(wait):
        try:
            try:
                wait(timeout=timeout)
            except TypeError:
                wait(timeout)
        except Exception as exc:
            if type(exc).__name__ == "TimeoutExpired":
                timed_out = True
            else:
                logger.info("wait handle ended error=%s", type(exc).__name__)
    poll = getattr(handle, "poll", None)
    alive = False
    if callable(poll):
        try:
            alive = poll() is None
        except Exception:
            alive = False
    if callable(kill) and (timed_out or alive):
        try:
            kill()
            stopped = True
        except Exception as exc:
            logger.warning("kill handle failed error=%s", type(exc).__name__)
    return stopped


def _handle_exited(handle: Any) -> bool:
    poll = getattr(handle, "poll", None)
    if not callable(poll):
        return False
    try:
        return poll() is not None
    except Exception:
        return False


def _handle_pid(handle: Any) -> int | None:
    if handle is None:
        return None
    pid = getattr(handle, "pid", None)
    return pid if isinstance(pid, int) else None


# ---------------------------------------------------------------------------
# 蓝绿控制器
# ---------------------------------------------------------------------------


class BlueGreenController:
    """管理 SipManager generation 的 provision / health / switch / rollback。"""

    def __init__(
        self,
        socket_dir: str | os.PathLike[str] | None = None,
        current_path: str | os.PathLike[str] | None = None,
        *,
        run_dir: str | os.PathLike[str] | None = None,
        launcher: Callable[[int, str], Any] | None = None,
        probe: Callable[[str], Any] | None = None,
        drain_old: Callable[[int], Any] | None = None,
        ready_timeout: float | None = None,
        poll_interval: float | None = None,
        require_health: bool | None = None,
        probe_timeout: float | None = None,
        stop_timeout: float | None = None,
    ):
        if socket_dir is not None and run_dir is not None:
            raise InvalidInputError("socket_dir and run_dir are mutually exclusive")
        raw_socket_dir = socket_dir if socket_dir is not None else run_dir
        if raw_socket_dir is None:
            raw_socket_dir = os.environ.get(ENV_SOCKET_DIR) or DEFAULT_SOCKET_DIR
        self.socket_dir = _validate_path(raw_socket_dir, "socket_dir")

        raw_current = current_path
        if raw_current is None:
            raw_current = os.environ.get(ENV_SOCKET_PATH) or (self.socket_dir / DEFAULT_CURRENT_FILENAME)
        self.current_path = _validate_path(raw_current, "current_socket")
        if SOCKET_FILE_RE.match(self.current_path.name):
            raise InvalidInputError("current_socket must not be a generation socket path")

        self.launcher = launcher
        self.probe = probe
        self.drain_old = drain_old
        self.ready_timeout = (
            _validate_timeout(ready_timeout, "ready_timeout")
            if ready_timeout is not None
            else _env_float(ENV_READY_TIMEOUT, DEFAULT_READY_TIMEOUT, minimum=0.0)
        )
        self.poll_interval = (
            _validate_timeout(poll_interval, "poll_interval", allow_zero=True)
            if poll_interval is not None
            else _env_float(ENV_POLL_INTERVAL, DEFAULT_POLL_INTERVAL, minimum=0.0)
        )
        self.require_health = (
            bool(require_health)
            if require_health is not None
            else _env_bool(ENV_REQUIRE_HEALTH, DEFAULT_REQUIRE_HEALTH)
        )
        self.probe_timeout = (
            _validate_timeout(probe_timeout, "probe_timeout")
            if probe_timeout is not None
            else _env_float(ENV_PROBE_TIMEOUT, DEFAULT_PROBE_TIMEOUT, minimum=0.0)
        )
        self.stop_timeout = (
            _validate_timeout(stop_timeout, "stop_timeout")
            if stop_timeout is not None
            else _env_float(ENV_STOP_TIMEOUT, DEFAULT_STOP_TIMEOUT, minimum=0.0)
        )
        self.state_path = self.socket_dir / STATE_FILENAME
        self.lock_path = self.socket_dir / LOCK_FILENAME
        self._handles: dict[int, Any] = {}
        self.last_switch: dict[str, Any] | None = None

    # ---- 路径与状态基础 ----

    @property
    def run_dir(self) -> Path:
        return self.socket_dir

    def socket_path_for(self, generation: int) -> Path:
        gen = _validate_generation(generation)
        path = self.socket_dir / f"manager.{gen}.sock"
        # 生成名只含数字；仍显式校验父目录，杜绝任何穿越可能。
        if path.parent != self.socket_dir:
            raise InvalidInputError(f"invalid socket path for generation {gen}")
        return path

    @contextmanager
    def _exclusive_lock(self):
        self.socket_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _read_state(self) -> dict[str, Any]:
        try:
            raw = self.state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            logger.warning("failed to read bluegreen state: %s", type(exc).__name__)
            return {}
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("corrupt bluegreen state file; treating as empty")
            return {}
        if not isinstance(data, dict):
            logger.warning("invalid bluegreen state root; treating as empty")
            return {}
        return data

    def _write_state(self, state: dict[str, Any]) -> None:
        state = dict(state)
        state["updated_at"] = time.time()
        payload = json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        _atomic_write_bytes(self.state_path, payload, mode=0o600)

    def _update_state(self, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._exclusive_lock():
            state = self._read_state()
            mutator(state)
            self._write_state(state)
            return state

    def _update_cell_state(self, generation: int, **fields: Any) -> None:
        gen = _validate_generation(generation)

        def mutate(state: dict[str, Any]) -> None:
            cells = state.setdefault("cells", {})
            if not isinstance(cells, dict):
                cells = {}
                state["cells"] = cells
            cell = cells.get(str(gen))
            if not isinstance(cell, dict):
                cell = {}
            cell.update({"generation": gen, **fields, "updated_at": time.time()})
            if fields.get("state") in {"active", "ready"} and "created_at" not in cell:
                cell["created_at"] = time.time()
            cells[str(gen)] = cell
            state["last_generation"] = max(self._last_generation(state), gen)

        try:
            self._update_state(mutate)
        except OSError as exc:
            logger.warning("state update failed gen=%s error=%s", gen, type(exc).__name__)

    def _remove_cell_state(self, generation: int) -> bool:
        gen = _validate_generation(generation)
        removed = False

        def mutate(state: dict[str, Any]) -> None:
            nonlocal removed
            cells = state.get("cells")
            if isinstance(cells, dict) and str(gen) in cells:
                cells.pop(str(gen), None)
                removed = True

        try:
            self._update_state(mutate)
        except OSError as exc:
            logger.warning("state remove failed gen=%s error=%s", gen, type(exc).__name__)
        return removed

    # ---- generation 分配 ----

    def _scan_generations(self, state: Mapping[str, Any] | None = None) -> set[int]:
        generations: set[int] = set()
        try:
            for entry in self.socket_dir.iterdir():
                gen = _parse_generation_from_name(entry.name)
                if gen is not None:
                    generations.add(gen)
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("failed to scan socket dir: %s", type(exc).__name__)
        if state is None:
            state = self._read_state()
        cells = state.get("cells") if isinstance(state, Mapping) else None
        if isinstance(cells, Mapping):
            for key in cells:
                try:
                    gen = int(key)
                except (TypeError, ValueError):
                    continue
                if gen >= 1:
                    generations.add(gen)
        current_gen = self.current_generation()
        if current_gen is not None:
            generations.add(current_gen)
        return generations

    def _last_generation(self, state: Mapping[str, Any]) -> int:
        try:
            value = int(state.get("last_generation", 0) or 0)
        except (TypeError, ValueError):
            value = 0
        return max(0, value)

    def peek_next_generation(self) -> int:
        """只读预览下一个 generation（不写状态/不分配）。"""
        state = self._read_state()
        generations = self._scan_generations(state)
        highest = max(generations) if generations else 0
        return max(highest, self._last_generation(state)) + 1

    def next_generation(self) -> int:
        """加锁分配单调递增 generation（并发/跨进程安全，失败也不复用）。"""
        with self._exclusive_lock():
            state = self._read_state()
            generations = self._scan_generations(state)
            highest = max(generations) if generations else 0
            generation = max(highest, self._last_generation(state)) + 1
            state["last_generation"] = generation
            self._write_state(state)
            return generation

    # ---- current 指针 ----

    def _pointer_info(self) -> dict[str, Any]:
        path = self.current_path
        if path.is_symlink():
            try:
                target = os.readlink(path)
            except OSError as exc:
                return {"mode": "symlink", "target": None, "generation": None, "error": type(exc).__name__}
            target_path = Path(target)
            if not target_path.is_absolute():
                target_path = path.parent / target_path
            return {
                "mode": "symlink",
                "target": str(target_path),
                "generation": _parse_generation_from_target(str(target_path)),
            }
        if path.exists():
            if path.is_file() and not path.is_socket():
                try:
                    content = path.read_text(encoding="utf-8", errors="replace")[:4096].strip()
                except OSError:
                    content = ""
                gen = _parse_generation_from_target(content)
                if content and gen is not None:
                    return {"mode": "pointer", "target": content, "generation": gen}
            return {"mode": "legacy", "target": str(path), "generation": None}
        return {"mode": "missing", "target": None, "generation": None}

    def current_generation(self) -> int | None:
        return self._pointer_info().get("generation")

    def _socket_exists(self, path: Path) -> bool:
        try:
            return path.exists() and not path.is_dir()
        except OSError:
            return False

    def _atomic_update_current(self, socket_path: Path) -> str:
        """原子替换 current：优先 symlink，失败退回原子指针文件。"""
        self.current_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_name = f".{self.current_path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
        tmp_path = self.current_path.parent / tmp_name
        try:
            os.symlink(str(socket_path), str(tmp_path))
            os.replace(str(tmp_path), str(self.current_path))
            return "symlink"
        except OSError as exc:
            try:
                if tmp_path.is_symlink() or tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            logger.warning(
                "symlink swap unavailable (%s); falling back to pointer file",
                type(exc).__name__,
            )
        # fallback：普通文件指针（同样是同目录临时文件 + os.replace 原子替换）
        _atomic_write_bytes(self.current_path, (str(socket_path) + "\n").encode("utf-8"), mode=0o644)
        return "pointer"

    # ---- 探测 ----

    def _resolve_probe(self, probe: Callable[[str], Any] | None) -> Callable[[str], Any]:
        if probe is not None:
            return probe
        if self.probe is not None:
            return self.probe
        timeout = self.probe_timeout

        def _probe(path: str) -> bool:
            return default_probe(path, timeout=timeout)

        return _probe

    def _invoke_probe(self, probe: Callable[[str], Any], socket_path: str) -> bool:
        try:
            result = probe(socket_path)
            if inspect.isawaitable(result):
                result = _run_sync(result)
            return bool(result)
        except Exception as exc:
            logger.info(
                "health probe exception socket=%s error=%s",
                socket_path,
                type(exc).__name__,
            )
            return False

    def _wait_ready(
        self,
        generation: int,
        socket_path: Path,
        handle: Any,
        probe: Callable[[str], Any],
        ready_timeout: float,
        poll_interval: float,
    ) -> tuple[bool, str]:
        deadline = time.monotonic() + ready_timeout
        while True:
            if _handle_exited(handle):
                return False, "process_exited"
            if self._socket_exists(socket_path):
                if not self.require_health:
                    return True, "socket_ready"
                if self._invoke_probe(probe, str(socket_path)):
                    if _handle_exited(handle):
                        return False, "process_exited"
                    return True, "healthy"
            now = time.monotonic()
            if now >= deadline:
                return False, "timeout"
            sleep_for = poll_interval if poll_interval > 0 else 0.001
            remaining = deadline - now
            if remaining > 0:
                time.sleep(min(sleep_for, remaining))
            logger.debug("waiting for cell generation=%s socket=%s", generation, socket_path)

    # ---- launcher / 清理 ----

    def _default_launcher(self) -> Callable[[int, str], Any]:
        if self.launcher is not None:
            return self.launcher
        return subprocess_launcher()

    def _spawn_command(self, command: str | Iterable[str], generation: int, socket_path: Path) -> subprocess.Popen:
        cmd = _format_command(command, generation, str(socket_path))
        env = os.environ.copy()
        env[ENV_SOCKET_PATH] = str(socket_path)
        env[ENV_SOCKET_DIR] = str(self.socket_dir)
        env["IPPBX_SIP_BG_GENERATION"] = str(generation)
        return subprocess.Popen(cmd, env=env, cwd=str(PROJECT_ROOT))

    def _safe_unlink_socket(self, generation: int, socket_path: Path | None = None) -> bool:
        gen = _validate_generation(generation)
        path = socket_path or self.socket_path_for(gen)
        if path.parent != self.socket_dir:
            return False
        try:
            if path.exists() or path.is_symlink():
                path.unlink()
                return True
        except OSError as exc:
            logger.warning("cleanup socket failed gen=%s error=%s", gen, type(exc).__name__)
        return False

    # ---- 公开操作 ----

    def provision_generation(
        self,
        launcher: Callable[[int, str], Any] | None = None,
        *,
        probe: Callable[[str], Any] | None = None,
        ready_timeout: float | None = None,
        poll_interval: float | None = None,
        switch: bool = False,
        drain_old: Callable[[int], Any] | None = None,
    ) -> dict[str, Any]:
        """启动新 generation 并等待健康；失败时清理新 cell 且不改 current。"""
        try:
            self.socket_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise EnvironmentBlockedError(
                f"socket_dir unavailable: {self.socket_dir} ({type(exc).__name__})"
            ) from exc

        generation = self.next_generation()
        socket_path = self.socket_path_for(generation)
        if self._socket_exists(socket_path):
            raise ProvisionError(
                f"target socket already exists: {socket_path}",
                generation=generation,
                socket_path=str(socket_path),
            )

        timeout = (
            _validate_timeout(ready_timeout, "ready_timeout", allow_zero=True)
            if ready_timeout is not None
            else self.ready_timeout
        )
        poll = (
            _validate_timeout(poll_interval, "poll_interval", allow_zero=True)
            if poll_interval is not None
            else self.poll_interval
        )
        probe_fn = self._resolve_probe(probe)
        launcher_fn = launcher or self._default_launcher()

        handle: Any = None
        try:
            try:
                handle = launcher_fn(generation, str(socket_path))
            except Exception as exc:
                raise ProvisionError(
                    f"launcher failed for generation {generation}: {type(exc).__name__}",
                    generation=generation,
                    socket_path=str(socket_path),
                ) from exc
            if isinstance(handle, (str, bytes, list, tuple)):
                command = handle.decode() if isinstance(handle, bytes) else handle
                handle = self._spawn_command(command, generation, socket_path)
            if handle is not None:
                self._handles[generation] = handle
            self._update_cell_state(
                generation,
                state="starting",
                socket_path=str(socket_path),
                pid=_handle_pid(handle),
            )
            ready, reason = self._wait_ready(
                generation, socket_path, handle, probe_fn, timeout, poll
            )
            if not ready:
                raise ProvisionError(
                    f"generation {generation} not ready: {reason}",
                    generation=generation,
                    socket_path=str(socket_path),
                )
            self._update_cell_state(
                generation,
                state="ready",
                socket_path=str(socket_path),
                pid=_handle_pid(handle),
            )
        except BaseException as exc:
            if handle is not None:
                _stop_handle(handle, self.stop_timeout)
            self._handles.pop(generation, None)
            self._safe_unlink_socket(generation, socket_path)
            self._remove_cell_state(generation)
            if isinstance(exc, ProvisionError):
                raise
            if isinstance(exc, Exception):
                raise ProvisionError(
                    f"generation {generation} provision failed: {type(exc).__name__}",
                    generation=generation,
                    socket_path=str(socket_path),
                ) from exc
            raise

        result: dict[str, Any] = {
            "generation": generation,
            "socket_path": str(socket_path),
            "healthy": True,
            "state": "ready",
            "switched": False,
            "previous_generation": None,
        }
        if switch:
            try:
                old_generation = self.switch_current(
                    generation, probe=probe_fn, drain_old=drain_old
                )
            except BaseException:
                if handle is not None:
                    _stop_handle(handle, self.stop_timeout)
                self._handles.pop(generation, None)
                self._safe_unlink_socket(generation, socket_path)
                self._remove_cell_state(generation)
                raise
            result["switched"] = True
            result["previous_generation"] = old_generation
            result["state"] = "active"
        return result

    def start_new_cell(
        self,
        launcher: Callable[[int, str], Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """``provision_generation`` 的别名。"""
        return self.provision_generation(launcher, **kwargs)

    def switch_current(
        self,
        generation: int,
        *,
        probe: Callable[[str], Any] | None = None,
        drain_old: Callable[[int], Any] | None = None,
    ) -> int | None:
        """校验目标健康后原子切换 current；失败抛 SwitchError 且旧 current 不变。"""
        gen = _validate_generation(generation)
        socket_path = self.socket_path_for(gen)
        if not self._socket_exists(socket_path):
            raise SwitchError(f"target socket missing: {socket_path}")
        probe_fn = self._resolve_probe(probe)
        if self.require_health and not self._invoke_probe(probe_fn, str(socket_path)):
            raise SwitchError(f"target socket unhealthy: {socket_path}")

        old_generation = self.current_generation()
        try:
            mode = self._atomic_update_current(socket_path)
        except OSError as exc:
            raise SwitchError(
                f"current pointer update failed: {type(exc).__name__}"
            ) from exc

        self._update_cell_state(
            gen,
            state="active",
            socket_path=str(socket_path),
        )
        self.last_switch = {
            "generation": gen,
            "previous_generation": old_generation,
            "mode": mode,
            "drain_error": None,
        }
        if old_generation is not None and old_generation != gen:
            old_path = self.socket_path_for(old_generation)
            self._update_cell_state(
                old_generation,
                state="draining",
                socket_path=str(old_path),
            )
            callback = drain_old if drain_old is not None else self.drain_old
            if callback is not None:
                try:
                    callback(old_generation)
                except Exception as exc:
                    logger.warning(
                        "drain_old failed old_generation=%s error=%s",
                        old_generation,
                        type(exc).__name__,
                    )
                    self.last_switch["drain_error"] = type(exc).__name__
        logger.info(
            "switched current generation=%s previous=%s mode=%s",
            gen,
            old_generation,
            mode,
        )
        return old_generation

    def rollback(
        self,
        previous_generation: int,
        *,
        probe: Callable[[str], Any] | None = None,
        drain_old: Callable[[int], Any] | None = None,
    ) -> int | None:
        """回滚到既有 generation（同样要求目标 socket 存在且健康）。"""
        gen = _validate_generation(previous_generation)
        old_generation = self.switch_current(gen, probe=probe, drain_old=drain_old)
        if self.last_switch is not None:
            self.last_switch["action"] = "rollback"
        return old_generation

    def drain_and_stop(
        self,
        generation: int,
        *,
        drain: Callable[[int], Any] | None = None,
        remove_socket: bool = False,
    ) -> dict[str, Any]:
        """排空并停止旧 generation（拒绝停止当前 generation）。"""
        gen = _validate_generation(generation)
        if gen == self.current_generation():
            raise InvalidInputError(f"refusing to drain current generation {gen}")
        result: dict[str, Any] = {
            "generation": gen,
            "drained": False,
            "stopped": False,
            "socket_removed": False,
            "drain_error": None,
            "stop_error": None,
        }
        callback = drain if drain is not None else self.drain_old
        if callback is not None:
            try:
                callback(gen)
                result["drained"] = True
            except Exception as exc:
                result["drain_error"] = type(exc).__name__
        handle = self._handles.pop(gen, None)
        if handle is not None:
            try:
                result["stopped"] = bool(_stop_handle(handle, self.stop_timeout))
            except Exception as exc:
                result["stop_error"] = type(exc).__name__
        if remove_socket:
            result["socket_removed"] = self._safe_unlink_socket(gen)
        self._update_cell_state(gen, state="stopped", socket_path=str(self.socket_path_for(gen)))
        return result

    def cleanup_generation(self, generation: int) -> dict[str, Any]:
        """清理非当前 generation 的 socket/状态（不触碰 current 指针）。"""
        gen = _validate_generation(generation)
        if gen == self.current_generation():
            raise InvalidInputError(f"refusing to clean current generation {gen}")
        handle = self._handles.pop(gen, None)
        stopped = False
        if handle is not None:
            stopped = bool(_stop_handle(handle, self.stop_timeout))
        socket_removed = self._safe_unlink_socket(gen)
        state_removed = self._remove_cell_state(gen)
        return {
            "generation": gen,
            "socket_path": str(self.socket_path_for(gen)),
            "socket_removed": socket_removed,
            "state_removed": state_removed,
            "stopped": stopped,
        }

    # ---- 观测 ----

    def list_cells(self, probe: Callable[[str], Any] | None = None) -> list[dict[str, Any]]:
        state = self._read_state()
        current_gen = self.current_generation()
        generations = self._scan_generations(state)
        cells_state = state.get("cells") if isinstance(state.get("cells"), Mapping) else {}
        result: list[dict[str, Any]] = []
        for gen in sorted(generations):
            path = self.socket_path_for(gen)
            exists = self._socket_exists(path)
            is_socket = False
            try:
                is_socket = path.is_socket()
            except OSError:
                is_socket = False
            meta = cells_state.get(str(gen)) if isinstance(cells_state, Mapping) else None
            if not isinstance(meta, Mapping):
                meta = {}
            if current_gen == gen:
                default_state = "active"
            elif exists:
                default_state = "ready"
            else:
                default_state = "missing"
            item: dict[str, Any] = {
                "generation": gen,
                "socket_path": str(path),
                "exists": exists,
                "is_socket": is_socket,
                "alive": exists,
                "current": current_gen == gen,
                "state": meta.get("state") or default_state,
            }
            if meta.get("pid") is not None:
                item["pid"] = meta.get("pid")
            if probe is not None:
                item["healthy"] = self._invoke_probe(probe, str(path)) if exists else False
            result.append(item)
        return result

    def status(self, probe: Callable[[str], Any] | None = None) -> dict[str, Any]:
        state = self._read_state()
        pointer = self._pointer_info()
        cells = self.list_cells(probe=probe)
        current_gen = pointer.get("generation")
        current_exists = self._socket_exists(self.current_path)
        known_max = max((cell["generation"] for cell in cells), default=0)
        return {
            "socket_dir": str(self.socket_dir),
            "socket_dir_exists": self.socket_dir.is_dir(),
            "current_socket": str(self.current_path),
            "current_mode": pointer.get("mode"),
            "current_target": pointer.get("target"),
            "current_generation": current_gen,
            "current_exists": current_exists,
            "current_healthy": (
                self._invoke_probe(probe, str(self.current_path))
                if probe is not None and current_exists
                else None
            ),
            "cells": cells,
            "last_generation": max(self._last_generation(state), known_max),
            "state_file": str(self.state_path),
            "require_health": self.require_health,
        }


def _validate_timeout(value: Any, label: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidInputError(f"{label} must be a number: {value!r}")
    result = float(value)
    if result != result or result in (float("inf"), float("-inf")):
        raise InvalidInputError(f"{label} must be finite")
    if result < 0 or (result == 0 and not allow_zero):
        raise InvalidInputError(f"{label} must be {'>= 0' if allow_zero else '> 0'}: {result}")
    return result
