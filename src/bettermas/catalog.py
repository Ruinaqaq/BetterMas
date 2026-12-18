"""脚本 / 游戏进程目录：给设置页的自动填充与按游戏推荐分辨率用。

这里维护的是 AUTO-MAS 常见脚本适配器的默认对应关系。脚本名允许用户自定义，
所以优先用配置类型（``MAAConfig`` 等）匹配；类型拿不到时再退回脚本名/别名。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable

# 每项：脚本类型、显示名、游戏名、常见进程、推荐分辨率（16:9）。
GAME_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "scriptType": "BetterGIConfig",
        "script": "BetterGI",
        "aliases": ("原神", "Genshin"),
        "game": "原神",
        "processes": ("YuanShen.exe", "GenshinImpact.exe"),
        "width": 1920,
        "height": 1080,
    },
    {
        "scriptType": "MAAConfig",
        "script": "MAA",
        "aliases": ("MaaAssistantArknights", "明日方舟"),
        "game": "明日方舟",
        "processes": (
            "Arknights.exe",
            "MuMuPlayer.exe",
            "MuMuPlayer-12.0.exe",
            "LDPlayer9.exe",
            "dnplayer.exe",
            "BlueStacks_nxt.exe",
        ),
        "width": 1280,
        "height": 720,
    },
    {
        "scriptType": "MaaEndConfig",
        "script": "MaaEnd",
        "aliases": ("终末地", "Endfield"),
        "game": "明日方舟：终末地",
        "processes": ("Endfield.exe",),
        "width": 1280,
        "height": 720,
    },
    {
        "scriptType": "OkNteConfig",
        "script": "OkNte",
        "aliases": ("ok-nte", "异环"),
        "game": "异环",
        "processes": ("HTGame.exe",),
        "width": 1920,
        "height": 1080,
    },
    {
        "scriptType": "BAAHConfig",
        "script": "BAAH",
        "aliases": ("蔚蓝档案", "BlueArchive"),
        "game": "蔚蓝档案",
        "processes": ("BlueArchive.exe",),
        "width": 1280,
        "height": 720,
    },
    {
        "scriptType": "ZzzOdConfig",
        "script": "ZzzOd",
        "aliases": ("绝区零一条龙", "绝区零", "ZZZ-OD"),
        "game": "绝区零",
        "processes": ("ZenlessZoneZero.exe",),
        "width": 1920,
        "height": 1080,
    },
    {
        "scriptType": "WhimboxConfig",
        "script": "Whimbox",
        "aliases": ("奇想盒", "鸣潮"),
        "game": "鸣潮",
        "processes": ("Wuthering Waves.exe", "Client-Win64-Shipping.exe"),
        "width": 1920,
        "height": 1080,
    },
    {
        "scriptType": "OkwwConfig",
        "script": "Okww",
        "aliases": ("OK-WW", "ok-ww", "鸣潮"),
        "game": "鸣潮",
        "processes": ("Wuthering Waves.exe", "Client-Win64-Shipping.exe"),
        "width": 1920,
        "height": 1080,
    },
    {
        "scriptType": "HSRConfig",
        "script": "HSR",
        "aliases": ("崩坏：星穹铁道", "星穹铁道", "M7A", "SRA", "三月七"),
        "game": "崩坏：星穹铁道",
        "processes": ("StarRail.exe",),
        "width": 1920,
        "height": 1080,
    },
    {
        "scriptType": "SRCConfig",
        "script": "SRC",
        "aliases": ("StarRailCopilot", "崩坏：星穹铁道"),
        "game": "崩坏：星穹铁道",
        "processes": ("StarRail.exe",),
        "width": 1920,
        "height": 1080,
    },
    {
        "scriptType": "M9AConfig",
        "script": "M9A",
        "aliases": ("重返未来1999", "重返未来：1999", "1999"),
        "game": "重返未来：1999",
        "processes": ("Reverse1999.exe",),
        "width": 1280,
        "height": 720,
    },
    {
        "scriptType": "MSSConfig",
        "script": "MSS",
        "aliases": ("星塔旅人", "StellaSora"),
        "game": "星塔旅人",
        "processes": ("StellaSora.exe",),
        "width": 1280,
        "height": 720,
    },
    {
        "scriptType": "MaaFWConfig",
        "script": "MaaFW",
        "aliases": ("MaaFramework", "MFW"),
        "game": "通用 MaaFramework 项目",
        "processes": (),
        "width": 1920,
        "height": 1080,
    },
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _entry_name(entry: Any) -> str:
    """兼容通用托管的大写 ``Info.Name`` 与插件托管的小写 ``info.name``。"""
    for holder_name in ("Info", "info"):
        holder = getattr(entry, holder_name, None)
        if holder is None:
            continue
        for field_name in ("Name", "name"):
            value = _text(getattr(holder, field_name, ""))
            if value:
                return value
    return ""


def _bound_emulator_process(entry: Any) -> str:
    """插件托管绑定了模拟器时，从绑定配置推断模拟器窗口进程（如 MuMuPlayer.exe）。"""
    try:
        from . import resolution as res_mod
        from .runtime import _host_emulator_hints, _pick_emulator_process

        hints = _host_emulator_hints(entry)
        candidates = res_mod.emulator_process_candidates(*hints)
        return _pick_emulator_process(candidates)
    except Exception:
        return ""


def _entry_process(entry: Any, preset: dict[str, Any] | None) -> str:
    """取托管里配置的游戏进程；通用托管读 ``Game.ProcessName``/``Game.Path``。"""
    for holder_name in ("Game", "game"):
        holder = getattr(entry, holder_name, None)
        if holder is None:
            continue
        for field_name in ("ProcessName", "process_name"):
            value = _text(getattr(holder, field_name, ""))
            if value:
                return os.path.basename(value)
        for field_name in ("Path", "path"):
            value = _text(getattr(holder, field_name, ""))
            if value:
                name = Path(value).name
                if name:
                    return name
    emulator_process = _bound_emulator_process(entry)
    if emulator_process:
        return emulator_process
    if preset:
        processes = preset.get("processes") or ()
        if processes:
            return str(processes[0])
    return ""


def _running_game_processes() -> list[str]:
    """只回传命中预设的进程名，避免把整机进程列表带到前端。"""
    known = {
        str(name).lower()
        for preset in GAME_PRESETS
        for name in (preset.get("processes") or ())
    }
    if not known:
        return []
    try:
        import psutil  # type: ignore

        found = {
            proc.info.get("name") or ""
            for proc in psutil.process_iter(["name"])
        }
    except Exception:
        return []
    return sorted(
        name for name in found if name and name.lower() in known
    )


def _configured_scripts() -> list[dict[str, str]]:
    try:
        from auto_mas_core import Config

        entries: Iterable[tuple[Any, Any]] = Config.ScriptConfig.items()
    except Exception:
        return []

    scripts: list[dict[str, str]] = []
    for uid, entry in entries:
        type_name = type(entry).__name__
        preset = next(
            (item for item in GAME_PRESETS if item["scriptType"] == type_name),
            None,
        )
        name = _entry_name(entry)
        if not name:
            continue
        scripts.append(
            {
                "id": str(uid),
                "name": name,
                "scriptType": type_name,
                "process": _entry_process(entry, preset),
                "game": str(preset.get("game") or "") if preset else "",
            }
        )
    return scripts


def build_catalog() -> dict[str, Any]:
    """设置页一次拉取：预设、已配置托管、当前运行中的常见游戏进程。"""
    return {
        "presets": [
            {
                **preset,
                "aliases": list(preset.get("aliases") or ()),
                "processes": list(preset.get("processes") or ()),
            }
            for preset in GAME_PRESETS
        ],
        "scripts": _configured_scripts(),
        "running": _running_game_processes(),
    }