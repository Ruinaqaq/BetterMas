from __future__ import annotations

import logging
from typing import Any

try:  # pragma: no cover
    from . import winapi
except Exception:  # pragma: no cover
    winapi = None  # type: ignore[assignment]

logger = logging.getLogger("bettermas")

def control_is_client(control: Any) -> bool:

    if control is None:
        return False
    try:
        from app.plugin.base.client import ClientControl

        return isinstance(control, ClientControl)
    except Exception:
        return type(control).__name__.endswith("ClientControl") or type(
            control
        ).__module__.endswith(".base.client")

def host_client_executable_path(owner: Any) -> str:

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
    try:
        from app.task.game import selected_game_session

        session = selected_game_session()
        control = getattr(session, "control", None) if session is not None else None
        if control_is_client(control):
            exe = getattr(control, "executable_path", None)
            return str(exe).strip() if exe else ""
    except Exception:
        logger.debug("bettermas runtime: 从当前游戏会话读取客户端路径失败", exc_info=True)
    return ""

def control_emulator_hints(control: Any, device_id: Any) -> list[str]:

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

def host_emulator_hints(script_config: Any, task: Any = None) -> list[str]:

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
                hints.extend(control_emulator_hints(control, device_id))
    game_session = getattr(task, "game_session", None)
    if game_session is not None:
        if device_id in (None, "", "-"):
            device_id = getattr(game_session, "device_uid", device_id)
        control = getattr(game_session, "control", None)
        if control is not None:
            hints.extend(control_emulator_hints(control, device_id))
    return [item for item in dict.fromkeys(hints) if item]

def pick_emulator_process(candidates: list[str]) -> str:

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
