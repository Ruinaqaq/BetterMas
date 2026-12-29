"""任务运行期护航：启动参数固定分辨率 + 输入法任务期锁定 / 归还 + 异常恢复。

宿主没有官方的「插件任务生命周期 hook」，本模块在插件启用时对宿主的
**可逆的、进程内** 任务执行入口 ``TaskBase.run`` 做一次性包装（不写宿主文件、
不改宿主配置）。该入口覆盖全部任务层级，因此同时接管：

  ``ScriptExpander``            → 任务级：进入时把输入法固定为英语（美国）并启动守护纠正，
                                   任务结束（含被取消 / 异常）时还原任务开始前的输入法；
  ``AutoProxyTask`` / ``UserExpander`` → 账号级：按「脚本 → 它控制的游戏进程」匹配分辨率规则。
                                   旧专项经 ``_LegacyExecution`` 执行桥执行，会解包到其 owner；
                                   游戏由宿主启动（``Game.Type == "Client"``）时，在
                                   ``await game_manager.open_process(...)`` 上追加
                                   ``-screen-width/-screen-height/-screen-fullscreen`` 启动参数；
                                   游戏由脚本自己拉起或宿主跳过启动时，按进程名找到游戏主窗口，
                                   把客户区校正到规则尺寸（不碰脚本自己的窗口）。两种路径都会在
                                   需要时快照 Unity 注册表分辨率，任务结束后还原。

状态与恢复记录：
- ``<data>/bettermas/runtime_journal.json``：未完成的分辨率快照与输入法原状态。任务中宿主
  崩溃 / 被强杀时，下次插件启用会按它恢复（未退出的游戏则等进程退出后还原）；
- 事件时间线（最近 40 条）与最近任务摘要通过 :meth:`RuntimeController.snapshot` 提供给面板。
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import logging
import os
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import resolution as res_mod

try:  # pragma: no cover - 非 Windows 宿主
    from . import winapi
except Exception:  # pragma: no cover
    winapi = None  # type: ignore[assignment]

logger = logging.getLogger("bettermas")


@dataclass(frozen=True)
class RuntimeSettings:
    """任务期护航读取的纯数据设置，避免运行期依赖宿主配置对象。"""

    fixed_resolution_enabled: bool = False
    game_resolutions: str = ""
    restore_resolution_after_task: bool = True
    ime_enabled: bool = True
    ime_lock_english: bool = False
    ime_restore_after_task: bool = True
    log_summary_enabled: bool = False
    log_summary_auto_after_task: bool = True
    log_summary_days: int = 7
    log_summary_attach_notification: bool = False
    activity_enabled: bool = False
    activity_auto_sync: bool = True
    activity_attach_notification: bool = False
    activity_games: str = ""

JOURNAL_SCHEMA = 1
EVENT_LIMIT = 40
PUBLIC_EVENT_LIMIT = 14
PUBLIC_ACCOUNT_LIMIT = 8

# 游戏窗口校正：轮询间隔 / 最长等待 / 同一会话最多校正次数（游戏重开窗口时再改）
WINDOW_FIT_INTERVAL = 0.8
WINDOW_FIT_TIMEOUT = 900.0
WINDOW_FIT_MAX_ATTEMPTS = 3
# 启动闪屏/加载窗期间窗口往往不允许调整：窗口稳定存在一小段时间后才开始计数；
# 连续失败阈值放宽并指数退避，总耗时仍远小于 WINDOW_FIT_TIMEOUT。
WINDOW_FIT_STABLE_SECONDS = 3.0
WINDOW_FIT_MAX_FAILURES = 8
WINDOW_FIT_FAILURE_BACKOFF_MAX = 20.0

# 绝不作为分辨率目标的宿主进程（防止规则写错把 AUTO-MAS 自己改掉）
HOST_EXE_NAMES = {"auto-mas.exe", "auto-mas updater.exe"}

# (模块路径, 类名, 方法名, 包装类型)
# TaskBase.run 是所有 L2/L3/L4 执行器以及旧专项 _LegacyExecution 执行桥的共同入口，
# 包装一次即可覆盖预置脚本和各插件适配器的 AutoProxyTask / UserExpander；
# 同时挂接直接入口作为兜底与明确覆盖（重复进入由引用计数对称配对，不会双还原）。
_HOOK_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("app.task.lifecycle", "TaskBase", "run", "task_run"),
    ("app.task.script_expander", "ScriptExpander", "_run_task", "task"),
    ("app.task.general.AutoProxy", "AutoProxyTask", "main_task", "account"),
    ("app.task.user_expander", "UserExpander", "main_task", "account"),
    # 任务完成后脚本可能调用 Power.set_signal 设置自动关机 / 重启等；
    # 在设置信号前等待签到收尾，避免倒计时（甚至 0 秒）抢在补签之前执行。
    ("app.core.power", "_PowerManager", "set_signal", "power"),
)


def _now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone().isoformat(
        timespec="seconds"
    )


def _hkl_text(value: int) -> str:
    return f"0x{int(value) & 0xFFFFFFFF:08X}"


def _control_is_client(control: Any) -> bool:
    """判断控制器是否为本地客户端控制器（避免把模拟器控制器的同名属性当游戏路径）。"""

    if control is None:
        return False
    try:
        from app.plugin.base.client import ClientControl

        return isinstance(control, ClientControl)
    except Exception:
        return type(control).__name__.endswith("ClientControl") or type(
            control
        ).__module__.endswith(".base.client")


def _host_client_executable_path(owner: Any) -> str:
    """借宿主客户端控制器提前解析本地游戏 exe 路径。

    宿主 v5.10 中插件 ``ScriptEntry`` 与旧版 ``GeneralConfig`` 都继承
    ``GameBindingOwner``，但旧配置的 ``game.game_id`` 默认为 ``"-"``、没有
    具体游戏绑定。只有插件脚本或带真实 ``game_id`` 的绑定才传给宿主
    ``client_executable_path(owner: GameBindingOwner)``；其它旧配置显式从
    当前已选定的 ``ClientControl`` 读取，失败时由调用方回退 ``Game.Path``。
    """

    if owner is None:
        return ""
    binding = getattr(owner, "game", None)
    game_uid = getattr(binding, "game_id", None)
    try:
        from app.models.config.plugin_script import ScriptEntry

        is_plugin_script = isinstance(owner, ScriptEntry)
    except Exception:
        is_plugin_script = False
    try:
        from app.models.config.game_binding import GameBindingOwner

        is_binding_owner = isinstance(owner, GameBindingOwner)
    except Exception:
        is_binding_owner = hasattr(binding, "game_id")
    if is_binding_owner and (is_plugin_script or game_uid not in (None, "", "-")):
        try:
            from app.task.client import client_executable_path

            path = client_executable_path(owner)
            return str(path).strip() if path else ""
        except Exception:
            logger.debug("bettermas runtime: 宿主 client_executable_path 解析失败", exc_info=True)
            return ""
    # 旧配置没有具体游戏绑定：不把默认 game_id="-" 的对象交给宿主入口。
    try:
        from app.task.game import selected_game_session

        session = selected_game_session()
        control = getattr(session, "control", None) if session is not None else None
        if _control_is_client(control):
            exe = getattr(control, "executable_path", None)
            return str(exe).strip() if exe else ""
    except Exception:
        logger.debug("bettermas runtime: 从当前游戏会话读取客户端路径失败", exc_info=True)
    return ""


def _control_emulator_hints(control: Any, device_id: Any) -> list[str]:
    """收集模拟器控制器可公开获取的厂商/实例/管理器线索。"""

    if control is None:
        return []
    hints: list[str] = [type(control).__name__, type(control).__module__]
    kind = getattr(control, "kind", None)
    if kind:
        hints.append(str(kind))
    if device_id not in (None, "", "-"):
        resolver = getattr(control, "resolve_device", None)
        if callable(resolver):
            try:
                ref = resolver(device_id)
            except Exception:
                ref = None
            if ref is not None:
                for attr in ("emulator_type", "manager_path"):
                    value = getattr(ref, attr, None)
                    if value:
                        hints.append(str(value))
    return [item for item in hints if item]


def _host_emulator_hints(script_config: Any, task: Any = None) -> list[str]:
    """经插件脚本的游戏绑定读取模拟器配置名称/管理器路径/控制器类型。"""

    hints: list[str] = []
    binding = getattr(script_config, "game", None)
    game_id = getattr(binding, "game_id", None)
    device_id = getattr(binding, "device_id", None)
    if game_id not in (None, "", "-"):
        try:
            from app.core import Config

            entry = Config.GameConfig.get(game_id)
        except Exception:
            entry = None
            logger.debug("bettermas runtime: 读取模拟器绑定配置失败", exc_info=True)
        if entry is not None:
            info = getattr(entry, "info", None) or getattr(entry, "Info", None)
            entry_type = str(
                getattr(info, "type", "") or getattr(info, "Type", "") or ""
            ).strip().lower()
            if not entry_type or entry_type == "emulator":
                if info is not None:
                    for attr in ("name", "Name", "path", "Path"):
                        value = getattr(info, attr, None)
                        if value:
                            hints.append(str(value))
                control = getattr(entry, "_game_control", None)
                if control is None:
                    try:
                        control = getattr(entry, "_control", None)
                    except Exception:
                        control = None
                hints.extend(_control_emulator_hints(control, device_id))
    game_session = getattr(task, "game_session", None)
    if game_session is not None:
        if device_id in (None, "", "-"):
            device_id = getattr(game_session, "device_uid", device_id)
        control = getattr(game_session, "control", None)
        if control is not None:
            hints.extend(_control_emulator_hints(control, device_id))
    return [item for item in dict.fromkeys(hints) if item]


def _pick_emulator_process(candidates: list[str]) -> str:
    """有多个模拟器进程候选时，优先当前就在运行的那个。"""

    if not candidates:
        return ""
    if winapi is not None:
        for name in candidates:
            try:
                if winapi.is_process_running(name):
                    return name
            except Exception:
                continue
    return candidates[0]


def _execution_session_kind(source: Any) -> str:
    """判断任务当前所使用的执行会话（main / child_session / local_user）。"""

    def _kind_of(obj: Any) -> str:
        try:
            info = getattr(obj, "info", None)
            spec = getattr(info, "execution_session", None) if info is not None else None
            if spec is None:
                spec = getattr(obj, "execution_session", None)
            kind = getattr(spec, "kind", None) if spec is not None else None
            if kind:
                return str(kind)
        except Exception:
            pass
        return ""

    if source is None:
        return "main"
    direct = _kind_of(source)
    if direct:
        return direct
    task_info = getattr(source, "task_info", None)
    if task_info is None:
        return "main"
    try:
        current = getattr(task_info, "current", None)
        index = getattr(current, "index", None) if current is not None else None
        scripts = getattr(task_info, "script_list", None)
        if scripts is None:
            collection = getattr(task_info, "scripts", None)
            scripts = (
                list(collection.values())
                if collection is not None and hasattr(collection, "values")
                else collection
            )
        ordered = list(scripts or ())
        if index is not None:
            for item in ordered:
                if str(getattr(item, "uid", "")) == str(index):
                    kind = _kind_of(item)
                    if kind:
                        return kind
        for item in ordered:
            kind = _kind_of(item)
            if kind:
                return kind
    except Exception:
        pass
    return "main"


# ── 持久化 journal ──────────────────────────────────────────────────────────


class _Journal:
    """runtime_journal.json 的读写（RMW 加锁 + 原子替换）。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def _normalize(self, data: Any) -> dict[str, Any]:
        out = data if isinstance(data, dict) else {}
        if not isinstance(out.get("pendingResolution"), dict):
            out["pendingResolution"] = {}
        if not isinstance(out.get("pendingInput"), dict):
            out["pendingInput"] = None
        out["schema"] = JOURNAL_SCHEMA
        return out

    def read(self) -> dict[str, Any]:
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            return self._normalize(data)

    def update(self, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._lock:
            data = self.read()
            try:
                mutator(data)
            except Exception:
                logger.exception("bettermas runtime: 修改 journal 失败")
            self._write(data)
            return data

    def _write(self, data: dict[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except OSError:
            logger.exception("bettermas runtime: 写入 journal 失败 %s", self.path)


# ── 启动参数代理 ────────────────────────────────────────────────────────────


class _GameLaunchProxy:
    """包住 ``task.game_manager``，只拦截 ``open_process`` 追加分辨率启动参数。

    - ``__class__`` 返回被代理对象的真实类型，保证宿主里的
      ``isinstance(self.game_manager, ProcessManager)`` 判定不变；
    - 其余属性 / 方法（kill、open_protocol、is_running…）原样转发。
    """

    def __init__(self, controller: "RuntimeController", session: dict[str, Any]) -> None:
        object.__setattr__(self, "_controller", controller)
        object.__setattr__(self, "_session", session)

    @property
    def __class__(self) -> type:  # type: ignore[override]
        return type(self._session["origManager"])

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session["origManager"], name)

    async def open_process(self, program: Any, *args: Any, **kwargs: Any) -> Any:
        return await self._controller._launch_game(self._session, program, args, kwargs)


# ── 运行期控制器 ────────────────────────────────────────────────────────────


class RuntimeController:
    """一个插件实例对应一个控制器；负责挂接 / 卸载宿主入口、任务期接管与恢复。"""

    def __init__(
        self,
        settings_provider: Callable[[], RuntimeSettings],
        data_dir: str | os.PathLike[str],
        *,
        task_started_callback: Callable[[], None] | None = None,
        task_ended_callback: Callable[[], None] | None = None,
        before_power_callback: Callable[[], Any] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._task_started_callback = task_started_callback
        self._task_ended_callback = task_ended_callback
        self._before_power_callback = before_power_callback
        self.data_dir = Path(data_dir)
        self.journal = _Journal(self.data_dir / "runtime_journal.json")
        self._lock = threading.RLock()
        self._events: deque[dict[str, Any]] = deque(maxlen=EVENT_LIMIT)
        self._account_history: deque[dict[str, Any]] = deque(maxlen=PUBLIC_ACCOUNT_LIMIT)
        self._attached: list[str] = []
        self._attach_errors: list[str] = []
        self._attach_conflict = False
        self._active = False
        self._stop = threading.Event()
        self._task_session: dict[str, Any] | None = None
        self._task_depth = 0
        self._task_session_seq = 0
        self._account_sessions: dict[int, dict[str, Any]] = {}
        self._last_input: dict[str, Any] | None = None
        self._main_loop: asyncio.AbstractEventLoop | None = None

    # ── 生命周期 ─────────────────────────────────────────────────────────

    def attach(self) -> bool:
        """挂接宿主入口；返回是否至少挂接了一个入口。"""

        try:
            self._main_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._main_loop = None
        with self._lock:
            self._active = True
            self._stop.clear()
            self._attached = []
            self._attach_errors = []
            self._attach_conflict = False
            self._install_hooks()
            self._attach_conflict = not self._attached and bool(self._attach_errors)
            return bool(self._attached)

    def is_attached(self) -> bool:
        with self._lock:
            return bool(self._attached)

    def has_attach_conflict(self) -> bool:
        """入口是否被其它插件占用导致完全未挂接（例如与前置环境层互斥）。"""

        with self._lock:
            return bool(self._attach_conflict)

    def detach(self) -> None:
        """卸载钩子；若任务期输入法仍在锁定中，立即还原。"""

        session = None
        with self._lock:
            self._active = False
            self._stop.set()
            self._uninstall_hooks()
            if self._task_session is not None and self._task_depth > 0:
                session = self._task_session
                self._task_session = None
                self._task_depth = 0
        if session is not None and session.get("ime"):
            try:
                self._teardown_input_lock(session["ime"])
            except Exception:
                logger.exception("bettermas runtime: 插件停用时还原输入法失败")
            self._last_input = self._public_ime(session["ime"])

    def _find_foreign_owner(self) -> str | None:
        """检查宿主核心入口是否已被其它插件（如前置环境层）接管。"""

        candidates: list[tuple[str, Any]] = []
        try:
            from app.task.lifecycle import TaskBase

            candidates.append(("TaskBase.run", getattr(TaskBase, "run", None)))
        except Exception:
            pass
        for module in list(sys.modules.values()):
            name = getattr(module, "__name__", "")
            if not name.startswith("app.task"):
                continue
            for cls_name in ("ScriptExpander", "AutoProxyTask", "UserExpander"):
                cls = getattr(module, cls_name, None)
                if cls is None:
                    continue
                for method_name in ("main_task", "_run_task"):
                    method = getattr(cls, method_name, None)
                    if callable(method):
                        candidates.append((f"{cls_name}.{method_name}", method))
        for label, method in candidates:
            if getattr(method, "__preflight_owner__", None) is not None:
                return label
        return None

    def _install_hooks(self) -> None:
        controller = self
        foreign = self._find_foreign_owner()
        if foreign is not None:
            message = "任务入口已被其他插件接管，请只启用一个任务期护航插件"
            self._attach_errors.append(f"{foreign}：{message}")
            logger.warning("bettermas runtime: 挂接 %s 失败：%s", foreign, message)
            return

        for module_name, class_name, method_name, kind in _HOOK_SPECS:
            try:
                module = importlib.import_module(module_name)
                cls = getattr(module, class_name)
                current = getattr(cls, method_name)
                # 别的插件（例如“前置环境层”）已经接管同一入口时不再套一层：
                # 双层包装会重复锁输入法、重复追加启动参数，还原顺序也会互相覆盖。
                if getattr(current, "__preflight_owner__", None) is not None:
                    raise RuntimeError("任务入口已被其他插件接管，请只启用一个任务期护航插件")
                original = getattr(current, "__bettermas_original__", current)
                if kind == "task":
                    wrapper = controller._make_run_task_wrapper(original)
                elif kind == "account":
                    wrapper = controller._make_main_task_wrapper(original)
                elif kind == "power":
                    wrapper = controller._make_power_signal_wrapper(original)
                else:
                    wrapper = controller._make_task_run_wrapper(original)
                wrapper.__bettermas_original__ = original  # type: ignore[attr-defined]
                wrapper.__bettermas_owner__ = id(controller)  # type: ignore[attr-defined]
                setattr(cls, method_name, wrapper)
                self._attached.append(f"{class_name}.{method_name}")
                logger.info("bettermas runtime: 已挂接 %s.%s", class_name, method_name)
            except Exception as exc:
                self._attach_errors.append(f"{class_name}.{method_name}：{exc}")
                logger.warning(
                    "bettermas runtime: 挂接 %s.%s 失败：%s",
                    class_name,
                    method_name,
                    exc,
                )

    def _uninstall_hooks(self) -> None:
        for module_name, class_name, method_name, _kind in _HOOK_SPECS:
            try:
                module = importlib.import_module(module_name)
                cls = getattr(module, class_name)
                current = getattr(cls, method_name, None)
                if getattr(current, "__bettermas_owner__", None) == id(self) and hasattr(
                    current, "__bettermas_original__"
                ):
                    setattr(cls, method_name, current.__bettermas_original__)
            except Exception:
                logger.debug(
                    "bettermas runtime: 卸载 %s.%s 失败", class_name, method_name, exc_info=True
                )
        self._attached = []

    # ── 宿主入口包装 ─────────────────────────────────────────────────────

    @staticmethod
    def _classify_task_run(task_obj: Any) -> tuple[str | None, Any]:
        """判断一次 TaskBase.run 属于任务级还是账号级；覆盖旧专项执行桥。"""

        cls = type(task_obj)
        if cls.__name__ == "ScriptExpander" or cls.__module__ == "app.task.script_expander":
            return "task", task_obj
        if cls.__name__ == "_LegacyExecution":
            owner = getattr(task_obj, "owner", None)
            if owner is None:
                return None, None
            owner_cls = type(owner)
            if owner_cls.__name__.endswith("AutoProxyTask") or owner_cls.__module__.endswith(
                ".AutoProxy"
            ):
                return "account", owner
            return None, None
        if cls.__name__.endswith("AutoProxyTask") or cls.__module__.endswith(".AutoProxy"):
            return "account", task_obj
        if any(base.__name__ == "UserExpander" for base in cls.__mro__):
            return "account", task_obj
        return None, None

    def _make_run_task_wrapper(self, original: Callable[..., Any]) -> Callable[..., Any]:
        controller = self

        async def _bettermas_run_task(expander_self: Any, *args: Any, **kwargs: Any) -> Any:
            session = controller._begin_task_session(expander_self)
            try:
                return await original(expander_self, *args, **kwargs)
            finally:
                controller._end_task_session(session)

        return _bettermas_run_task

    def _make_main_task_wrapper(self, original: Callable[..., Any]) -> Callable[..., Any]:
        controller = self

        async def _bettermas_main_task(task_self: Any, *args: Any, **kwargs: Any) -> Any:
            session = controller._begin_account_session(task_self)
            try:
                return await original(task_self, *args, **kwargs)
            finally:
                controller._end_account_session(session)

        return _bettermas_main_task

    def _make_task_run_wrapper(self, original: Callable[..., Any]) -> Callable[..., Any]:
        controller = self

        async def _bettermas_task_run(task_obj: Any, *args: Any, **kwargs: Any) -> Any:
            role, target = controller._classify_task_run(task_obj)
            if role == "task":
                session = controller._begin_task_session(target)
                try:
                    return await original(task_obj, *args, **kwargs)
                finally:
                    controller._end_task_session(session)
            if role == "account":
                session = controller._begin_account_session(target)
                try:
                    return await original(task_obj, *args, **kwargs)
                finally:
                    controller._end_account_session(session)
            return await original(task_obj, *args, **kwargs)

        return _bettermas_task_run

    def _make_power_signal_wrapper(self, original: Callable[..., Any]) -> Callable[..., Any]:
        controller = self

        async def _bettermas_power_set_signal(
            power_self: Any, *args: Any, **kwargs: Any
        ) -> Any:
            await controller._wait_before_power_action()
            return await original(power_self, *args, **kwargs)

        return _bettermas_power_set_signal

    async def _wait_before_power_action(self) -> None:
        """任务完成后的电源操作前等待插件收尾（失败不阻塞宿主电源动作）。"""

        if not self._active:
            return
        callback = self._before_power_callback
        if not callable(callback):
            return
        try:
            result = callback()
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("bettermas runtime: 电源操作前收尾等待失败")

    # ── 任务级：输入法锁定 / 归还 ────────────────────────────────────────

    def active_task_info(self) -> dict[str, Any]:
        """供失败录屏判断：当前是否有 BetterMas 任务在跑，以及任务所在执行会话/任务标识。"""
        with self._lock:
            active = self._task_depth > 0 and self._task_session is not None
            session = self._task_session if active else None
            source = session.get("executionSource") if session is not None else None
            task_id = str(session.get("taskId") or "") if session is not None else ""
            started_at = (
                str(session.get("startedAt") or "") if session is not None else ""
            )
            session_seq = (
                str(session.get("sessionSeq") or "") if session is not None else ""
            )
        if not active:
            return {"active": False, "executionSession": "main"}
        return {
            "active": True,
            "executionSession": _execution_session_kind(source),
            "taskId": task_id,
            "startedAt": started_at,
            "taskSessionSeq": session_seq,
        }

    def _begin_task_session(self, expander: Any = None) -> dict[str, Any] | None:
        with self._lock:
            self._task_depth += 1
            existing = self._task_session
            if existing is not None:
                # 嵌套 / 并发任务共用最外层会话；每个 begin 都返回有效 session，
                # 对应的 end 才能对称递减引用计数。
                return existing
            settings = self._safe_settings()
            self._task_session_seq += 1
            session: dict[str, Any] = {
                "startedAt": _now_iso(),
                "sessionSeq": self._task_session_seq,
                "taskId": str(
                    getattr(getattr(expander, "task_info", None), "task_id", "") or ""
                ),
                "executionSource": expander,
                "ime": None,
                "imeLockEnabled": bool(settings.ime_enabled and settings.ime_lock_english),
                "imeRestoreEnabled": bool(settings.ime_restore_after_task),
            }
            self._task_session = session
        if session["imeLockEnabled"]:
            try:
                self._start_input_lock(session)
            except Exception as exc:
                logger.exception("bettermas runtime: 任务期输入法锁定失败")
                self._add_event("ime", f"任务期输入法锁定失败：{exc}", "warn")
        if callable(self._task_started_callback):
            try:
                self._task_started_callback()
            except Exception:
                logger.exception("bettermas runtime: 任务开始回调执行失败")
        return session

    def _start_input_lock(self, session: dict[str, Any]) -> None:
        if winapi is None:
            self._add_event("ime", "非 Windows 平台，跳过任务期输入法锁定", "warn")
            return
        hkl_en = winapi.english_keyboard_layout()
        if not hkl_en:
            self._add_event("ime", "系统未安装英语（美国）键盘布局，无法锁定英文输入法", "warn")
            return
        fg = winapi.foreground_layout()
        if not fg or not fg.get("hklRaw"):
            self._add_event("ime", "当前没有前台窗口，无法记录原输入法，跳过任务期输入法锁定", "warn")
            return
        orig_hkl = int(fg["hklRaw"])
        layout = fg.get("layout") or {}
        language = str(layout.get("language") or _hkl_text(orig_hkl))
        state: dict[str, Any] = {
            "originalHkl": _hkl_text(orig_hkl),
            "originalLanguage": language,
            "targetHkl": _hkl_text(hkl_en),
            "alreadyEnglish": bool(winapi.is_english_hkl(orig_hkl)),
            "switched": False,
            "corrections": 0,
            "startedAt": _now_iso(),
            "restoredAt": None,
            "restored": None,
            "restoreEnabled": bool(session.get("imeRestoreEnabled")),
        }
        session["ime"] = state
        # 先落盘原输入法，再切英文：宿主被强杀时下次启用可按 journal 还原
        self.journal.update(
            lambda data: data.__setitem__(
                "pendingInput",
                {
                    "originalHkl": state["originalHkl"],
                    "language": language,
                    "targetHkl": state["targetHkl"],
                    "startedAt": state["startedAt"],
                },
            )
        )
        if not winapi.broadcast_input_language(hkl_en):
            state["restored"] = False
            self.journal.update(lambda data: data.__setitem__("pendingInput", None))
            self._add_event("ime", "向系统广播切换英文输入法失败", "warn")
            return
        state["switched"] = True
        stop_event = threading.Event()
        watcher = threading.Thread(
            target=self._ime_watch_loop,
            args=(stop_event, int(hkl_en), state),
            name="bettermas-ime-watch",
            daemon=True,
        )
        watcher.start()
        state["_stop"] = stop_event
        state["_thread"] = watcher
        if state["alreadyEnglish"]:
            self._add_event("ime", "任务开始：输入法已固定为英语（美国）键盘")
        else:
            self._add_event(
                "ime",
                f"任务开始：输入法已切到英语（美国）键盘（原输入法：{language} {state['originalHkl']}）",
            )

    def _ime_watch_loop(
        self, stop_event: threading.Event, hkl_en: int, state: dict[str, Any]
    ) -> None:
        """任务期间发现前台窗口输入法偏离英文就重新投递切换请求。"""

        while not stop_event.wait(0.3):
            if self._stop.is_set():
                return
            try:
                fg = winapi.foreground_layout() if winapi is not None else None
                if not fg:
                    continue
                hkl = int(fg.get("hklRaw") or 0)
                if not hkl or winapi.is_english_hkl(hkl):
                    continue
                hwnd = int(fg.get("hwnd") or 0)
                if hwnd and winapi.post_input_language(hwnd, hkl_en):
                    state["corrections"] = int(state.get("corrections") or 0) + 1
                    if state["corrections"] <= 5:
                        title = fg.get("title") or "前台窗口"
                        self._add_event("ime", f"「{title}」输入法偏离英文，已重新固定为英语（美国）")
            except Exception:
                continue

    def _teardown_input_lock(self, ime: dict[str, Any]) -> None:
        stop_event = ime.pop("_stop", None)
        watcher = ime.pop("_thread", None)
        if stop_event is not None:
            stop_event.set()
        if watcher is not None:
            try:
                watcher.join(timeout=1.5)
            except Exception:
                pass
        restore = bool(ime.get("restoreEnabled"))
        if not ime.get("switched"):
            self.journal.update(lambda data: data.__setitem__("pendingInput", None))
            return
        if not restore:
            self.journal.update(lambda data: data.__setitem__("pendingInput", None))
            ime["restored"] = None
            self._add_event("ime", "任务结束：未开启「结束后还原输入法」，保持英语（美国）键盘")
            return
        ok = False
        try:
            if winapi is not None:
                ok = winapi.broadcast_input_language(int(str(ime.get("originalHkl") or "0"), 16))
        except Exception:
            ok = False
        ime["restoredAt"] = _now_iso()
        ime["restored"] = bool(ok)
        if ok:
            # 只有确认恢复成功才清掉 journal 记录；失败时保留给下次启用 recover() 重试。
            self.journal.update(lambda data: data.__setitem__("pendingInput", None))
            self._add_event(
                "ime",
                f"任务结束：输入法已还原为「{ime.get('originalLanguage')}」（{ime.get('originalHkl')}）",
            )
        else:
            self._add_event(
                "ime",
                f"任务结束：还原原输入法失败（{ime.get('originalLanguage')} {ime.get('originalHkl')}），"
                "已保留恢复记录，下次启用插件时重试",
                "warn",
            )

    def _end_task_session(self, session: dict[str, Any] | None) -> None:
        if session is None:
            return
        with self._lock:
            if self._task_depth <= 0:
                return
            self._task_depth -= 1
            if self._task_depth > 0:
                return
            current = self._task_session
            self._task_session = None
        if current is not session and current is not None:
            session = current
        ime = session.get("ime")
        if ime:
            try:
                self._teardown_input_lock(ime)
            except Exception:
                logger.exception("bettermas runtime: 任务结束还原输入法失败")
            self._last_input = self._public_ime(ime)
        # 收尾汇总：任务结束后按配置读取各软件日志并累计材料（后台线程，不阻塞任务收尾）
        self._schedule_log_summary_scan()
        # 随通知附送：任务结束后按配置附带未来 7 天活动提醒（总开关与随通知附送都开启时）
        self._schedule_activity_notification()
        if callable(self._task_ended_callback):
            try:
                self._task_ended_callback()
            except Exception:
                logger.exception("bettermas runtime: 任务结束回调执行失败")

    def _schedule_log_summary_scan(self) -> None:
        """任务结束后自动读取一次各软件日志并汇总材料。"""
        try:
            settings = self._safe_settings()
            if not (
                bool(getattr(settings, "log_summary_enabled", False))
                and bool(getattr(settings, "log_summary_auto_after_task", True))
            ):
                return
            days = int(getattr(settings, "log_summary_days", 7) or 7)
            attach_notification = bool(
                getattr(settings, "log_summary_attach_notification", False)
            )
        except Exception:
            logger.debug("bettermas runtime: 读取日志汇总设置失败", exc_info=True)
            return

        def _run() -> None:
            try:
                from . import log_summary

                log_summary.scan_logs(self.data_dir, days=days)
                if not attach_notification:
                    self._add_event("log", "任务结束：已自动读取各软件日志并汇总材料")
                    return
                try:
                    from . import log_summary_image

                    result = self._run_summary_notifications(days)
                    sent = int(result.get("sent") or 0)
                    if sent:
                        self._add_event(
                            "log",
                            f"任务结束：已自动读取各软件日志，并随通知附送 {sent} 张汇总图",
                        )
                    elif result.get("empty"):
                        self._add_event(
                            "log",
                            "任务结束：已自动读取各软件日志并汇总材料（暂无可发送的材料）",
                        )
                    else:
                        self._add_event(
                            "log",
                            "任务结束：已自动读取各软件日志并汇总材料，但汇总图未能发送（未配置通知渠道或发送失败）",
                            "warn",
                        )
                except Exception as exc:
                    logger.exception("bettermas runtime: 发送日志汇总图失败")
                    self._add_event(
                        "log",
                        f"任务结束：已自动读取日志，但发送汇总图失败：{exc}",
                        "warn",
                    )
            except Exception:
                logger.exception("bettermas runtime: 任务结束后自动汇总日志失败")

        try:
            threading.Thread(
                target=_run, name="bettermas-log-summary", daemon=True
            ).start()
        except Exception:
            logger.exception("bettermas runtime: 启动日志汇总线程失败")

    def _run_summary_notifications(self, days: int) -> dict[str, Any]:
        """把汇总图发送调度回宿主主事件循环（通知渠道的 WebSocket 等绑定在主循环上）。"""
        from . import log_summary_image

        coro = log_summary_image.send_summary_notifications(
            self.data_dir, days=days, attempts=2, retry_delay=2.0
        )
        loop = self._main_loop
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            return future.result(timeout=150)
        return asyncio.run(coro)

    def _schedule_activity_notification(self) -> None:
        """任务结束后把未来 7 天活动提醒随通知附送（后台线程，不阻塞任务收尾）。"""
        try:
            settings = self._safe_settings()
            if not bool(getattr(settings, "activity_enabled", False)):
                return
            if not bool(getattr(settings, "activity_attach_notification", False)):
                return
            from . import activity_calendar

            games = activity_calendar.parse_games(getattr(settings, "activity_games", ""))
            if not games:
                return
            auto_sync = bool(getattr(settings, "activity_auto_sync", True))
        except Exception:
            logger.debug("bettermas runtime: 读取活动日历通知设置失败", exc_info=True)
            return

        def _run() -> None:
            try:
                from . import activity_calendar

                store = activity_calendar.load_store(self.data_dir)
                view = activity_calendar.build_view(
                    store,
                    enabled=True,
                    auto_sync=auto_sync,
                    attach_to_notification=True,
                    games=games,
                    now=datetime.now(activity_calendar.UTC8),
                )
                result = self._run_activity_notification(view)
                if result.get("ok"):
                    self._add_event(
                        "activity",
                        f"任务结束：已随通知附送活动提醒（未来 7 天共 {int(result.get('total') or 0)} 项）",
                    )
                elif result.get("skipped"):
                    self._add_event(
                        "activity",
                        f"任务结束：未发送活动通知（{result.get('message') or '暂无可提醒的活动'}）",
                    )
                else:
                    self._add_event(
                        "activity",
                        f"任务结束：活动通知未能发送（{result.get('message') or '未配置通知渠道或发送失败'}）",
                        "warn",
                    )
            except Exception:
                logger.exception("bettermas runtime: 随通知发送活动提醒失败")
                self._add_event(
                    "activity", "任务结束：随通知发送活动提醒失败", "warn"
                )

        try:
            threading.Thread(
                target=_run, name="bettermas-activity-notify", daemon=True
            ).start()
        except Exception:
            logger.exception("bettermas runtime: 启动活动通知线程失败")

    def _run_activity_notification(self, view: dict[str, Any]) -> dict[str, Any]:
        """把活动提醒发送调度回宿主主事件循环（通知渠道绑定在主循环上）。"""
        from . import activity_calendar

        coro = activity_calendar.send_activity_notification(
            view,
            cover_dir=activity_calendar.cover_cache_dir(self.data_dir),
            attempts=2,
            retry_delay=1.5,
        )
        loop = self._main_loop
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            return future.result(timeout=90)
        return asyncio.run(coro)

    # ── 账号级：启动参数固定分辨率 + 运行前分辨率快照 / 还原 ─────────────

    def _begin_account_session(self, task: Any) -> dict[str, Any] | None:
        task_key = id(task)
        with self._lock:
            existing = self._account_sessions.get(task_key)
            if existing is not None:
                # TaskBase.run 与具体 main_task 可能同时挂接（或异常嵌套）；
                # 复用同一会话并计数，等所有进入点退出后再统一还原。
                existing["_refs"] = int(existing.get("_refs") or 1) + 1
                return existing
        settings = self._safe_settings()
        if not bool(getattr(settings, "fixed_resolution_enabled", True)):
            return None
        emulator_processes: list[str] = []
        try:
            script_config = getattr(task, "script_config", None)
            if script_config is None:
                return None
            game = getattr(script_config, "Game", None) or getattr(
                script_config, "game", None
            )
            script = getattr(script_config, "Script", None) or getattr(
                script_config, "script", None
            )
            info = getattr(script_config, "Info", None) or getattr(
                script_config, "info", None
            )
            script_name = str(
                getattr(info, "Name", "") or getattr(info, "name", "") or ""
            ).strip()
            if not script_name:
                sinfo = getattr(getattr(task, "script_info", None), "info", None)
                script_name = str(getattr(sinfo, "name", "") or "").strip()
            game_type = str(
                getattr(game, "Type", "") or getattr(game, "type", "") or ""
            ).strip()
            # AutoProxyTask.game_path 要到 prepare() 才赋值：先在包装器入口从
            # 配置 / 宿主客户端控制器提前解析，保证启动参数路径能命中。
            game_path = str(getattr(task, "game_path", None) or "").strip()
            if not game_path:
                # 与宿主启动逻辑一致：优先取当前选中的客户端控制器路径，
                # 兼容新插件 ScriptEntry / GeneralConfig；测试或未接入时回退 Game.Path。
                game_path = _host_client_executable_path(script_config)
            if not game_path:
                game_session = getattr(task, "game_session", None)
                control = getattr(game_session, "control", None)
                if _control_is_client(control):
                    exe = getattr(control, "executable_path", None)
                    if exe:
                        game_path = str(exe).strip()
            if not game_path:
                conf_path = getattr(game, "Path", None) or getattr(game, "path", None)
                if conf_path:
                    game_path = str(conf_path).strip()
            game_manager = getattr(task, "game_manager", None)
            game_process = str(
                getattr(game, "ProcessName", "")
                or getattr(game, "process_name", "")
                or ""
            ).strip()
            if not game_process and game_type.lower() != "client":
                # 插件托管的模拟器适配器（如 MAA/M9A/MSS → MuMu/雷电）没有
                # Game.ProcessName，只能从绑定游戏配置 / 控制器推断窗口进程候选。
                emulator_processes = res_mod.emulator_process_candidates(
                    *_host_emulator_hints(script_config, task)
                )
                if emulator_processes:
                    game_process = _pick_emulator_process(emulator_processes)
            if not game_process and game_path:
                game_process = Path(game_path).name
            if not game_type and game_path:
                game_type = "Client"
            if not game_type:
                game_session = getattr(task, "game_session", None)
                control = getattr(game_session, "control", None)
                if _control_is_client(control):
                    game_type = "Client"
            script_exe = str(
                getattr(script, "ScriptPath", "")
                or getattr(script, "script_path", "")
                or ""
            ).strip()
            game_key = game_process or game_path
        except Exception:
            logger.debug("bettermas runtime: 读取任务信息失败", exc_info=True)
            return None
        rules, _errors = res_mod.parse_resolution_rules(
            getattr(settings, "game_resolutions", "") or ""
        )
        rule = res_mod.match_script_rule(
            rules,
            script_name=script_name,
            script_exe=script_exe,
            game_process=game_key,
            game_processes=emulator_processes,
        )
        if rule is None:
            # 脚本专属规则写了游戏进程、但托管是插件模拟器且拿不到进程信息时，
            # 不要静默失败：把原因写进事件时间线，设置页能看到。
            if script_name:
                script_variants = res_mod._key_variants(script_name) | res_mod._key_variants(
                    script_exe
                )
                unmatched = next(
                    (
                        item
                        for item in rules
                        if item.key != "*"
                        and item.process_key
                        and (res_mod._key_variants(item.key) & script_variants)
                    ),
                    None,
                )
                if unmatched is not None:
                    if emulator_processes:
                        actual = "、".join(emulator_processes[:4])
                    elif game_key:
                        actual = game_key
                    else:
                        actual = "未能从托管/模拟器配置获取"
                    self._add_event(
                        "resolution",
                        f"{script_name}：规则要求游戏进程 {unmatched.process_key}，"
                        f"但当前识别的进程为「{actual}」，规则未生效"
                        "（请在规则里选择实际进程，或检查托管绑定的模拟器）",
                        "warn",
                    )
            return None
        target = res_mod.rule_target_process(
            rule, game_process=game_process, game_path=str(game_path or "")
        )
        if not target:
            self._add_event(
                "resolution",
                f"{script_name or '任务'}：分辨率规则没写明游戏进程，已跳过"
                "（写成「脚本 -> 游戏进程 = 宽x高」，或给托管配置游戏进程）",
                "warn",
            )
            return None
        target_name = Path(target).name
        targets = [target_name]
        if emulator_processes:
            # 规则里的进程名可能只是模拟器候选别名之一（例如规则写
            # MuMuPlayer.exe，实际运行窗口是 MuMuPlayer-12.0.exe）；把当前
            # 检出的进程与同家族候选并入窗口搜索目标，避免搜错进程而静默跳过。
            ordered_candidates: list[str] = []
            if game_process:
                ordered_candidates.append(game_process)
            ordered_candidates.extend(emulator_processes)
            for candidate in ordered_candidates:
                candidate_name = Path(candidate).name
                if candidate_name and all(
                    candidate_name.casefold() != existing.casefold()
                    for existing in targets
                ):
                    targets.append(candidate_name)
        if target_name.lower() in HOST_EXE_NAMES:
            self._add_event(
                "resolution",
                f"{script_name or '任务'}：规则目标是宿主进程 {target_name}，已跳过（只改游戏进程）",
                "warn",
            )
            return None
        # 安全线：规则指向脚本自身时绝不动它（只改脚本控制的游戏进程）
        if script_exe and target_name.lower() == Path(script_exe).name.lower():
            self._add_event(
                "resolution",
                f"{script_name or '任务'}：规则目标 {target_name} 是脚本自身，已跳过（只改游戏进程窗口）",
                "warn",
            )
            return None

        session: dict[str, Any] = {
            "task": task,
            "origManager": game_manager,
            "rule": rule,
            "target": target_name,
            "targets": targets,
            "matchedTarget": target_name,
            "gameExe": str(game_path or ""),
            "scriptName": script_name or target_name,
            "restoreEnabled": bool(getattr(settings, "restore_resolution_after_task", True)),
            "startedAt": _now_iso(),
            "path": "window",
            "applied": False,
            "launchStarted": False,
            "launchSkipped": False,
            "launchedArgs": None,
            "window": None,
            "snapshot": None,
            "snapshotId": None,
        }
        # 首选：游戏由 AUTO-MAS 启动 → 直接用启动参数把它拉成目标分辨率
        if (
            game_manager is not None
            and game_path
            and game_type.lower() == "client"
            and Path(str(game_path)).name.lower() == target_name.lower()
        ):
            try:
                task.game_manager = _GameLaunchProxy(self, session)
                session["path"] = "launch"
                # 宿主检测到游戏已在运行时不会调用 open_process；监听该情况并
                # 回退为运行期窗口校正，避免选了启动路径后什么都不做。
                if winapi is not None:
                    self._start_launch_fallback(session)
            except Exception:
                logger.warning(
                    "preflight runtime: 包装 game_manager 失败，改用游戏窗口校正", exc_info=True
                )
                session["path"] = "window"
        # 兜底：游戏由脚本自己拉起 → 任务开始后校正该游戏进程的窗口
        if session["path"] == "window":
            if winapi is None:
                return None
            self._start_window_fit(session)
        with self._lock:
            session["_refs"] = 1
            self._account_sessions[task_key] = session
        return session

    # ── 游戏窗口校正（脚本自己拉起游戏时） ────────────────────────────────

    def _start_launch_fallback(self, session: dict[str, Any]) -> None:
        """启动参数路径的兜底监听：宿主跳过启动时转成窗口校正。"""

        stop = threading.Event()
        thread = threading.Thread(
            target=self._launch_fallback_loop,
            args=(session, stop),
            name="bettermas-launch-fallback",
            daemon=True,
        )
        session["_fitStop"] = stop
        session["_fitThread"] = thread
        thread.start()

    def _launch_fallback_loop(self, session: dict[str, Any], stop: threading.Event) -> None:
        target = session["target"]
        deadline = time.time() + WINDOW_FIT_TIMEOUT
        while not stop.wait(0.5) and time.time() < deadline:
            if self._stop.is_set():
                return
            if session.get("launchStarted") or session.get("applied"):
                return
            try:
                windows = winapi.find_process_windows(target)
            except Exception:
                windows = []
            if not windows:
                continue
            if session.get("launchStarted") or session.get("applied"):
                return
            # 宿主只在检测到进程窗口已存在时跳过 open_process；此时切回窗口校正，
            # 任务结束时按 _finalize_window 还原任务前的窗口尺寸。
            session["path"] = "window"
            session["launchSkipped"] = True
            self._add_event(
                "resolution",
                f"{session['scriptName']}：宿主未启动游戏进程 {target}"
                "（游戏可能已在运行），改用运行期窗口校正",
            )
            self._window_fit_loop(session, stop)
            return

    def _start_window_fit(self, session: dict[str, Any]) -> None:
        stop = threading.Event()
        thread = threading.Thread(
            target=self._window_fit_loop,
            args=(session, stop),
            name="bettermas-window-fit",
            daemon=True,
        )
        session["_fitStop"] = stop
        session["_fitThread"] = thread
        thread.start()

    def _window_fit_loop(self, session: dict[str, Any], stop: threading.Event) -> None:
        """等脚本把游戏拉起来，再把游戏窗口客户区校正到规则尺寸。"""

        rule: res_mod.ResolutionRule = session["rule"]
        targets = [
            str(item).strip()
            for item in (session.get("targets") or [])
            if str(item).strip()
        ] or [session["target"]]
        deadline = time.time() + WINDOW_FIT_TIMEOUT
        attempts = 0
        failures = 0
        warned = False
        stable_since = 0.0
        while not stop.wait(WINDOW_FIT_INTERVAL) and time.time() < deadline:
            if self._stop.is_set():
                return
            windows = []
            matched_target = targets[0]
            for candidate in targets:
                try:
                    found = winapi.find_process_windows(candidate)
                except Exception:
                    found = []
                if found:
                    windows = found
                    matched_target = candidate
                    break
            if not windows:
                # 窗口完整消失（例如闪屏关闭、主窗口尚未出现）才重新等待稳定期
                # 并重新开始连续失败计数；同一进程顶层窗口句柄轮换时不重置。
                stable_since = 0.0
                failures = 0
                warned = False
                continue
            win = windows[0]
            hwnd = int(win.get("hwnd") or 0)
            if not hwnd:
                continue
            now = time.time()
            if stable_since <= 0.0:
                stable_since = now
            # 启动闪屏 / 加载阶段的窗口常常不允许调整：等目标进程窗口稳定存在
            # 一小段时间后再开始尝试和累计失败。按「进程窗口是否持续存在」计时，
            # 同一进程多个顶层窗口句柄轮换时不重置，避免整个任务周期零尝试。
            if now - stable_since < WINDOW_FIT_STABLE_SECONDS:
                continue
            session["matchedTarget"] = matched_target
            current = session.get("window") or {}
            if current.get("hwnd") == hwnd and current.get("applied"):
                expected = current.get("client") or [rule.width, rule.height]
                real = winapi.client_size(hwnd) or (0, 0)
                if abs(real[0] - int(expected[0])) <= 8 and abs(real[1] - int(expected[1])) <= 8:
                    continue  # 尺寸还在，不用重复改
                if attempts >= WINDOW_FIT_MAX_ATTEMPTS:
                    continue
            state = winapi.apply_window_resolution(hwnd, rule.width, rule.height, rule.mode)
            if state.get("ok"):
                failures = 0
                attempts += 1
                previous = session.get("window")
                if previous:
                    # 保留第一次捕获的窗口状态用于还原（游戏自行改回尺寸后再校正时，
                    # 不能把「游戏改回后的尺寸」当成任务前尺寸）
                    state["rect"] = previous.get("rect")
                    state["style"] = previous.get("style")
                session["window"] = state
                session["applied"] = True
                client = state.get("client") or [rule.width, rule.height]
                self._add_event(
                    "resolution",
                    f"{session['scriptName']}：已把游戏进程 {matched_target} 的窗口校正为 "
                    f"{client[0]}×{client[1]}（{rule.mode_label}）",
                )
                self._capture_snapshot_for_pid(session, int(win.get("pid") or 0))
                if attempts >= WINDOW_FIT_MAX_ATTEMPTS:
                    return
            else:
                failures += 1
                if not warned:
                    warned = True
                    self._add_event(
                        "resolution",
                        f"{session['scriptName']}：游戏窗口校正未生效（{state.get('message')}）",
                        "warn",
                    )
                if failures >= WINDOW_FIT_MAX_FAILURES:
                    self._add_event(
                        "resolution",
                        f"{session['scriptName']}：游戏窗口校正连续 {failures} 次未生效，"
                        f"停止重试（{state.get('message')}）",
                        "warn",
                    )
                    return
                # 指数退避（封顶），避免失败时高频刷 API / 日志，同时给游戏
                # 启动后自行切分辨率留出足够时间。
                delay = WINDOW_FIT_INTERVAL * (2 ** min(failures, 5))
                delay = min(delay, WINDOW_FIT_FAILURE_BACKOFF_MAX)
                if stop.wait(delay):
                    return

    def _capture_snapshot_for_pid(self, session: dict[str, Any], pid: int) -> None:
        """窗口路径下也能按游戏 exe 快照 Unity 运行前保存的分辨率。"""

        if not session.get("restoreEnabled") or session.get("snapshot") is not None:
            return
        try:
            exe = winapi.process_exe_path(pid) if winapi is not None else None
        except Exception:
            exe = None
        if not exe:
            return
        try:
            snap = res_mod.capture_unity_snapshot(exe)
        except Exception:
            snap = None
        if snap is None:
            return
        snap_id = res_mod.journal_key(exe)
        session["snapshot"] = snap
        session["snapshotId"] = snap_id
        session["gameExe"] = exe
        self.journal.update(lambda data: data["pendingResolution"].__setitem__(snap_id, snap))

    async def _launch_game(
        self,
        session: dict[str, Any],
        program: Any,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        session["launchStarted"] = True
        rule: res_mod.ResolutionRule = session["rule"]
        orig = session["origManager"]
        exe = session["gameExe"]
        original_args = [str(item) for item in args if str(item).strip() != ""]
        try:
            new_args = res_mod.unity_launch_args(rule, args)
        except Exception:
            logger.exception("bettermas runtime: 合并分辨率启动参数失败，按原参数启动")
            new_args = original_args
        if session["restoreEnabled"] and session.get("snapshot") is None:
            try:
                snap = await asyncio.to_thread(res_mod.capture_unity_snapshot, exe)
            except Exception:
                snap = None
                logger.exception("bettermas runtime: 快照运行前分辨率失败")
            if snap is not None:
                snap_id = res_mod.journal_key(exe)
                session["snapshot"] = snap
                session["snapshotId"] = snap_id
                self.journal.update(
                    lambda data: data["pendingResolution"].__setitem__(snap_id, snap)
                )
        try:
            result = await orig.open_process(program, *new_args, **kwargs)
        except Exception as exc:
            self._add_event(
                "resolution", f"{session['scriptName']}：启动游戏失败（已附加分辨率参数）：{exc}", "error"
            )
            raise
        session["applied"] = True
        session["launchedArgs"] = list(new_args)
        self._add_event(
            "resolution",
            f"{session['scriptName']}：以 {rule.label()} 启动游戏进程 {session['target']}，"
            f"启动参数：{' '.join(new_args)}",
        )
        return result

    def _end_account_session(self, session: dict[str, Any] | None) -> None:
        if session is None:
            return
        task = session.get("task")
        task_key = id(task) if task is not None else None
        with self._lock:
            if session.get("_finalized"):
                return
            refs = int(session.get("_refs") or 1) - 1
            session["_refs"] = max(0, refs)
            if refs > 0:
                return
            session["_finalized"] = True
            if task_key is not None and self._account_sessions.get(task_key) is session:
                self._account_sessions.pop(task_key, None)
        try:
            if task is not None and isinstance(getattr(task, "game_manager", None), _GameLaunchProxy):
                task.game_manager = session["origManager"]
        except Exception:
            logger.debug("bettermas runtime: 还原 game_manager 失败", exc_info=True)
        stop = session.pop("_fitStop", None)
        if stop is not None:
            stop.set()
        thread = session.pop("_fitThread", None)
        if thread is not None:
            try:
                thread.join(timeout=2.0)
            except Exception:
                pass
        rule: res_mod.ResolutionRule = session["rule"]
        path = "launch" if session.get("path") == "launch" else "window"
        record: dict[str, Any] = {
            "script": session["scriptName"],
            "target": session.get("matchedTarget") or session.get("target") or "",
            "path": path,
            "pathLabel": "启动参数" if path == "launch" else "运行期窗口校正",
            "exe": session.get("gameExe") or "",
            "rule": rule.label(),
            "applied": bool(session.get("applied")),
            "args": session.get("launchedArgs"),
            "restoreEnabled": bool(session["restoreEnabled"]),
            "restore": "",
            "startedAt": session.get("startedAt"),
            "finishedAt": _now_iso(),
        }
        try:
            if path == "window":
                self._finalize_window(session, record)
            elif not session.get("applied") and not session.get("launchStarted"):
                message = (
                    f"{session['scriptName']}：宿主未调用启动流程"
                    f"（游戏可能已在运行），且任务期间未捕获到 {session['target']} 窗口，"
                    "未应用分辨率"
                )
                record["restore"] = "宿主跳过启动且未捕获到游戏窗口，未应用分辨率"
                self._add_event("resolution", message, "warn")
            elif not session.get("applied"):
                record["restore"] = record.get("restore") or "启动游戏流程未完成，未应用分辨率"
            self._finalize_registry(session, record)
        except Exception:
            logger.exception("bettermas runtime: 任务结束处理分辨率恢复失败")
            record["restore"] = record.get("restore") or "处理恢复时异常，已写入 journal 等待下次恢复"
        with self._lock:
            self._account_history.appendleft(record)

    def _finalize_window(self, session: dict[str, Any], record: dict[str, Any]) -> None:
        """窗口路径：任务结束把游戏窗口还原成任务前的尺寸。"""

        state = session.get("window")
        if not session.get("applied") or not state:
            record["restore"] = "任务期间没捕获到游戏窗口，未做窗口校正"
            return
        if not session.get("restoreEnabled"):
            record["restore"] = "未开启「结束后恢复运行前分辨率」，保持任务期间的游戏窗口尺寸"
            self._add_event("resolution", f"{session['scriptName']}：{record['restore']}")
            return
        res = winapi.restore_window_state(state) if winapi is not None else None
        res = res or {"ok": False, "message": "无法还原游戏窗口"}
        record["restore"] = str(res.get("message") or "")
        self._add_event(
            "resolution",
            f"{session['scriptName']}：{record['restore']}",
            "info" if res.get("ok") else "warn",
        )

    def _finalize_registry(self, session: dict[str, Any], record: dict[str, Any]) -> None:
        """Unity 注册表：把游戏退出时会写回的运行前分辨率还原回去。"""

        snap = session.get("snapshot")
        snap_id = session.get("snapshotId")
        if not session["restoreEnabled"]:
            if snap_id:
                self.journal.update(
                    lambda data: data["pendingResolution"].pop(snap_id, None)
                )
            return
        if snap is None or not snap_id:
            return
        running = self._is_game_running(session.get("gameExe") or "")
        if running:
            record["restore"] = (
                (record.get("restore") + "；" if record.get("restore") else "")
                + "游戏进程仍在运行：退出后自动还原运行前保存的分辨率"
            )
            self.journal.update(
                lambda data: data["pendingResolution"][snap_id].__setitem__("deferred", True)
                if snap_id in data["pendingResolution"]
                else None
            )
            self._start_deferred_restore(snap_id, snap)
            self._add_event(
                "resolution",
                f"{session['scriptName']}：{record['restore']}（运行前 {res_mod.describe_snapshot(snap)}）",
            )
            return
        res = res_mod.restore_unity_snapshot(snap)
        if res.get("ok"):
            self.journal.update(lambda data: data["pendingResolution"].pop(snap_id, None))
            record["restore"] = (
                (record.get("restore") + "；" if record.get("restore") else "")
                + str(res.get("message") or "已还原运行前保存的分辨率")
            )
            self._add_event("resolution", f"{session['scriptName']}：{res.get('message')}")
        else:
            record["restore"] = (
                (record.get("restore") + "；" if record.get("restore") else "")
                + f"注册表还原失败：{res.get('message')}"
            )
            self._add_event("resolution", f"{session['scriptName']}：{record['restore']}", "warn")

    @staticmethod
    def _is_game_running(exe_path: str) -> bool:
        if winapi is None:
            return False
        try:
            name = Path(str(exe_path)).name
            return bool(name) and bool(winapi.is_process_running(name))
        except Exception:
            return False

    def _start_deferred_restore(self, snap_id: str, snap: dict[str, Any]) -> None:
        exe_name = Path(str(snap.get("exe") or "")).name
        if not exe_name:
            return

        def worker() -> None:
            deadline = time.time() + 6 * 3600
            while not self._stop.wait(2.0):
                try:
                    if not self._is_game_running(str(snap.get("exe") or "")):
                        res = res_mod.restore_unity_snapshot(snap)
                        if res.get("ok"):
                            self.journal.update(
                                lambda data: data["pendingResolution"].pop(snap_id, None)
                            )
                            self._add_event("resolution", f"游戏进程已退出：{res.get('message')}")
                        else:
                            self._add_event(
                                "resolution",
                                f"游戏进程已退出，但恢复运行前分辨率失败：{res.get('message')}",
                                "warn",
                            )
                        return
                except Exception:
                    pass
                if time.time() > deadline:
                    self._add_event(
                        "resolution",
                        "等待游戏退出超时，已停止延迟恢复；下次启用插件时会再尝试",
                        "warn",
                    )
                    return

        threading.Thread(target=worker, name="bettermas-res-restore", daemon=True).start()

    # ── 崩溃 / 异常中断恢复 ──────────────────────────────────────────────

    def recover(self, *, include_input: bool = True) -> None:
        """按 journal 恢复上一次异常中断留下的输入法 / 分辨率改动。

        ``include_input=False`` 用于任务入口已被其它插件接管（完全未挂接）时：
        仍恢复分辨率记录，但保留 ``pendingInput``，避免把接管者正锁定的英文切走。
        """

        data = self.journal.read()
        pending_res = data.get("pendingResolution") or {}
        for snap_id, snap in list(pending_res.items()):
            try:
                if not isinstance(snap, dict):
                    self.journal.update(
                        lambda d, _id=snap_id: d["pendingResolution"].pop(_id, None)
                    )
                    continue
                if self._is_game_running(str(snap.get("exe") or "")):
                    self.journal.update(
                        lambda d, _id=snap_id: d["pendingResolution"][_id].__setitem__(
                            "deferred", True
                        )
                        if _id in d["pendingResolution"]
                        else None
                    )
                    self._start_deferred_restore(snap_id, snap)
                    self._add_event(
                        "recover",
                        f"发现未完成的分辨率恢复（运行前 {res_mod.describe_snapshot(snap)}），"
                        "游戏进程仍在运行，退出后自动还原",
                    )
                    continue
                res = res_mod.restore_unity_snapshot(snap)
                if res.get("ok"):
                    self.journal.update(
                        lambda d, _id=snap_id: d["pendingResolution"].pop(_id, None)
                    )
                    self._add_event("recover", f"上次任务异常中断：{res.get('message')}")
                else:
                    self._add_event(
                        "recover",
                        f"清理上次未完成的分辨率恢复失败：{res.get('message')}",
                        "warn",
                    )
            except Exception:
                logger.exception("bettermas runtime: 恢复分辨率记录失败 %s", snap_id)
        pending_input = data.get("pendingInput")
        if isinstance(pending_input, dict) and pending_input.get("originalHkl"):
            if not include_input:
                self._add_event(
                    "recover",
                    "任务入口已被其他插件接管，已跳过输入法恢复并保留恢复记录，避免干扰接管插件",
                    "warn",
                )
                return
            try:
                ok = False
                if winapi is not None:
                    ok = winapi.broadcast_input_language(int(str(pending_input["originalHkl"]), 16))
                if ok:
                    self.journal.update(lambda d: d.__setitem__("pendingInput", None))
                    self._add_event(
                        "recover",
                        f"上次任务异常中断：已还原输入法为「{pending_input.get('language') or pending_input['originalHkl']}」",
                    )
                else:
                    self._add_event(
                        "recover",
                        "清理上次未完成的输入法还原失败：无法广播原输入法，已保留记录",
                        "warn",
                    )
            except Exception:
                logger.exception("bettermas runtime: 恢复输入法记录失败")

    # ── 状态暴露 ─────────────────────────────────────────────────────────

    def snapshot(self) -> dict[str, Any]:
        """给面板 / 接口的运行期状态快照。"""

        settings = self._safe_settings()
        rules, errors = res_mod.parse_resolution_rules(
            getattr(settings, "game_resolutions", "") or ""
        )
        with self._lock:
            session = self._task_session
            active_task = None
            if session is not None:
                ime = session.get("ime")
                active_task = {
                    "taskId": session.get("taskId") or "",
                    "startedAt": session.get("startedAt"),
                    "input": self._public_ime(ime) if ime else None,
                }
            events = list(self._events)[:PUBLIC_EVENT_LIMIT]
            attached = list(self._attached)
            attach_errors = list(self._attach_errors)
            last_input = dict(self._last_input) if self._last_input else None
            accounts = list(self._account_history)
        journal = self.journal.read()
        pending_resolution = []
        for item in (journal.get("pendingResolution") or {}).values():
            if isinstance(item, dict):
                pending_resolution.append(
                    {
                        "exe": item.get("exe"),
                        "resolution": item.get("resolution"),
                        "capturedAt": item.get("capturedAt"),
                        "deferred": bool(item.get("deferred")),
                    }
                )
        pending_input = journal.get("pendingInput") if isinstance(journal.get("pendingInput"), dict) else None
        return {
            "active": session is not None,
            "activeTask": active_task,
            "lastInput": last_input,
            "accounts": accounts,
            "pending": {
                "resolution": pending_resolution,
                "input": pending_input,
            },
            "events": events,
            "hooks": {"attached": attached, "errors": attach_errors},
            "config": {
                "fixedResolution": bool(getattr(settings, "fixed_resolution_enabled", True)),
                "rules": [rule.to_dict() for rule in rules],
                "ruleErrors": errors,
                "restoreResolutionAfterTask": bool(
                    getattr(settings, "restore_resolution_after_task", True)
                ),
                "imeEnabled": bool(getattr(settings, "ime_enabled", True)),
                "imeLockEnglish": bool(
                    getattr(settings, "ime_enabled", True)
                    and getattr(settings, "ime_lock_english", True)
                ),
                "imeRestoreAfterTask": bool(getattr(settings, "ime_restore_after_task", True)),
                "logSummaryEnabled": bool(getattr(settings, "log_summary_enabled", False)),
                "logSummaryAutoAfterTask": bool(
                    getattr(settings, "log_summary_auto_after_task", True)
                ),
                "logSummaryDays": int(getattr(settings, "log_summary_days", 7) or 7),
                "logSummaryAttachNotification": bool(
                    getattr(settings, "log_summary_attach_notification", False)
                ),
                "activityEnabled": bool(getattr(settings, "activity_enabled", False)),
                "activityAutoSync": bool(
                    getattr(settings, "activity_auto_sync", True)
                ),
                "activityAttachNotification": bool(
                    getattr(settings, "activity_attach_notification", False)
                ),
            },
            "journalPath": str(self.journal.path),
        }

    # ── 小工具 ───────────────────────────────────────────────────────────

    def _safe_settings(self) -> RuntimeSettings:
        try:
            return self._settings_provider()
        except Exception:
            logger.debug("bettermas runtime: 读取设置失败，使用默认值", exc_info=True)
            return RuntimeSettings()

    def _add_event(self, kind: str, message: str, level: str = "info") -> None:
        event = {
            "time": _now_iso(),
            "ts": time.time(),
            "kind": kind,
            "level": level,
            "message": message,
        }
        with self._lock:
            self._events.appendleft(event)
        log = logger.warning if level in ("warn", "error") else logger.info
        log("bettermas runtime: %s", message)

    @staticmethod
    def _public_ime(ime: dict[str, Any] | None) -> dict[str, Any] | None:
        if not ime:
            return None
        out = {
            key: ime.get(key)
            for key in (
                "originalHkl",
                "originalLanguage",
                "targetHkl",
                "alreadyEnglish",
                "switched",
                "corrections",
                "startedAt",
                "restoredAt",
                "restored",
                "restoreEnabled",
            )
        }
        out["active"] = bool(ime.get("switched")) and ime.get("restoredAt") is None
        return out


__all__ = ["RuntimeController"]