"""BetterMas 内置失败录屏控制器。

复用随 BetterMas 分发的轻录屏无界面源码：后台维持最近一段时间的分段缓冲，
任务失败时通过 ``obs.save_replay`` 服务合并并保存回放。
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auto_mas_core.execution_session import is_worker
from auto_mas_core.host.utils import (
    ProcessRunner,
    get_logger,
    is_remote_request,
    process_platform,
)

from .log_summary import DEFAULT_DAYS as LOG_DEFAULT_DAYS
from .log_summary import MAX_DAYS as LOG_MAX_DAYS
from .recorder import (
    CAPTURE_MODE_FULLSCREEN,
    CAPTURE_MODE_WINDOW,
    DaemonRecorder,
    RecorderError,
    RecorderOptions,
    ReplayResult,
    ensure_executable,
    normalize_buffer_seconds,
    normalize_capture_mode,
    normalize_fps,
    prune_recordings,
    record_once,
)

logger = get_logger("BetterMas")

# 主进程里等待支持的游戏/模拟器或任务启动时，不启动后台录屏进程。
# 进程扫描间隔用于降低空闲轮询开销；停止前保留很短宽限期，避免启动器/脚本切换时反复启停。
TRIGGER_SCAN_INTERVAL = 1.5
STANDBY_GRACE_SECONDS = 5.0

# 日志报错自动快照：报错行到达后稍等片刻再保存，让报错后的画面也能进入缓冲；
# 冷却至少覆盖一次完整缓冲（避免刚保存清空分段后又立刻存出很短的片段），每轮任务最多 N 次。
AUTO_SNAPSHOT_DELAY_SECONDS = 3.0
AUTO_SNAPSHOT_COOLDOWN_MIN_SECONDS = 60.0
AUTO_SNAPSHOT_COOLDOWN_MARGIN_SECONDS = 30.0
AUTO_SNAPSHOT_MAX_PER_TASK = 3
AUTO_SNAPSHOT_REASON = "log-error"


@dataclass(frozen=True)
class RunningSupportedProcess:
    """扫描到的受支持游戏/模拟器进程及其 Windows 会话。"""

    name: str
    pid: int
    session_id: int | None = None


def supported_process_names() -> set[str]:
    """脚本预设与当前已配置托管涉及的进程名（均为小写文件名）。"""
    names: set[str] = set()
    try:
        from .catalog import GAME_PRESETS, _configured_scripts
    except Exception:
        return names
    for preset in GAME_PRESETS:
        for raw in preset.get("processes") or ():
            name = os.path.basename(str(raw).strip()).lower()
            if name:
                names.add(name)
    try:
        scripts = _configured_scripts()
    except Exception:
        scripts = []
    for script in scripts:
        raw = str(script.get("process") or "").strip()
        if raw:
            names.add(os.path.basename(raw).lower())
    return names


def _process_session_id(pid: int) -> int | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        session_id = ctypes.c_ulong(0)
        if ctypes.windll.kernel32.ProcessIdToSessionId(
            ctypes.c_ulong(int(pid)), ctypes.byref(session_id)
        ):
            return int(session_id.value)
    except Exception:
        pass
    return None


def current_process_session_id() -> int | None:
    return _process_session_id(os.getpid())


def scan_running_supported_processes(
    names: set[str] | None = None,
) -> list[RunningSupportedProcess]:
    """只返回受支持的游戏/模拟器进程，附带会话号以区分主桌面与桌面分身。"""
    known = supported_process_names() if names is None else names
    if not known:
        return []
    try:
        import psutil  # type: ignore
    except Exception:
        return []
    found: list[RunningSupportedProcess] = []
    try:
        iterator = psutil.process_iter(["pid", "name"])
    except Exception:
        return []
    for proc in iterator:
        try:
            info = proc.info
            name = str(info.get("name") or "")
            if not name or name.lower() not in known:
                continue
            pid = int(info.get("pid") or 0)
            if pid <= 0:
                continue
            found.append(
                RunningSupportedProcess(
                    name=name,
                    pid=pid,
                    session_id=_process_session_id(pid),
                )
            )
        except Exception:
            continue
    return found


EXPLORER_TOPMOST_SECONDS = 1.5


def _set_explorer_window_topmost(hwnd: int, topmost: bool) -> bool:
    """设置 / 恢复资源管理器窗口的置顶状态。"""
    if not hwnd or sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_SHOWWINDOW = 0x0040
    hwnd_value = wintypes.HWND(hwnd)
    # HWND_TOPMOST = -1，HWND_NOTOPMOST = -2；必须按指针宽度传参。
    after = wintypes.HWND(ctypes.c_void_p(-1 if topmost else -2).value)
    return bool(
        user32.SetWindowPos(
            hwnd_value,
            after,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
        )
    )


def _restore_explorer_window(hwnd: int) -> None:
    try:
        _set_explorer_window_topmost(int(hwnd), False)
    except Exception:
        logger.debug("bettermas: 恢复资源管理器窗口置顶状态失败", exc_info=True)


def _topmost_explorer_window(hwnd: int) -> bool:
    """把资源管理器窗口短暂提到最前并置顶，避免被 AUTO-MAS 主窗口挡住。"""
    if not hwnd:
        return False
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    SW_RESTORE = 9
    SW_SHOW = 5
    hwnd_value = wintypes.HWND(hwnd)
    if user32.IsIconic(hwnd_value):
        user32.ShowWindow(hwnd_value, SW_RESTORE)
    else:
        user32.ShowWindow(hwnd_value, SW_SHOW)
    placed = _set_explorer_window_topmost(hwnd, True)
    if placed:
        # 只短暂置顶，随后恢复非置顶，避免资源管理器永久盖住其他窗口 / 游戏。
        try:
            timer = threading.Timer(
                EXPLORER_TOPMOST_SECONDS,
                _restore_explorer_window,
                args=(int(hwnd),),
            )
            timer.daemon = True
            timer.start()
        except Exception:
            logger.debug("bettermas: 调度资源管理器窗口恢复置顶失败", exc_info=True)
            _restore_explorer_window(hwnd)
    user32.SetForegroundWindow(hwnd_value)
    user32.BringWindowToTop(hwnd_value)
    return placed


def _explorer_window_for_folder(folder: Path) -> int | None:
    """通过 Shell.Application 找到打开指定文件夹的资源管理器窗口句柄。"""
    import win32com.client  # type: ignore[import-not-found]

    target = os.path.normcase(os.path.abspath(str(folder)))
    try:
        windows = win32com.client.Dispatch("Shell.Application").Windows()
        candidates = list(windows)
    except Exception:
        candidates = []
    for window in candidates:
        try:
            hwnd = int(window.HWND or 0)
            if not hwnd:
                continue
            self_item = getattr(getattr(window.Document, "Folder", None), "Self", None)
            current = str(getattr(self_item, "Path", "") or "")
            if current and os.path.normcase(os.path.abspath(current)) == target:
                return hwnd
        except Exception:
            continue
    return None


def _find_explorer_by_title(folder: Path) -> int | None:
    """兜底：按窗口标题查找刚打开的资源管理器窗口。"""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    target = folder.name.casefold()
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _callback(hwnd, _lparam):
        try:
            class_name = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, class_name, 64)
            if class_name.value not in {"CabinetWClass", "ExploreWClass"}:
                return True
            if not user32.IsWindowVisible(hwnd):
                return True
            title = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title, 512)
            if target and target in str(title.value).casefold():
                found.append(int(hwnd))
                return False
        except Exception:
            pass
        return True

    user32.EnumWindows(_callback, 0)
    return found[0] if found else None


def _select_in_explorer(path: Path) -> None:
    import pythoncom  # type: ignore[import-not-found]
    from win32com.shell import shell  # type: ignore[import-not-found]

    pythoncom.CoInitialize()
    try:
        item, _ = shell.SHParseDisplayName(str(path), 0)
        shell.SHOpenFolderAndSelectItems(item, [], 0)
    finally:
        pythoncom.CoUninitialize()

    folder = path.parent
    deadline = time.monotonic() + 2.0
    hwnd: int | None = None
    while time.monotonic() < deadline:
        hwnd = _explorer_window_for_folder(folder) or _find_explorer_by_title(folder)
        if hwnd:
            break
        time.sleep(0.1)
    if hwnd:
        _topmost_explorer_window(hwnd)


def _open_folder_in_explorer(folder: Path) -> None:
    import os

    os.startfile(str(folder))  # type: ignore[attr-defined]
    deadline = time.monotonic() + 2.0
    hwnd: int | None = None
    try:
        while time.monotonic() < deadline:
            hwnd = _explorer_window_for_folder(folder) or _find_explorer_by_title(folder)
            if hwnd:
                break
            time.sleep(0.1)
    except Exception:
        hwnd = None
    if hwnd:
        _topmost_explorer_window(hwnd)


async def _open_folder(folder: Path) -> None:
    if sys.platform == "win32":
        await asyncio.to_thread(_open_folder_in_explorer, folder)
        return
    await process_platform.platform_process.open_protocol(str(folder))


async def _reveal(path: Path) -> None:
    if sys.platform == "win32":
        await asyncio.to_thread(_select_in_explorer, path)
        return
    if sys.platform == "darwin":
        result = await ProcessRunner.run_process("/usr/bin/open", "-R", str(path))
        if result.returncode:
            raise OSError("无法打开文件位置")
        return
    if sys.platform == "linux" and Path("/usr/bin/gdbus").is_file():
        result = await ProcessRunner.run_process(
            "/usr/bin/gdbus",
            "call",
            "--session",
            "--dest",
            "org.freedesktop.FileManager1",
            "--object-path",
            "/org/freedesktop/FileManager1",
            "--method",
            "org.freedesktop.FileManager1.ShowItems",
            f"['{path.as_uri()}']",
            "",
            timeout=5,
        )
        if result.returncode == 0:
            return
    await process_platform.platform_process.open_protocol(str(path.parent))


class RecorderController:
    """管理内置录屏后台进程与回放保存生命周期。"""

    def __init__(
        self, plugin: Any, data_dir: Path, *, worker: bool | None = None
    ) -> None:
        self._plugin = plugin
        self.data_dir = Path(data_dir)
        self._worker = is_worker() if worker is None else bool(worker)
        self._runtime: DaemonRecorder | None = None
        self._task: asyncio.Task[None] | None = None
        self._lock: asyncio.Lock | None = None
        self._retry_after = 0.0
        self._shutting_down = False
        self._state = "stopped"
        self._error = ""
        self._message_key = "idle"
        self._message_detail = ""
        self._last_path: Path | None = None
        self._last_failed = False
        self._testing = False
        self._saving_replay = False
        self._cleanup_signature: tuple[str, int, float] | None = None
        self._next_cleanup_at = 0.0
        self._idle_since: float | None = None
        self._next_trigger_scan = 0.0
        self._cached_processes: list[RunningSupportedProcess] = []
        self._window_processes_cache: tuple[str, ...] = ()
        self._next_window_processes_scan = 0.0
        self._remote_active = False
        self._notify_tasks: set[asyncio.Task[Any]] = set()
        self._last_snapshot_path: Path | None = None
        self._last_snapshot_reason = ""
        self._last_auto_snapshot_at = 0.0
        self._auto_snapshot_count = 0
        self._auto_snapshot_task: asyncio.Task[Any] | None = None
        self._auto_snapshot_scope: str | None = None
        self._pending_auto_snapshot_scope: str | None = None

    # ── 配置映射 ────────────────────────────────────────────────────────────

    def _group(self) -> Any:
        cfg = getattr(self._plugin, "config", None)
        return getattr(cfg, "Recorder", None)

    def enabled(self) -> bool:
        return bool(getattr(self._group(), "Enabled", False))

    def auto_snapshot_enabled(self) -> bool:
        """日志报错自动快照开关（默认开启，仅在内置录屏启用并持有回放服务时生效）。"""
        return bool(getattr(self._group(), "AutoSnapshotOnLogError", True))

    def options(self) -> RecorderOptions:
        group = self._group()
        buffer_seconds = normalize_buffer_seconds(
            getattr(group, "BufferSeconds", 60)
        )
        segment_seconds = int(getattr(group, "SegmentSeconds", 8) or 8)
        capture_mode = normalize_capture_mode(getattr(group, "CaptureMode", ""))
        return RecorderOptions(
            buffer_seconds=buffer_seconds,
            segment_seconds=max(2, min(segment_seconds, buffer_seconds)),
            fps=normalize_fps(getattr(group, "Fps", 30)),
            resolution=str(getattr(group, "Resolution", "original") or "original"),
            capture_mode=capture_mode,
            window_processes=(
                self._window_process_names()
                if capture_mode == CAPTURE_MODE_WINDOW
                else ()
            ),
            show_cursor=bool(getattr(group, "ShowCursor", True)),
            record_system_audio=bool(getattr(group, "RecordSystemAudio", False)),
            hardware_encoding=bool(getattr(group, "HardwareEncoding", True)),
        )

    def _window_process_names(self) -> tuple[str, ...]:
        """窗口模式下的目标进程名列表；定期刷新避免每个巡检周期重复扫描配置。"""
        now = time.monotonic()
        if now >= self._next_window_processes_scan:
            try:
                self._window_processes_cache = tuple(sorted(supported_process_names()))
            except Exception:
                self._window_processes_cache = ()
            self._next_window_processes_scan = now + 5.0
        return self._window_processes_cache

    def configured_save_dir(self) -> str:
        group = self._group()
        return str(getattr(group, "SaveDir", "") or "").strip().strip('"')

    def replays_dir(self) -> Path:
        raw = self.configured_save_dir()
        if not raw:
            return self.data_dir / "replays"
        path = Path(os.path.expandvars(raw)).expanduser()
        if not path.is_absolute():
            path = self.data_dir / path
        path = Path(os.path.abspath(str(path)))
        if path.exists() and not path.is_dir():
            raise RecorderError(f"保存位置不是文件夹：{path}")
        return path

    def attach_to_notification(self) -> bool:
        return bool(getattr(self._group(), "AttachToNotification", False))

    def _owns_replay_service(self) -> bool:
        """官方 OBS 回放 / 旧版 light_recorder 或其他插件占用 obs.save_replay 时由对方接管。"""
        plugin = self._plugin
        if hasattr(plugin, "_owns_replay_service"):
            return bool(getattr(plugin, "_owns_replay_service"))
        return True

    def _standby_message_key(self) -> str:
        """录制器让出回放服务时的待命提示：官方 OBS 插件与旧版插件区分显示。"""
        plugin = self._plugin
        key = str(getattr(plugin, "_replay_service_standby_key", "") or "")
        return key or "legacyRecorder"

    def configured_clean_days(self) -> int:
        """自动清理单独设置的保留天数；0 表示跟随日志汇总天数。"""
        group = self._group()
        try:
            days = int(getattr(group, "AutoCleanDays", 0) or 0)
        except (TypeError, ValueError):
            days = 0
        return max(0, min(LOG_MAX_DAYS, days))

    def cleanup_settings(self) -> tuple[str, int, float]:
        """返回 (清理模式, 实际保留天数, 容量上限 GB)；保留天数未单独设置时跟随日志汇总。"""
        group = self._group()
        mode = str(getattr(group, "AutoCleanMode", "off") or "off").strip().lower()
        if mode not in {"off", "time", "size"}:
            mode = "off"
        try:
            size_gb = float(getattr(group, "AutoCleanSizeGB", 5.0) or 5.0)
        except (TypeError, ValueError):
            size_gb = 5.0
        size_gb = max(0.1, min(500.0, size_gb))
        configured_days = self.configured_clean_days()
        if configured_days > 0:
            days = configured_days
        else:
            log_group = getattr(getattr(self._plugin, "config", None), "LogSummary", None)
            try:
                days = int(getattr(log_group, "Days", LOG_DEFAULT_DAYS) or LOG_DEFAULT_DAYS)
            except (TypeError, ValueError):
                days = LOG_DEFAULT_DAYS
            days = max(1, min(LOG_MAX_DAYS, days))
        return mode, days, size_gb

    # ── 按需启停判据 ────────────────────────────────────────────────────────

    def _active_task_info(self) -> dict[str, Any]:
        runtime = getattr(self._plugin, "_runtime", None)
        if runtime is not None and hasattr(runtime, "active_task_info"):
            try:
                info = runtime.active_task_info()
            except Exception:
                info = None
            if isinstance(info, dict) and info.get("active"):
                return info
        return {"active": False, "executionSession": "main"}

    def _auto_snapshot_task_scope(self) -> str | None:
        info = self._active_task_info()
        if not info.get("active"):
            return None
        task_id = str(info.get("taskId") or "").strip()
        started_at = str(info.get("startedAt") or "").strip()
        session_seq = str(info.get("taskSessionSeq") or "").strip()
        parts: list[str] = []
        if task_id:
            parts.append(f"task:{task_id}")
        if session_seq:
            parts.append(f"run:{session_seq}")
        if started_at:
            parts.append(f"started:{started_at}")
        return "|".join(parts) or None

    def _sync_auto_snapshot_task_scope(self) -> str | None:
        """任务边界切换时清零自动快照次数与冷却，保证“每轮任务最多 N 次”。"""
        scope = self._auto_snapshot_task_scope()
        if scope is None:
            if self._auto_snapshot_scope is not None:
                self._auto_snapshot_scope = None
                self._auto_snapshot_count = 0
                self._last_auto_snapshot_at = 0.0
            return scope
        if scope != self._auto_snapshot_scope:
            self._auto_snapshot_scope = scope
            self._auto_snapshot_count = 0
            self._last_auto_snapshot_at = 0.0
        return scope

    @staticmethod
    def _child_session_id() -> int | None:
        try:
            from app.execution_session import child_provider

            if not child_provider.is_active():
                return None
            session = child_provider.session
            sid = getattr(session, "session_id", None) if session is not None else None
            return int(sid) if sid is not None else None
        except Exception:
            return None

    def _trigger_state(self) -> tuple[bool, bool, str]:
        """返回 (是否需要录屏, 是否由目标会话内录制器接管, 原因/目标)。

        主进程只负责主桌面：检测到 BetterMas 任务或受支持的游戏/模拟器进程时才加载
        录屏进程；任务/进程运行在桌面分身等独立会话时，录制由会话内 worker 接管，
        主进程不重复启动本地录屏。
        """
        info = self._active_task_info()
        if info.get("active"):
            kind = str(info.get("executionSession") or "main").strip().lower() or "main"
            if kind != "main":
                return True, True, kind
            return True, False, "task"
        now = time.monotonic()
        if now >= self._next_trigger_scan:
            try:
                self._cached_processes = scan_running_supported_processes()
            except Exception:
                self._cached_processes = []
            self._next_trigger_scan = now + TRIGGER_SCAN_INTERVAL
        processes = self._cached_processes
        if not processes:
            return False, False, ""
        child_sid = self._child_session_id()
        main_sid = current_process_session_id()
        for proc in processes:
            sid = proc.session_id
            if child_sid is not None and sid == child_sid:
                return True, True, "child_session"
            if main_sid is None or sid is None or sid == main_sid:
                return True, False, "game"
        # 受支持的游戏跑在主进程不可见的其他会话：不误录主桌面，也不在待命态空占资源。
        return True, True, "session"

    async def _stop_runtime_locked(self) -> None:
        runtime = self._runtime
        if runtime is not None:
            self._runtime = None
            await runtime.stop()

    def _create_runtime(self, options: RecorderOptions) -> DaemonRecorder:
        """主进程使用共享缓冲目录；执行器 worker 使用独立缓冲目录，避免与主桌面录制器的分段/控制文件互相覆盖。"""
        if self._worker:
            return DaemonRecorder(
                self.data_dir,
                options,
                buffer_dir=self.data_dir / "buffer-workers" / str(os.getpid()),
            )
        return DaemonRecorder(self.data_dir, options)

    # ── 生命周期 ────────────────────────────────────────────────────────────

    def _ensure_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def start(self) -> None:
        # worker 只在桌面分身/本地多用户等独立执行会话中运行，它本身就位于目标会话内，
        # 由 worker 内的录制器捕获该会话画面，主进程只负责主桌面。
        if sys.platform != "win32":
            return
        self._ensure_lock()
        self._shutting_down = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._supervise(), name="bettermas-recorder-supervisor"
            )

    async def stop(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        lock = self._lock
        if lock is not None:
            async with lock:
                if self._runtime is not None:
                    await self._runtime.stop()
                    self._runtime = None
        elif self._runtime is not None:
            await self._runtime.stop()
            self._runtime = None
        await self._drain_notifications(timeout=5.0)
        self._retry_after = 0.0
        self._idle_since = None
        self._remote_active = False
        self._state = "stopped"
        self._error = ""
        self._message_key = "idle"
        self._message_detail = ""
        self._last_failed = False
        self._auto_snapshot_count = 0
        self._last_auto_snapshot_at = 0.0
        self._auto_snapshot_scope = None
        snapshot_task = self._auto_snapshot_task
        self._auto_snapshot_task = None
        self._pending_auto_snapshot_scope = None
        if snapshot_task is not None and not snapshot_task.done():
            snapshot_task.cancel()
            await asyncio.gather(snapshot_task, return_exceptions=True)

    async def _supervise(self) -> None:
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("bettermas: 录屏后台巡检异常", exc_info=True)
            await asyncio.sleep(0.3)

    def _set_state(self, state: str, error: str = "") -> None:
        previous = self._state
        self._state = state
        self._error = error
        if state in {"standby", "stopped"} and previous != state:
            self._auto_snapshot_count = 0
            self._last_auto_snapshot_at = 0.0
            self._auto_snapshot_scope = None
        if state == "starting":
            self._message_key = "starting"
            self._message_detail = ""
            self._last_failed = False
        elif state == "running":
            if previous != "running" or self._message_key in {
                "starting",
                "enabledWaiting",
                "runtimeFailed",
                "idle",
                "standby",
                "sessionRecording",
            }:
                self._message_key = "buffering"
                self._message_detail = ""
                self._last_failed = False
        elif state == "standby":
            if previous != "standby":
                self._message_key = "standby"
                self._message_detail = ""
                self._last_failed = False
        elif state == "error":
            self._message_key = "runtimeFailed"
            self._message_detail = error
            self._last_failed = True
        elif state == "stopped":
            self._message_key = "idle"
            self._message_detail = ""
            self._last_failed = False

    async def _tick(self) -> None:
        await self._maybe_cleanup_cache()
        if not self.enabled():
            if self._runtime is not None:
                await self._runtime.stop()
                self._runtime = None
            self._retry_after = 0.0
            self._idle_since = None
            self._remote_active = False
            self._set_state("stopped")
            return
        if not self._owns_replay_service():
            if self._runtime is not None:
                await self._runtime.stop()
                self._runtime = None
            self._retry_after = 0.0
            self._idle_since = None
            self._remote_active = False
            self._set_state("standby")
            self._message_key = self._standby_message_key()
            self._message_detail = ""
            return
        self._sync_auto_snapshot_task_scope()
        try:
            options = self.options()
        except Exception as exc:  # pragma: no cover - 防御非法配置
            detail = str(exc) or type(exc).__name__
            if self._runtime is not None:
                await self._runtime.stop()
                self._runtime = None
            self._set_state("error", detail)
            return
        loop = asyncio.get_running_loop()
        if self._worker:
            triggered, remote, reason = True, False, "worker"
        else:
            triggered, remote, reason = self._trigger_state()
        lock = self._ensure_lock()
        async with lock:
            if not self.enabled():
                return
            if remote:
                # 任务运行在桌面分身/本地多用户等独立会话：由会话内 worker 的录制器捕获，
                # 主进程不启动本地 LightRecorderCli，避免录到主桌面和重复占用资源。
                await self._stop_runtime_locked()
                self._idle_since = None
                self._retry_after = 0.0
                self._remote_active = True
                self._set_state("running")
                if self._message_key != "sessionRecording":
                    self._message_key = "sessionRecording"
                    self._message_detail = reason
                return
            self._remote_active = False
            if not triggered:
                if self._runtime is None:
                    self._idle_since = None
                    self._set_state("standby")
                    if self._message_key in {
                        "officialObsReplay",
                        "legacyRecorder",
                    }:
                        # 官方 OBS 停用后重新拿回回放服务时，清除之前让位提示。
                        self._message_key = "standby"
                        self._message_detail = ""
                    return
                if self._idle_since is None:
                    self._idle_since = loop.time()
                elif loop.time() - self._idle_since >= STANDBY_GRACE_SECONDS:
                    await self._stop_runtime_locked()
                    self._idle_since = None
                    self._retry_after = 0.0
                    self._set_state("standby")
                    return
            else:
                self._idle_since = None
            runtime = self._runtime
            if runtime is not None and runtime.options == options:
                if runtime.running:
                    self._set_state("running")
                    return
                if runtime.is_alive():
                    self._set_state("starting")
                    return
                detail = runtime.consume_error()
                await runtime.stop()
                self._runtime = None
                self._retry_after = loop.time() + 3.0
                self._set_state("error", detail)
                return
            if loop.time() < self._retry_after:
                return
            if runtime is not None:
                await runtime.stop()
                self._runtime = None
            self._set_state("starting")
            self._auto_snapshot_count = 0
            self._last_auto_snapshot_at = 0.0
            self._auto_snapshot_scope = None
            new_runtime = self._create_runtime(options)
            self._runtime = new_runtime
            try:
                await new_runtime.start()
            except asyncio.CancelledError:
                await asyncio.shield(new_runtime.stop())
                if self._runtime is new_runtime:
                    self._runtime = None
                raise
            except Exception as exc:
                detail = str(exc) or type(exc).__name__
                logger.warning("bettermas: 失败录屏启动失败: %s", detail)
                await new_runtime.stop()
                if self._runtime is new_runtime:
                    self._runtime = None
                self._retry_after = loop.time() + 3.0
                self._set_state("error", detail)
                return
            self._retry_after = 0.0
            self._set_state("running")

    async def cleanup_cache(self, protected: tuple[Path, ...] = ()) -> list[Path]:
        """按当前配置清理最老的录像文件；返回本次删除的文件列表。"""
        mode, days, size_gb = self.cleanup_settings()
        if mode == "off":
            return []
        try:
            directory = self.replays_dir()
        except RecorderError:
            return []
        if not directory.is_dir():
            return []
        try:
            return await asyncio.to_thread(
                prune_recordings,
                directory,
                mode=mode,
                retention_days=days if mode == "time" else None,
                max_bytes=int(size_gb * 1024**3) if mode == "size" else None,
                protected=tuple(Path(item) for item in protected),
            )
        except Exception:
            logger.debug("bettermas: 清理视频缓存失败", exc_info=True)
            return []

    async def _maybe_cleanup_cache(self) -> None:
        """后台巡检时定期清理；清理配置变化后立即执行一次。"""
        try:
            signature = self.cleanup_settings()
        except Exception:
            return
        mode = signature[0]
        loop = asyncio.get_running_loop()
        now = loop.time()
        if signature != self._cleanup_signature:
            self._cleanup_signature = signature
            self._next_cleanup_at = 0.0
        if mode == "off" or now < self._next_cleanup_at:
            return
        self._next_cleanup_at = now + 60.0
        await self.cleanup_cache()

    # ── 状态快照 ────────────────────────────────────────────────────────────

    def snapshot(self) -> dict[str, Any]:
        enabled = self.enabled()
        state = self._state if enabled else "stopped"
        if not enabled:
            message_key = "idle"
            message_detail = ""
        else:
            message_key = self._message_key
            message_detail = self._message_detail
        group = self._group()
        save_dir_error = ""
        effective_save_dir = ""
        try:
            effective_save_dir = str(self.replays_dir())
        except RecorderError as exc:
            save_dir_error = str(exc)
        local_ui = not is_worker() and not is_remote_request()
        clean_mode, clean_days, clean_size_gb = self.cleanup_settings()
        return {
            "enabled": enabled,
            "state": state,
            "error": self._error if enabled and state == "error" else "",
            "messageKey": message_key,
            "messageDetail": message_detail,
            "lastFailed": bool(self._last_failed) if enabled else False,
            "lastPath": str(self._last_path) if local_ui and self._last_path else "",
            "lastSnapshotPath": (
                str(self._last_snapshot_path)
                if local_ui and self._last_snapshot_path
                else ""
            ),
            "autoSnapshotOnLogError": self.auto_snapshot_enabled(),
            "testing": self._testing,
            "savingReplay": self._saving_replay,
            "captureMode": normalize_capture_mode(
                getattr(group, "CaptureMode", CAPTURE_MODE_FULLSCREEN)
            ),
            "resolution": str(getattr(group, "Resolution", "original") or "original"),
            "fps": normalize_fps(getattr(group, "Fps", 30)),
            "bufferSeconds": normalize_buffer_seconds(
                getattr(group, "BufferSeconds", 60)
            ),
            "segmentSeconds": int(getattr(group, "SegmentSeconds", 8) or 8),
            "showCursor": bool(getattr(group, "ShowCursor", True)),
            "recordSystemAudio": bool(
                getattr(group, "RecordSystemAudio", False)
            ),
            "hardwareEncoding": bool(getattr(group, "HardwareEncoding", True)),
            "attachToNotification": self.attach_to_notification(),
            "saveDir": self.configured_save_dir(),
            "effectiveSaveDir": effective_save_dir,
            "saveDirError": save_dir_error,
            "autoCleanMode": clean_mode,
            "autoCleanDays": self.configured_clean_days(),
            "autoCleanSizeGB": clean_size_gb,
            "cleanupDays": clean_days,
        }

    # ── 操作 ────────────────────────────────────────────────────────────────

    async def test_recording(self) -> Path:
        if sys.platform != "win32":
            raise RecorderError("内置录屏仅支持 Windows")
        if self._testing:
            raise RecorderError("正在测试录制，请稍候")
        self._testing = True
        try:
            options = self.options()
            output_dir = self.replays_dir()
            output_dir.mkdir(parents=True, exist_ok=True)
            output = output_dir / (
                time.strftime("test_%Y%m%d-%H%M%S")
                + f"-{int(time.time() * 1000) % 1000:03d}.mp4"
            )
            seconds = float(min(3, max(1, options.buffer_seconds)))
            executable = await ensure_executable(self.data_dir)
            await record_once(
                executable,
                output,
                seconds=seconds,
                fps=options.fps,
                resolution=options.resolution,
                capture_mode=options.capture_mode,
                window_processes=options.window_processes,
                show_cursor=options.show_cursor,
                record_system_audio=options.record_system_audio,
                hardware_encoding=options.hardware_encoding,
            )
        except Exception as exc:
            detail = str(exc) or type(exc).__name__
            logger.warning("bettermas: 内置录屏测试录制失败: %s", detail)
            self._last_path = None
            self._last_failed = True
            self._message_key = "testFailed"
            self._message_detail = detail
            raise RecorderError(detail) from exc
        finally:
            self._testing = False
        self._last_path = output
        self._last_failed = False
        self._message_key = "testSaved"
        self._message_detail = str(output)
        await self.cleanup_cache(protected=(output,))
        return output

    # ── 日志报错自动快照 ────────────────────────────────────────────────────

    def on_log_error_line(self, line: str) -> None:
        """脚本日志出现报错行时，安排一次自动快照（去抖 + 冷却 + 每任务上限）。"""
        if sys.platform != "win32":
            return
        try:
            if (
                not self.enabled()
                or not self._owns_replay_service()
                or not self.auto_snapshot_enabled()
            ):
                return
            scope = self._sync_auto_snapshot_task_scope()
            runtime = self._runtime
            if runtime is None or not runtime.running:
                return
            if self._saving_replay or self._testing:
                return
            pending = self._auto_snapshot_task
            if (
                pending is not None
                and not pending.done()
                and self._pending_auto_snapshot_scope == scope
            ):
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            now = loop.time()
            cooldown = max(
                AUTO_SNAPSHOT_COOLDOWN_MIN_SECONDS,
                float(self.options().buffer_seconds)
                + AUTO_SNAPSHOT_COOLDOWN_MARGIN_SECONDS,
            )
            # 0.0 表示“尚无快照记录/冷却已重置”，避免刚启动的机器 monotonic 时间较小被误判为冷却中。
            if (
                self._last_auto_snapshot_at > 0.0
                and now - self._last_auto_snapshot_at < cooldown
            ):
                return
            if self._auto_snapshot_count >= AUTO_SNAPSHOT_MAX_PER_TASK:
                return
            # 触发即占用冷却与次数预算，避免连续报错行在同一批次里刷出多次保存。
            self._last_auto_snapshot_at = now
            self._auto_snapshot_count += 1
            self._pending_auto_snapshot_scope = scope
            self._auto_snapshot_task = loop.create_task(
                self._run_auto_snapshot(AUTO_SNAPSHOT_REASON, scope),
                name="bettermas-auto-snapshot",
            )
        except Exception:
            logger.debug("bettermas: 安排日志报错自动快照失败", exc_info=True)

    async def _run_auto_snapshot(self, reason: str, scope: str | None = None) -> None:
        try:
            if AUTO_SNAPSHOT_DELAY_SECONDS > 0:
                await asyncio.sleep(AUTO_SNAPSHOT_DELAY_SECONDS)
            # 延迟期间可能已关闭自动快照/内置录屏或失去回放服务，保存前再确认一次。
            if (
                not self.enabled()
                or not self._owns_replay_service()
                or not self.auto_snapshot_enabled()
            ):
                return
            # 延迟期间已切换到其他任务（或任务已结束）时放弃本次快照，
            # 避免把新任务的画面误存为上一任务的报错快照。
            if self._auto_snapshot_task_scope() != scope:
                logger.debug("bettermas: 跳过已切换任务范围的延迟自动快照")
                return
            await self.save_snapshot(reason=reason)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("bettermas: 日志报错自动快照失败", exc_info=True)

    async def save_snapshot(self, *, reason: str = "") -> Path | None:
        """把当前缓冲另存为快照：不改写失败回放状态、不归档、不覆盖最近失败回放。"""
        if sys.platform != "win32":
            return None
        if not self.enabled() or not self._owns_replay_service():
            return None
        lock = self._ensure_lock()
        async with lock:
            runtime = self._runtime
            if runtime is not None and runtime.is_alive() and not runtime.running:
                for _ in range(25):
                    if runtime.running or not runtime.is_alive():
                        break
                    await asyncio.sleep(0.2)
            if runtime is None or not runtime.running:
                logger.debug("bettermas: 自动快照跳过：内置录屏尚未就绪")
                return None
            self._saving_replay = True
            try:
                path = await runtime.save_snapshot(self.replays_dir(), reason=reason)
            except Exception as exc:
                logger.warning(
                    "bettermas: 保存录屏快照失败: %s", str(exc) or type(exc).__name__
                )
                return None
            finally:
                self._saving_replay = False
            self._last_snapshot_path = path
            self._last_snapshot_reason = reason
            await self.cleanup_cache(protected=(path,))
            return path

    async def save_replay(self, *, notify: bool = True) -> ReplayResult | None:
        if sys.platform != "win32":
            return None
        if not self.enabled() or not self._owns_replay_service():
            return None
        lock = self._ensure_lock()
        async with lock:
            runtime = self._runtime
            if runtime is not None and runtime.is_alive() and not runtime.running:
                # 桌面分身 worker 刚启动就失败时，给后台录屏进程一点就绪时间
                for _ in range(25):
                    if runtime.running or not runtime.is_alive():
                        break
                    await asyncio.sleep(0.2)
            if runtime is None or not runtime.running:
                detail = (
                    runtime.consume_error()
                    if runtime is not None
                    else "内置录屏尚未就绪"
                )
                logger.warning("bettermas: 失败录屏不可用: %s", detail)
                self._last_failed = True
                self._message_key = "saveFailed"
                self._message_detail = detail
                self._last_path = None
                return None
            self._saving_replay = True
            try:
                path = await runtime.save_replay(self.replays_dir())
            except Exception as exc:
                detail = str(exc) or type(exc).__name__
                logger.warning("bettermas: 保存失败录屏失败: %s", detail)
                self._last_failed = True
                self._message_key = "saveFailed"
                self._message_detail = detail
                self._last_path = None
                return None
            finally:
                self._saving_replay = False
            self._last_failed = False
            self._message_key = "failureSaved"
            self._message_detail = str(path)
            self._last_path = path
            await self.cleanup_cache(protected=(path,))
            if notify:
                self._schedule_replay_notification(path)
            return ReplayResult(path=path, archive_mode="move")

    def _replay_notification_detail(self, path: Path) -> str:
        try:
            size_bytes = int(path.stat().st_size)
        except OSError:
            size_bytes = 0
        size_text = f"{size_bytes / (1024 * 1024):.1f} MB" if size_bytes else ""
        return f"{path.name}（{size_text}）" if size_text else path.name

    def _schedule_replay_notification(self, path: Path) -> None:
        """异步发送附送通知，不阻塞 save_replay 返回与宿主归档。"""
        if not self.attach_to_notification():
            return
        detail = self._replay_notification_detail(path)
        try:
            task = asyncio.create_task(
                self._notify_replay_saved(path, detail=detail),
                name="bettermas-replay-notify",
            )
        except RuntimeError:
            return
        self._notify_tasks.add(task)
        task.add_done_callback(self._notify_tasks.discard)

    async def _drain_notifications(self, timeout: float | None = None) -> None:
        tasks = tuple(self._notify_tasks)
        if not tasks:
            return
        gather = asyncio.gather(*tasks, return_exceptions=True)
        if timeout is None:
            await gather
            return
        try:
            await asyncio.wait_for(gather, timeout=timeout)
        except TimeoutError:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _notify_replay_saved(self, path: Path, *, detail: str = "") -> None:
        """随通知附送：把失败回放文件信息发送到 AUTO-MAS 全局通知渠道。"""
        if not self.attach_to_notification():
            return
        try:
            from auto_mas_core.notify import Notify, NotifyPayload
        except Exception as exc:  # pragma: no cover - 宿主外独立运行
            logger.debug("bettermas: 随通知附送不可用: %s", exc)
            return
        detail = detail or self._replay_notification_detail(path)
        # 宿主归档时会以 archive_mode="move" 将原文件移入历史附件目录，
        # 因此通知不再引用临时保存位置，只提示可在失败历史记录中查看。
        text = f"已保存失败回放：{detail}\n可在 AUTO-MAS 失败历史记录中查看"
        try:
            dispatch = await Notify.send_global(
                NotifyPayload(title="失败回放已保存 · BetterMas", text=text),
                include_system=False,
                empty_policy="skip",
                attempts=1,
                retry_delay=0,
            )
            logger.info(
                "bettermas: 随通知附送失败回放信息 %s/%s",
                len(dispatch.succeeded),
                int(dispatch.attempted),
            )
        except Exception:
            logger.warning("bettermas: 随通知附送失败回放信息失败", exc_info=True)

    async def _open_save_directory(self) -> None:
        try:
            directory = self.replays_dir()
            directory.mkdir(parents=True, exist_ok=True)
        except RecorderError:
            raise
        except OSError as exc:
            raise RecorderError("无法创建录屏保存目录") from exc
        try:
            await _open_folder(directory)
        except Exception as exc:
            raise RecorderError("无法打开文件位置") from exc

    async def open_location(self) -> None:
        path = self._last_path
        if path is None:
            await self._open_save_directory()
            return
        stale = False
        resolved: Path | None = None
        try:
            resolved = path.resolve(strict=True)
        except OSError:
            stale = True
        if stale or resolved is None or (
            not resolved.is_file()
            or resolved.suffix.lower() not in {".mp4", ".mkv", ".mov", ".ts"}
            or resolved != path.resolve()
        ):
            # 最近录制文件已被移动/删除：清理失效路径并直接打开保存目录，
            # 避免首次点击报错、第二次点击才打开目录的割裂体验。
            self._last_path = None
            if self._message_key == "moved":
                self._message_key = "idle"
                self._message_detail = ""
            await self._open_save_directory()
            return
        try:
            await _reveal(resolved)
        except Exception as exc:
            raise RecorderError("无法打开文件位置") from exc