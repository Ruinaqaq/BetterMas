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
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import resolution as res_mod

try:  # pragma: no cover
    from . import winapi
except Exception:  # pragma: no cover
    winapi = None  # type: ignore[assignment]

logger = logging.getLogger("bettermas")

@dataclass(frozen=True)
class RuntimeSettings:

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

WINDOW_FIT_INTERVAL = 0.8
WINDOW_FIT_TIMEOUT = 900.0
WINDOW_FIT_MAX_ATTEMPTS = 3
WINDOW_FIT_STABLE_SECONDS = 3.0
WINDOW_FIT_MAX_FAILURES = 8
WINDOW_FIT_FAILURE_BACKOFF_MAX = 20.0

HOST_EXE_NAMES = {"auto-mas.exe", "auto-mas updater.exe"}

_HOOK_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("app.task.lifecycle", "TaskBase", "run", "task_run"),
    ("app.task.script_expander", "ScriptExpander", "_run_task", "task"),
    ("app.task.general.AutoProxy", "AutoProxyTask", "main_task", "account"),
    ("app.task.user_expander", "UserExpander", "main_task", "account"),
    ("app.core.power", "_PowerManager", "set_signal", "power"),
)

def _now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone().isoformat(
        timespec="seconds"
    )

def _hkl_text(value: int) -> str:
    return f"0x{int(value) & 0xFFFFFFFF:08X}"

from .host_env import (
    control_is_client as _control_is_client,
    host_client_executable_path as _host_client_executable_path,
    host_emulator_hints as _host_emulator_hints,
    pick_emulator_process as _pick_emulator_process,
)

def _execution_session_kind(source: Any) -> str:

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

class _Journal:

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

    def read_checked(self) -> dict[str, Any] | None:
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                data = {}
            except (OSError, ValueError):
                return None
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

class _GameLaunchProxy:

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

class RuntimeController:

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
        self._account_session_seq = 0
        self._instance_token = uuid.uuid4().hex
        self._account_sessions: dict[int, dict[str, Any]] = {}
        self._last_input: dict[str, Any] | None = None
        self._main_loop: asyncio.AbstractEventLoop | None = None

    def attach(self) -> bool:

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

        with self._lock:
            return bool(self._attach_conflict)

    def detach(self) -> None:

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

    @staticmethod
    def _classify_task_run(task_obj: Any) -> tuple[str | None, Any]:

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
                await controller._end_task_session_async(session)

        return _bettermas_run_task

    def _make_main_task_wrapper(self, original: Callable[..., Any]) -> Callable[..., Any]:
        controller = self

        async def _bettermas_main_task(task_self: Any, *args: Any, **kwargs: Any) -> Any:
            session = controller._begin_account_session(task_self)
            try:
                return await original(task_self, *args, **kwargs)
            finally:
                await controller._end_account_session_async(session)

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
                    await controller._end_task_session_async(session)
            if role == "account":
                session = controller._begin_account_session(target)
                try:
                    return await original(task_obj, *args, **kwargs)
                finally:
                    await controller._end_account_session_async(session)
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

    def active_task_info(self) -> dict[str, Any]:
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

    def _claim_task_session_end(
        self, session: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if session is None:
            return None
        with self._lock:
            if self._task_depth <= 0:
                return None
            self._task_depth -= 1
            if self._task_depth > 0:
                return None
            current = self._task_session
            self._task_session = None
        if current is not session and current is not None:
            return current
        return session

    def _end_task_session(self, session: dict[str, Any] | None) -> None:
        current = self._claim_task_session_end(session)
        if current is None:
            return
        ime = current.get("ime")
        if ime:
            try:
                self._teardown_input_lock(ime)
            except Exception:
                logger.exception("bettermas runtime: 任务结束还原输入法失败")
        self._complete_task_session(ime)

    async def _end_task_session_async(self, session: dict[str, Any] | None) -> None:
        current = self._claim_task_session_end(session)
        if current is None:
            return
        ime = current.get("ime")
        finished = False

        def complete_once() -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            self._complete_task_session(ime)

        pending_cancel: asyncio.CancelledError | None = None
        if ime:
            teardown = asyncio.ensure_future(
                asyncio.to_thread(self._teardown_input_lock, ime)
            )
            fallback_registered = False
            while True:
                try:
                    await asyncio.shield(teardown)
                    break
                except asyncio.CancelledError as exc:
                    pending_cancel = exc
                    if not fallback_registered:
                        fallback_registered = True
                        teardown.add_done_callback(
                            lambda done, _complete=complete_once: self._finish_cancelled_task_session(
                                done, _complete
                            )
                        )
                    if teardown.done():
                        try:
                            teardown.result()
                        except asyncio.CancelledError:
                            pass
                        except Exception:
                            logger.exception("bettermas runtime: 任务结束还原输入法失败")
                        break
                    continue
                except Exception:
                    logger.exception("bettermas runtime: 任务结束还原输入法失败")
                    break
        try:
            complete_once()
        finally:
            if pending_cancel is not None:
                raise pending_cancel

    def _finish_cancelled_task_session(
        self, teardown: asyncio.Future[Any], complete: Callable[[], None]
    ) -> None:
        try:
            teardown.result()
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("bettermas runtime: 任务结束还原输入法失败")
        try:
            complete()
        except Exception:
            logger.exception("bettermas runtime: 任务取消后任务结束收尾失败")

    def _complete_task_session(self, ime: dict[str, Any] | None) -> None:
        if ime:
            self._last_input = self._public_ime(ime)
        self._schedule_log_summary_scan()
        self._schedule_activity_notification()
        if callable(self._task_ended_callback):
            try:
                self._task_ended_callback()
            except Exception:
                logger.exception("bettermas runtime: 任务结束回调执行失败")

    def _schedule_log_summary_scan(self) -> None:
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

    def _begin_account_session(self, task: Any) -> dict[str, Any] | None:
        task_key = id(task)
        with self._lock:
            existing = self._account_sessions.get(task_key)
            if existing is not None:
                existing["_refs"] = int(existing.get("_refs") or 1) + 1
                self._resume_window_fit_if_finished(existing)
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
            game_path = str(getattr(task, "game_path", None) or "").strip()
            if not game_path:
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
        if script_exe and target_name.lower() == Path(script_exe).name.lower():
            self._add_event(
                "resolution",
                f"{script_name or '任务'}：规则目标 {target_name} 是脚本自身，已跳过（只改游戏进程窗口）",
                "warn",
            )
            return None
        launch_candidate = bool(
            game_manager is not None
            and game_path
            and game_type.lower() == "client"
            and Path(str(game_path)).name.lower() == target_name.lower()
        )
        if not launch_candidate and winapi is None:
            return None
        owner_keys = self._account_owner_keys(game_path, target_name, targets)
        with self._lock:
            existing = self._account_sessions.get(task_key)
            if existing is not None:
                existing["_refs"] = int(existing.get("_refs") or 1) + 1
                self._resume_window_fit_if_finished(existing)
                return existing
            for active in self._account_sessions.values():
                if active.get("_finalized"):
                    continue
                if set(active.get("ownerKeys") or ()) & owner_keys:
                    active["_refs"] = int(active.get("_refs") or 1) + 1
                    self._resume_window_fit_if_finished(active)
                    return active
            self._account_session_seq += 1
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
                "ownerKeys": sorted(owner_keys),
                "ownerToken": f"{self._instance_token}:{self._account_session_seq}",
                "_refs": 1,
            }
            self._account_sessions[task_key] = session
        if launch_candidate:
            try:
                task.game_manager = _GameLaunchProxy(self, session)
                session["path"] = "launch"
            except Exception:
                logger.warning(
                    "preflight runtime: 包装 game_manager 失败，改用游戏窗口校正", exc_info=True
                )
                session["path"] = "window"
        if session["path"] == "window" and winapi is None:
            session["_finalized"] = True
            with self._lock:
                if self._account_sessions.get(task_key) is session:
                    self._account_sessions.pop(task_key, None)
            return None
        self._ensure_baseline_snapshot(session, str(game_path or ""), stage="pre_run")
        if session["path"] == "launch":
            if winapi is not None:
                self._start_launch_fallback(session)
        else:
            self._start_window_fit(session)
        return session

    @staticmethod
    def _account_owner_keys(
        game_path: Any, target_name: str, targets: list[str]
    ) -> set[str]:
        keys: set[str] = set()
        if game_path:
            keys.add("exe:" + os.path.normcase(os.path.normpath(str(game_path))))
        for item in [target_name, *targets]:
            name = Path(str(item)).name
            if name:
                keys.add("process:" + name.casefold())
        return keys

    def _resume_window_fit_if_finished(self, session: dict[str, Any]) -> None:
        if session.get("_finalized") or session.get("path") != "window":
            return
        if winapi is None or self._stop.is_set():
            return
        thread = session.get("_fitThread")
        if thread is None:
            return
        try:
            if thread.is_alive():
                return
        except Exception:
            return
        started_at = session.get("_fitStartedAt")
        if started_at is not None and time.time() - float(started_at) < WINDOW_FIT_INTERVAL:
            return
        self._start_window_fit(session)

    def _ensure_baseline_snapshot(
        self,
        session: dict[str, Any],
        exe: str,
        *,
        stage: str,
    ) -> None:
        if not session.get("restoreEnabled") or session.get("snapshot") is not None:
            return
        exe = str(exe or "").strip()
        if not exe:
            return
        try:
            snap = res_mod.capture_unity_snapshot(exe)
        except Exception:
            snap = None
        if snap is None:
            return
        baseline_source = str(snap.get("baselineSource") or "")
        if not baseline_source:
            try:
                transaction = res_mod.host_display_transaction(exe)
            except Exception:
                transaction = None
            if transaction is not None:
                merged = res_mod.merge_host_baseline(snap, transaction)
                if isinstance(merged, dict):
                    snap = merged
                    baseline_source = str(transaction.get("kind") or "")
        if not baseline_source and stage == "window_pre_apply":
            return
        if not isinstance(snap, dict):
            return
        snap["baselineSource"] = baseline_source or stage
        self._store_snapshot(session, snap, exe)

    def _store_snapshot(self, session: dict[str, Any], snap: dict[str, Any], exe: str) -> None:
        snap_id = res_mod.journal_key(exe)
        owner = str(session.get("ownerToken") or "")
        record = dict(snap)
        record["ownerToken"] = owner
        session["snapshot"] = record
        session["snapshotId"] = snap_id
        session["gameExe"] = exe
        adopted: dict[str, Any] | None = None

        def _mutate(data: dict[str, Any]) -> None:
            nonlocal adopted
            pending = data["pendingResolution"]
            existing = pending.get(snap_id)
            if isinstance(existing, dict) and isinstance(existing.get("values"), dict):
                # 接管上一次会话残留的运行前快照（例如恢复失败或延迟恢复超时），
                # 并把 journal 所有权更新到当前会话，保证恢复成功后能正常清理。
                adopted = dict(existing)
                for key, value in record.items():
                    if key not in adopted:
                        adopted[key] = value
                adopted["ownerToken"] = owner
                pending[snap_id] = adopted
                return
            pending[snap_id] = record

        self.journal.update(_mutate)
        if adopted is not None:
            session["snapshot"] = adopted

    def _pending_snapshot_owned(self, snap_id: str, owner: str) -> bool | None:
        reader = getattr(self.journal, "read_checked", None)
        if callable(reader):
            data = reader()
            if data is None:
                return None
        else:
            try:
                data = self.journal.read()
            except Exception:
                return None
        pending = data.get("pendingResolution") or {}
        item = pending.get(snap_id) if isinstance(pending, dict) else None
        if not isinstance(item, dict):
            return False
        return str(item.get("ownerToken") or "") == str(owner or "")

    def _pop_pending_snapshot(self, snap_id: str, session: dict[str, Any] | None = None) -> None:
        owner = str(session.get("ownerToken") or "") if session is not None else ""

        def _mutate(data: dict[str, Any]) -> None:
            pending = data["pendingResolution"]
            item = pending.get(snap_id)
            if (
                session is not None
                and isinstance(item, dict)
                and item.get("ownerToken") not in (None, owner)
            ):
                return
            pending.pop(snap_id, None)

        self.journal.update(_mutate)

    def _mark_pending_deferred(
        self, snap_id: str, session: dict[str, Any] | None = None
    ) -> None:
        owner = str(session.get("ownerToken") or "") if session is not None else ""

        def _mutate(data: dict[str, Any]) -> None:
            pending = data["pendingResolution"]
            item = pending.get(snap_id)
            if not isinstance(item, dict):
                return
            if session is not None and item.get("ownerToken") not in (None, owner):
                return
            item["deferred"] = True

        self.journal.update(_mutate)

    def _merge_host_baseline(self, snap: Any) -> Any:
        if not isinstance(snap, dict):
            return snap
        exe = str(snap.get("exe") or "")
        if not exe:
            return snap
        try:
            transaction = res_mod.host_display_transaction(
                exe, registry_path=snap.get("registryPath")
            )
        except Exception:
            transaction = None
        if transaction is None:
            return snap
        merged = res_mod.merge_host_baseline(snap, transaction)
        return merged if isinstance(merged, dict) else snap

    def _reconcile_session_snapshot(self, session: dict[str, Any]) -> None:
        snap = session.get("snapshot")
        merged = self._merge_host_baseline(snap)
        if merged is snap or not isinstance(merged, dict):
            return
        session["snapshot"] = merged
        snap_id = session.get("snapshotId")
        if not snap_id:
            return
        owner = str(session.get("ownerToken") or "")

        def _mutate(data: dict[str, Any]) -> None:
            pending = data["pendingResolution"]
            item = pending.get(snap_id)
            if not isinstance(item, dict):
                return
            if item.get("ownerToken") not in (None, owner):
                return
            updated = dict(merged)
            if item.get("deferred"):
                updated["deferred"] = True
            pending[snap_id] = updated

        self.journal.update(_mutate)

    def _start_launch_fallback(self, session: dict[str, Any]) -> None:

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
        session["_fitStartedAt"] = time.time()
        thread.start()

    def _window_fit_loop(self, session: dict[str, Any], stop: threading.Event) -> None:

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
            if now - stable_since < WINDOW_FIT_STABLE_SECONDS:
                continue
            session["matchedTarget"] = matched_target
            current = session.get("window") or {}
            if current.get("hwnd") == hwnd and current.get("applied"):
                expected = current.get("client") or [rule.width, rule.height]
                real = winapi.client_size(hwnd) or (0, 0)
                if abs(real[0] - int(expected[0])) <= 8 and abs(real[1] - int(expected[1])) <= 8:
                    continue
                if attempts >= WINDOW_FIT_MAX_ATTEMPTS:
                    continue
            if session.get("snapshot") is None and not session.get("_windowSnapshotTried"):
                try:
                    pid = int(win.get("pid") or 0)
                    exe = winapi.process_exe_path(pid) if winapi is not None and pid else None
                except Exception:
                    exe = None
                if not exe:
                    exe = session.get("gameExe")
                if exe:
                    session["_windowSnapshotTried"] = True
                    self._ensure_baseline_snapshot(
                        session, str(exe), stage="window_pre_apply"
                    )
            state = winapi.apply_window_resolution(hwnd, rule.width, rule.height, rule.mode)
            if state.get("ok"):
                failures = 0
                attempts += 1
                previous = session.get("window")
                if previous:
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
                delay = WINDOW_FIT_INTERVAL * (2 ** min(failures, 5))
                delay = min(delay, WINDOW_FIT_FAILURE_BACKOFF_MAX)
                if stop.wait(delay):
                    return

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
            await asyncio.to_thread(
                self._ensure_baseline_snapshot, session, str(exe or ""), stage="pre_launch"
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

    async def _end_account_session_async(self, session: dict[str, Any] | None) -> None:
        if session is None:
            return
        await asyncio.to_thread(self._end_account_session, session)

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

        snap = session.get("snapshot")
        snap_id = session.get("snapshotId")
        if not session["restoreEnabled"]:
            if snap_id:
                self._pop_pending_snapshot(snap_id, session)
            return
        if snap is None or not snap_id:
            return
        self._reconcile_session_snapshot(session)
        snap = session.get("snapshot")
        running = self._is_game_running(session.get("gameExe") or "")
        if running:
            record["restore"] = (
                (record.get("restore") + "；" if record.get("restore") else "")
                + "游戏进程仍在运行：退出后自动还原运行前保存的分辨率"
            )
            self._mark_pending_deferred(snap_id, session)
            self._start_deferred_restore(snap_id, snap)
            self._add_event(
                "resolution",
                f"{session['scriptName']}：{record['restore']}（运行前 {res_mod.describe_snapshot(snap)}）",
            )
            return
        res = res_mod.restore_unity_snapshot(snap)
        if res.get("ok"):
            self._pop_pending_snapshot(snap_id, session)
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
        owner = str(snap.get("ownerToken") or "")

        def worker() -> None:
            deadline = time.time() + 6 * 3600
            read_failure_logged = False
            while not self._stop.wait(2.0):
                try:
                    owned = self._pending_snapshot_owned(snap_id, owner)
                    if owned is None:
                        if not read_failure_logged:
                            logger.warning(
                                "bettermas runtime: 读取 journal 失败，延迟分辨率恢复将稍后重试"
                            )
                            read_failure_logged = True
                    else:
                        read_failure_logged = False
                        if not owned:
                            return
                        if not self._is_game_running(str(snap.get("exe") or "")):
                            merged = self._merge_host_baseline(snap)
                            target = merged if isinstance(merged, dict) else snap
                            res = res_mod.restore_unity_snapshot(target)
                            if res.get("ok"):
                                self._pop_pending_snapshot(snap_id, {"ownerToken": owner})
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

    def recover(self, *, include_input: bool = True) -> None:

        data = self.journal.read()
        pending_res = data.get("pendingResolution") or {}
        for snap_id, snap in list(pending_res.items()):
            try:
                if not isinstance(snap, dict):
                    self._pop_pending_snapshot(snap_id)
                    continue
                merged = self._merge_host_baseline(snap)
                if isinstance(merged, dict) and merged is not snap:
                    snap = merged
                    self.journal.update(
                        lambda d, _id=snap_id, _snap=snap: d["pendingResolution"].__setitem__(
                            _id, _snap
                        )
                        if _id in d["pendingResolution"]
                        else None
                    )
                if self._is_game_running(str(snap.get("exe") or "")):
                    self._mark_pending_deferred(snap_id)
                    self._start_deferred_restore(snap_id, snap)
                    self._add_event(
                        "recover",
                        f"发现未完成的分辨率恢复（运行前 {res_mod.describe_snapshot(snap)}），"
                        "游戏进程仍在运行，退出后自动还原",
                    )
                    continue
                res = res_mod.restore_unity_snapshot(snap)
                if res.get("ok"):
                    self._pop_pending_snapshot(snap_id)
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

    def snapshot(self) -> dict[str, Any]:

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
