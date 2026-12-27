"""日志汇总：读取各软件日志，提取「收尾汇总」式的材料 / 奖励记录并累计收集。

数据来源：
- AUTO-MAS 已配置托管（通用脚本 ``Script.LogPath`` / ``Script.LogPathFormat`` / ``Info.RootPath``；
  MaaEnd ``Info.Path``；HSR ``Info.M7APath`` / ``Info.SRAPath``；BAAH ``Script.BAAHPath.parent``；
  MaaFW / M9A / MSS 的宿主内嵌托管视图 ``data/mfw/<script_id前12位>/``，其中 M9A 业务日志位于
  ``debug/custom/*.log``）；
- 常见软件安装目录与运行中进程路径的自动发现（BetterGI、三月七小助手、MAA、M9A 等）。

解析后的记录按「文件 + 内容签名」去重后持久化到
``<宿主 data>/bettermas/log_summary.json``，重复读取不会重复计数；
日志继续追加或新增当日日志时只增量更新变化的文件。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from .catalog import GAME_PRESETS

STORE_FILE = "log_summary.json"
STORE_SCHEMA = 1
# 解析规则版本：升级后丢弃文件缓存并重新解析日志，让新规则立即生效。
PARSER_VERSION = 6
DEFAULT_DAYS = 7
MAX_DAYS = 30
MAX_ENTRIES = 3000
MAX_FILE_BYTES = 32 * 1024 * 1024
PUBLIC_ENTRY_LIMIT = 12
PUBLIC_SOURCE_LIMIT = 12
PUBLIC_MATERIAL_LIMIT = 300

_STORE_LOCK = threading.RLock()

_DATE_RE = re.compile(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})")


def _now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone().isoformat(
        timespec="seconds"
    )


def _clamp_days(days: Any) -> int:
    try:
        value = int(days)
    except (TypeError, ValueError):
        value = DEFAULT_DAYS
    return max(1, min(MAX_DAYS, value))


# ── 软件类型识别 ─────────────────────────────────────────────────────────────


_SCRIPT_TYPE_KIND = {
    "bettergiconfig": "bettergi",
    "hsrconfig": "m7a",
    "maaendconfig": "maaend",
    "maafwconfig": "general",
    "m9aconfig": "m9a",
    "mssconfig": "mss",
    "baahconfig": "baah",
}


def _software_kind(script_type: str, name: str, log_path: str = "") -> str:
    """按配置类型 / 托管名 / 日志路径判断软件类型。"""
    type_key = str(script_type or "").strip().lower()
    if type_key in _SCRIPT_TYPE_KIND:
        return _SCRIPT_TYPE_KIND[type_key]
    haystack = f"{script_type} {name} {log_path}".lower()
    if "bettergi" in haystack or "better-genshin-impact" in haystack:
        return "bettergi"
    if "march7th" in haystack or "三月七" in haystack or "m7a" in haystack:
        return "m7a"
    if "m9a" in haystack or "1999" in haystack:
        return "m9a"
    if "maaend" in haystack or "终末地" in haystack or "endfield" in haystack:
        return "maaend"
    if "baah" in haystack or "蔚蓝档案" in haystack or "碧蓝档案" in haystack or "bluearchive" in haystack:
        return "baah"
    if "mss" in haystack or "stellasora" in haystack or "星塔旅人" in haystack:
        return "mss"
    if "aalc" in haystack or "边狱" in haystack or "limbus" in haystack:
        return "aalc"
    if "maafgo" in haystack or "fgo" in haystack:
        return "maafgo"
    if "maa" in haystack:
        return "maa"
    return "general"


_SOFTWARE_LABEL = {
    "bettergi": "BetterGI",
    "m7a": "三月七小助手",
    "maa": "MAA",
    "maaend": "MaaEnd",
    "m9a": "M9A",
    "baah": "BAAH",
    "mss": "MSS",
    "aalc": "AALC",
    "maafgo": "MaaFGO",
    "general": "通用脚本",
}


def _preset_for_script(script_type: str, name: str) -> dict[str, Any] | None:
    for preset in GAME_PRESETS:
        if preset.get("scriptType") == script_type:
            return preset
    key = name.strip().lower()
    if not key:
        return None
    for preset in GAME_PRESETS:
        names = [str(preset.get("script") or ""), *[str(a) for a in (preset.get("aliases") or ())]]
        if any(item.strip().lower() == key for item in names if item):
            return preset
    return None


def _default_patterns(kind: str) -> list[str]:
    if kind == "bettergi":
        return [r"better-genshin-impact.*\.log"]
    if kind == "m7a":
        # M7A 日志通常是 YYYY-MM-DD.log；兼容 HSR 托管的 SRA 等其他 .log 命名。
        return [r"\d{4}-\d{2}-\d{2}\.log", r".*\.log"]
    if kind == "maa":
        return [r".*\.log"]
    return [r".*\.(?:log|txt)"]


def _default_dirs(kind: str, root: Path) -> list[Path]:
    if kind == "bettergi":
        return [root / "log", root / "logs"]
    if kind == "m7a":
        return [root / "userdata" / "logs", root / "logs"]
    if kind == "baah":
        return [root / "DATA" / "LOGS", root / "debug", root / "logs", root / "log"]
    if kind in {"m9a", "mss"}:
        # M9A / MSS 的项目业务日志写在 <项目根>/debug/custom/*.log，需优先扫描该子目录。
        return [
            root / "debug" / "custom",
            root / "debug",
            root / "logs",
            root / "log",
        ]
    if kind in {"maa", "maaend", "aalc", "maafgo"}:
        return [root / "debug", root / "logs", root / "log"]
    return [root / "log", root / "logs"]


def _format_to_regex(fmt: str) -> str:
    """把 strptime 风格的文件名格式（如 ``%Y%m%d``）转成文件名匹配正则。"""
    tokens = {
        "%Y": r"\d{4}",
        "%y": r"\d{2}",
        "%m": r"\d{1,2}",
        "%d": r"\d{1,2}",
        "%H": r"\d{2}",
        "%I": r"\d{1,2}",
        "%M": r"\d{2}",
        "%S": r"\d{2}",
        "%f": r"\d+",
        "%j": r"\d{3}",
        "%U": r"\d{1,2}",
        "%W": r"\d{1,2}",
        "%w": r"\d",
        "%A": r"\w+",
        "%a": r"\w+",
        "%B": r"\w+",
        "%b": r"\w+",
        "%p": r"[APap][Mm]",
        "%%": r"%",
    }
    out: list[str] = []
    index = 0
    while index < len(fmt):
        char = fmt[index]
        if char == "%" and index + 1 < len(fmt):
            directive = fmt[index : index + 2]
            out.append(tokens.get(directive, r".+?"))
            index += 2
            continue
        out.append(re.escape(char))
        index += 1
    return "".join(out)


_PREFIX_SENTINEL = "******"


def _log_patterns(software: str, log_path: Path | None, log_format: str) -> list[str]:
    """由 LogPath / LogPathFormat 推导日志文件名正则；推不出来时退回内置规则。"""
    patterns: list[str] = []
    suffix = log_path.suffix if log_path and log_path.suffix else ".log"
    fmt = (log_format or "").strip()
    if fmt:
        if fmt.endswith(_PREFIX_SENTINEL):
            # 与宿主 AutoProxy 一致：****** 表示按 strptime 前缀匹配任意日志名。
            prefix_fmt = fmt[: -len(_PREFIX_SENTINEL)]
            patterns.append(_format_to_regex(prefix_fmt) + r".*" + re.escape(suffix))
        else:
            patterns.append(_format_to_regex(fmt) + re.escape(suffix))
            # LogPathFormat 未带日期占位时也按裸格式名匹配
            if "%" not in fmt:
                patterns.append(re.escape(fmt) + re.escape(suffix))
    if log_path and log_path.name:
        # 同一目录下同前缀、同后缀的轮转日志（例如 better-genshin-impact20261219.log）
        stem = log_path.stem
        prefix = stem
        for index, char in enumerate(stem):
            if char.isdigit():
                prefix = stem[:index]
                break
        if prefix and prefix != stem:
            patterns.append(re.escape(prefix) + r".*" + re.escape(suffix))
        patterns.append(re.escape(log_path.name))
    for pattern in _default_patterns(software):
        if pattern not in patterns:
            patterns.append(pattern)
    # 去重保序
    return list(dict.fromkeys(pattern for pattern in patterns if pattern))


def _attr_holder(entry: Any, *names: str) -> Any:
    for name in names:
        holder = getattr(entry, name, None)
        if holder is not None:
            return holder
    return None


def _attr_text(holder: Any, *names: str) -> str:
    if holder is None:
        return ""
    for name in names:
        value = getattr(holder, name, None)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _entry_name(entry: Any) -> str:
    holder = _attr_holder(entry, "Info", "info")
    return _attr_text(holder, "Name", "name")


def _configured_script_rows() -> list[dict[str, Any]]:
    """读取 AUTO-MAS 已配置托管的日志配置；宿主外调用时返回空列表。"""
    try:
        from auto_mas_core import Config

        items: Iterable[tuple[Any, Any]] = Config.ScriptConfig.items()
    except Exception:
        return []
    rows: list[dict[str, Any]] = []
    for uid, entry in items:
        try:
            name = _entry_name(entry)
            if not name:
                continue
            type_name = type(entry).__name__
            info = _attr_holder(entry, "Info", "info")
            script = _attr_holder(entry, "Script", "script")
            rows.append(
                {
                    "id": str(uid),
                    "name": name,
                    "scriptType": type_name,
                    "rootPath": _attr_text(info, "RootPath", "root_path"),
                    "infoPath": _attr_text(info, "Path", "path"),
                    "m7aPath": _attr_text(info, "M7APath", "m7a_path"),
                    "sraPath": _attr_text(info, "SRAPath", "sra_path"),
                    "logPath": _attr_text(script, "LogPath", "log_path"),
                    "logPathFormat": _attr_text(script, "LogPathFormat", "log_path_format"),
                    "baahPath": _attr_text(script, "BAAHPath", "baah_path"),
                }
            )
        except Exception:
            continue
    return rows


# ── 日志来源发现 ─────────────────────────────────────────────────────────────

_COMMON_DIR_NAMES = ("程序", "Program Files", "Program Files (x86)", "Games", "apps", "Apps", "软件")


def _scan_common_install_roots() -> list[tuple[str, Path]]:
    """在常见安装根目录的一级子目录里找已知软件（仅列目录，不做递归搜索）。"""
    roots: list[Path] = []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_name)
        if not base:
            continue
        path = Path(base)
        roots.append(path / "Programs" if env_name == "LOCALAPPDATA" else path)
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        drive = Path(f"{letter}:\\")
        if not drive.exists():
            continue
        for sub in _COMMON_DIR_NAMES:
            roots.append(drive / sub)

    found: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for root in roots:
        try:
            if not root.is_dir():
                continue
            with os.scandir(root) as entries:
                for child in entries:
                    try:
                        if not child.is_dir(follow_symlinks=False):
                            continue
                        lower = child.name.lower()
                        kind = ""
                        if "bettergi" in lower:
                            kind = "bettergi"
                        elif "march7th" in lower:
                            kind = "m7a"
                        elif lower in {"maa", "maaassistantarknights", "maaassistant"}:
                            kind = "maa"
                        elif "m9a" in lower:
                            kind = "m9a"
                        if not kind:
                            continue
                        key = f"{kind}|{os.path.normcase(child.path)}"
                        if key in seen:
                            continue
                        seen.add(key)
                        found.append((kind, Path(child.path)))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def _scan_process_roots() -> list[tuple[str, Path]]:
    """从正在运行的软件进程可执行文件路径推断安装目录。"""
    try:
        import psutil  # type: ignore

        processes = psutil.process_iter(["name", "exe"])
    except Exception:
        return []
    found: list[tuple[str, Path]] = []
    for proc in processes:
        try:
            info = proc.info or {}
            name = str(info.get("name") or "").lower()
            exe = str(info.get("exe") or "").strip()
            if not exe:
                continue
            kind = ""
            if name.startswith("bettergi"):
                kind = "bettergi"
            elif "march7th" in name:
                kind = "m7a"
            elif name in {"maa.exe", "maaassistantarknights.exe"}:
                kind = "maa"
            if kind:
                found.append((kind, Path(exe).parent))
        except Exception:
            continue
    return found


def _existing_files(directory: Path, patterns: list[re.Pattern[str]], cutoff: float) -> list[Path]:
    """列出目录内匹配文件名模式且在时间窗口内的日志文件。"""
    result: list[Path] = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    if not entry.is_file():
                        continue
                    if not any(pattern.fullmatch(entry.name) for pattern in patterns):
                        continue
                    stat = entry.stat()
                    if stat.st_mtime < cutoff:
                        continue
                    result.append(Path(entry.path))
                except OSError:
                    continue
    except OSError:
        return []
    return result


def _window_cutoff(days: int) -> float:
    """时间窗口起点：从今天 0 点往前推 N 天的 0 点（「最近 N 天」按自然日算）。"""
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight - timedelta(days=days)).timestamp()


def _window_start_date(days: int) -> str:
    """与日志文件窗口一致的起始自然日（YYYY-MM-DD）。"""
    return datetime.fromtimestamp(_window_cutoff(days)).strftime("%Y-%m-%d")


def _window_end_date() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _entry_in_scope(entry: dict[str, Any]) -> bool:
    """过滤不属于采集范围的记录（如兑换码及纯兑换码步骤）。"""
    title = str(entry.get("title") or "")
    raw_items = [item for item in (entry.get("items") or []) if isinstance(item, dict)]
    kept_items = [
        item
        for item in raw_items
        if str(item.get("name") or "").strip() not in _NON_COLLECT_NAMES
    ]
    if raw_items and not kept_items:
        return False
    if "兑换码" in title and not kept_items:
        return False
    return True


def entries_in_window(store: dict[str, Any], days: int) -> list[dict[str, Any]]:
    """按「最近 N 天」过滤记录：旧记录保留在存储里，但不参与当前汇总。"""
    cutoff = _window_start_date(_clamp_days(days))
    entries = [
        entry
        for entry in (store.get("entries") or {}).values()
        if isinstance(entry, dict)
        and str(entry.get("date") or "") >= cutoff
        and _entry_in_scope(entry)
    ]
    entries.sort(
        key=lambda entry: (str(entry.get("date") or ""), str(entry.get("collectedAt") or "")),
        reverse=True,
    )
    return entries


def _host_data_root() -> Path:
    """宿主 data 目录；用于推导 MaaFW 内嵌托管视图 ``data/mfw/<script_id前12位>``。"""
    try:
        from auto_mas_core import Config

        raw = getattr(Config, "data_path", None)
        if raw:
            return Path(str(raw))
    except Exception:
        pass
    return Path.cwd() / "data"


def _embedded_mfw_view_dirs(script_id: str, data_root: Path) -> list[Path]:
    """MaaFW / M9A / MSS 的运行视图目录（优先宿主真实命名，兼容测试/旧 ID 的前 12 位）。"""
    raw_id = str(script_id or "").strip()
    if not raw_id:
        return []
    names: list[str] = []
    try:
        names.append(uuid.UUID(raw_id).hex[:12])
    except ValueError:
        pass
    plain = raw_id[:12]
    if plain and plain not in names:
        names.append(plain)
    if not names:
        return []
    root = data_root / "mfw"
    existing = [root / name for name in names if (root / name).is_dir()]
    return existing or [root / names[0]]


def _path_root_from_value(value: str) -> Path | None:
    text = str(value or "").strip()
    if not text:
        return None
    path = Path(text)
    return path.parent if path.suffix.lower() == ".exe" else path


def _compile_patterns(patterns: Iterable[str]) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error:
            continue
    return compiled


def _collect_source_files(
    dirs: Iterable[str], patterns: Iterable[str], cutoff: float
) -> list[str]:
    compiled = _compile_patterns(patterns)
    files: list[Path] = []
    for directory in dirs:
        files.extend(_existing_files(Path(directory), compiled, cutoff))
    # 去重（同文件可能命中多个目录）
    return list(dict.fromkeys(str(path) for path in files))


def discover_sources(
    days: int = DEFAULT_DAYS,
    data_root: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """组装日志来源：已配置托管优先，再用常见安装目录 / 进程做兜底发现。"""
    days = _clamp_days(days)
    cutoff = _window_cutoff(days)
    host_data = Path(data_root) if data_root is not None else _host_data_root()
    raw: list[dict[str, Any]] = []

    for row in _configured_script_rows():
        type_key = str(row.get("scriptType") or "").strip().lower()
        kind = _software_kind(row["scriptType"], row["name"], row["logPath"])
        preset = _preset_for_script(row["scriptType"], row["name"])
        log_path = Path(row["logPath"]) if row["logPath"] else None
        roots: list[Path] = []
        embedded_roots: list[Path] = []
        if row["rootPath"]:
            roots.append(Path(row["rootPath"]))
        if type_key == "maaendconfig":
            # MaaEnd 宿主把程序根路径存在 Info.Path，日志位于 <Path>/debug/maa.log。
            info_root = _path_root_from_value(row.get("infoPath") or "")
            if info_root is not None:
                roots.append(info_root)
        elif type_key == "hsrconfig":
            # HSR 托管由三月七 / SRA 路径派生日志目录：<root>/userdata/logs 与旧版 <root>/logs。
            for key in ("m7aPath", "sraPath"):
                root_path = _path_root_from_value(row.get(key) or "")
                if root_path is not None:
                    roots.append(root_path)
        elif type_key == "baahconfig":
            baah_path = str(row.get("baahPath") or "").strip()
            if baah_path:
                # BAAHPath 是主程序路径，程序根目录是其 parent，日志在 <root>/DATA/LOGS。
                roots.append(Path(baah_path).parent)
        elif type_key in {"maafwconfig", "m9aconfig", "mssconfig"}:
            # Info.Path 只是导入来源；实际运行与落盘都在宿主内嵌视图 data/mfw/<script_id前12位>/。
            embedded_roots = _embedded_mfw_view_dirs(row.get("id") or "", host_data)
            roots.extend(embedded_roots)
        else:
            embedded_roots = []

        dirs: list[Path] = []
        if log_path is not None:
            dirs.append(log_path.parent)
        for root in roots:
            if type_key == "m9aconfig" and root in embedded_roots:
                # M9A 业务奖励在 <view>/debug/custom/*.log；宿主 debug/maafw.log 是 MaaFW 框架原生日志，
                # 不再扫描顶层 debug 目录，避免同一批奖励行从两份日志重复计入。
                dirs.extend(
                    [
                        root / "debug" / "custom",
                        root / "logs",
                        root / "log",
                    ]
                )
            else:
                dirs.extend(_default_dirs(kind, root))
                if type_key == "maafwconfig":
                    # MaaFWConfig 归类为 general，但原生日志固定落在 <项目根>/debug/maafw.log，
                    # 项目自身日志可能写在 debug/custom/*.log。
                    dirs.extend([root / "debug" / "custom", root / "debug"])
            if log_path is not None:
                try:
                    rel_parent = log_path.parent.name.lower()
                    if rel_parent and (root / rel_parent).is_dir():
                        dirs.append(root / rel_parent)
                except Exception:
                    pass
        dirs = list(dict.fromkeys(dirs))
        patterns = _log_patterns(kind, log_path, row["logPathFormat"])
        raw.append(
            {
                "name": row["name"],
                "software": kind,
                "scriptType": row["scriptType"],
                "game": str((preset or {}).get("game") or ""),
                "configured": True,
                "dirs": [str(d) for d in dirs],
                "patterns": patterns,
                "files": [],
            }
        )

    # 已配置来源先算出实际文件。只有真正发现日志文件的已配置来源才压制同类型自动发现：
    # 即使视图目录存在（例如只有框架 debug/maafw.log、没有业务日志），也允许兜底扫描其他安装目录，
    # 避免空配置 / 无日志窗口的来源把可自动发现的 M9A / MAA 日志一起屏蔽。
    configured_kinds: set[str] = set()
    configured_dirs: set[str] = set()
    for item in raw:
        item["files"] = _collect_source_files(item["dirs"], item["patterns"], cutoff)
        for directory in item["dirs"]:
            configured_dirs.add(os.path.normcase(directory))
        if item["files"]:
            configured_kinds.add(item["software"])

    # 兜底发现：只在该软件没有任何有效已配置来源时加入，避免重复读取同一批日志
    discovered: dict[str, dict[str, Any]] = {}
    for kind, root in [*_scan_common_install_roots(), *_scan_process_roots()]:
        if kind in configured_kinds:
            continue
        patterns = _default_patterns(kind)
        compiled = _compile_patterns(patterns)
        for directory in _default_dirs(kind, root):
            try:
                norm = os.path.normcase(str(directory))
            except Exception:
                continue
            if norm in configured_dirs or norm in discovered:
                continue
            if not _existing_files(directory, compiled, cutoff):
                continue
            entry = {
                "name": _SOFTWARE_LABEL.get(kind, root.name),
                "software": kind,
                "scriptType": "",
                "game": "",
                "configured": False,
                "dirs": [],
                "patterns": patterns,
                "files": [],
            }
            discovered[norm] = entry
            raw.append(entry)
            entry["dirs"].append(str(directory))

    sources: list[dict[str, Any]] = []
    for item in raw:
        if not item.get("configured"):
            item["files"] = _collect_source_files(item["dirs"], item["patterns"], cutoff)
            if not item["files"]:
                continue
        sources.append(item)
    return sources


# ── 日志解析 ─────────────────────────────────────────────────────────────────

_SUMMARY_NOTIFY_RE = re.compile(
    r"通知发送成功\s*[:：]\s*日期\s*[:：]?\s*(?P<date>\d{4}[/-]\d{1,2}[/-]\d{1,2})\s*[，,]\s*(?P<rest>.+)$"
)
_GAIN_LINE_RE = re.compile(r"获取(?P<name>[\u4e00-\u9fa5A-Za-z]{2,8})\s*[:：]\s*(?P<qty>\d+)")
_ONEDRAGON_SUMMARY_RE = re.compile(r"一条龙结束汇总\s*[:：]\s*[\"“]?(?P<body>.+?)[\"”]?\s*$")
_NOTIFY_SUMMARY_RE = re.compile(r"汇总通知\s*[:：]\s*(?P<body>.+?)\s*$")
_M7A_STEP_RE = re.compile(r"^\|\s*(?P<title>[^|]+?)\s*\|$")
_GENERIC_GAIN_RE = re.compile(
    r"(?:获得|获取|领取|收取|掉落|奖励|结算)\s*[:：]?\s*"
    r"(?P<name>[\u4e00-\u9fa5A-Za-z·]{2,12})\s*(?:[×xX*]|[:：]|数量\s*[:：]?)\s*(?P<qty>\d+)"
)
_GENERIC_TIMES_RE = re.compile(
    r"(?P<name>[\u4e00-\u9fa5A-Za-z·]{2,12})(?:\s*×\s*|\s+[xX*]\s*)(?P<qty>\d+)"
)
_GENERIC_KEYWORDS = ("获得", "获取", "领取", "掉落", "奖励", "结算")
_NON_COLLECT_NAMES = frozenset({"兑换码"})
_MAA_DROP_HEADER_RE = re.compile(r"掉落统计\s*[:：]\s*$")
_MAA_DROP_ITEM_RE = re.compile(
    r"^(?P<name>.+?)\s*[:：]\s*(?P<total>\d+)"
    r"(?:\s*[（(]\s*\+(?P<inc>\d+)\s*[）)])?\s*$"
)
_M9A_HINT_RE = re.compile(r"^\[[^\]]+\]\s*\[提示\]\s*(?P<body>.*)$")
_M9A_ITEM_RE = re.compile(r"^(?P<name>.+?)\s*[xX×*]\s*(?P<qty>\d+)\s*$")
_MAAEND_HEADER_RE = re.compile(r"获得以下物品\s*[:：]\s*$")
_MAAEND_ITEM_RE = re.compile(
    r"^(?:\[[^\]]+\]\s*)?(?P<name>.+?)\s*[×xX*]\s*(?P<qty>\d+)\s*$"
)
_BAAH_RES_RE = re.compile(r"(进入|退出)游戏时OCR到的资源信息\s*[:：]?\s*(?P<body>\{.*\})")
_BETTERGI_KEYWORDS = ("汇总", "通知发送成功", "获取", "领取", "交互或拾取")
# BetterGI 的「交互或拾取："xxx"」同时会记录战斗/交互标记和圣遗物狗粮套装名，这些不是材料。
# 真实日志行带 [HH:mm:ss.fff] [LEVEL] 前缀，OCR 文本也可能使用「」等中文引号，因此使用非锚定搜索并去掉外层引号。
_BETTERGI_PICKUP_RE = re.compile(
    r"(?:^|\]\s*)交互或拾取\s*[:：]\s*(?P<name>.+?)\s*$"
)
_BETTERGI_PICKUP_IGNORE = {
    "精英",
    "小怪",
    "调查",
    "拾取",
    "镇压沙暴",
    "冒险家",
    "游医",
    "幸运儿",
    "教官",
    "教官(1)",
    "战狂",
    "流放者",
}
# BetterGI 0.68+ 自动秘境 / 自动首领（含培养计划）开启「奖励识别」后，每轮领奖记录一行：
# 「自动秘境：本轮奖励识别结果 摩拉 x2000, 大英雄的经验 x3, 幽雾化形 x2」。
# 这些都是角色 / 武器培养材料，单独归入「培养材料」记录。
_BETTERGI_REWARD_RE = re.compile(
    r"本轮奖励识别结果\s*[:：]?\s*(?P<body>.+?)\s*$"
)
_BETTERGI_REWARD_ITEM_RE = re.compile(
    r"^(?P<name>.+?)\s*[xX×*]\s*(?P<qty>\d+)\s*$"
)


def _normalize_date(text: str) -> str:
    match = _DATE_RE.search(str(text or ""))
    if not match:
        return ""
    year, month, day = (int(part) for part in match.groups())
    return f"{year:04d}-{month:02d}-{day:02d}"


def _date_from_filename(name: str) -> str:
    # 常见文件名日期：20261219（BetterGI）或 2026-12-12（三月七小助手）
    for pattern in (r"(\d{4})(\d{2})(\d{2})", r"(\d{4})-(\d{1,2})-(\d{1,2})"):
        match = re.search(pattern, name)
        if not match:
            continue
        year, month, day = (int(part) for part in match.groups())
        if 2000 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"
    return ""


def _date_from_line(line: str) -> str:
    # 兼容裸日期、[2026-12-05 04:00:00] 与 [DEBUG] 2026-12-09 07:04:04 等日志前缀。
    match = re.match(r"^\s*(?:\[[A-Za-z]+\]\s*)?\[?(\d{4})-(\d{1,2})-(\d{1,2})[ T]", line)
    if match:
        year, month, day = (int(part) for part in match.groups())
        if 2000 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"
    return ""


def _clean_pickup_name(value: str) -> str:
    """去掉 BetterGI 拾取名称外层成对的引号 / 中文括号，并清理首尾空白。"""
    name = str(value or "").strip()
    pairs = {
        '"': '"',
        "'": "'",
        "“": "”",
        "”": "”",
        "「": "」",
        "『": "』",
        "【": "】",
        "《": "》",
    }
    while len(name) >= 2 and name[0] in pairs and name[-1] == pairs[name[0]]:
        name = name[1:-1].strip()
    return name


def _parse_bettergi(text: str, file_date: str) -> list[dict[str, Any]]:
    summary_records: list[dict[str, Any]] = []
    gain_records: list[dict[str, Any]] = []
    pickups: dict[str, int] = {}
    rewards: dict[str, int] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "本轮奖励识别结果" in line:
            # 自动秘境 / 自动首领 / 培养计划的领奖识别结果，按文件汇总为「培养材料」。
            # 跳过「本轮奖励识别结果为空」「…失败」等没有物品的提示行。
            reward_match = _BETTERGI_REWARD_RE.search(line)
            if reward_match:
                body = _clean_pickup_name(reward_match.group("body"))
                if body and body != "为空" and not body.startswith("为空"):
                    for part in re.split(r"[,，;；]", body):
                        part = part.strip()
                        if not part:
                            continue
                        item_match = _BETTERGI_REWARD_ITEM_RE.match(part)
                        if not item_match:
                            continue
                        name = _clean_pickup_name(item_match.group("name"))
                        qty = int(item_match.group("qty"))
                        if name and qty > 0 and name not in _NON_COLLECT_NAMES:
                            rewards[name] = rewards.get(name, 0) + qty
            continue
        if "交互或拾取" in line:
            # 怪物掉落 / 采集物 / 食材等：BetterGI 每拾取一次记录一行「交互或拾取："名称"」，无数量字段。
            pickup_match = _BETTERGI_PICKUP_RE.search(line)
            if pickup_match:
                name = _clean_pickup_name(pickup_match.group("name"))
                if (
                    name
                    and name not in _BETTERGI_PICKUP_IGNORE
                    and name not in _NON_COLLECT_NAMES
                ):
                    pickups[name] = pickups.get(name, 0) + 1
            continue
        if not any(keyword in line for keyword in _BETTERGI_KEYWORDS):
            continue
        match = _SUMMARY_NOTIFY_RE.search(line)
        if match:
            date = _normalize_date(match.group("date")) or file_date
            parts = [part.strip() for part in re.split(r"[，,]", match.group("rest")) if part.strip()]
            title = ""
            items: list[dict[str, Any]] = []
            notes: list[str] = []
            for index, part in enumerate(parts):
                item_match = re.match(r"^(?P<name>[^\d]+?)\s*(?P<qty>\d+)\s*$", part)
                if item_match:
                    qty = int(item_match.group("qty"))
                    name = item_match.group("name").strip()
                    if name in _NON_COLLECT_NAMES:
                        continue
                    if qty > 0:
                        items.append({"name": name, "qty": qty})
                        continue
                if index == 0 and not title:
                    title = part
                else:
                    notes.append(part)
            summary_records.append(
                {
                    "date": date,
                    "title": title or "收尾路线汇总",
                    "items": items,
                    "notes": notes,
                }
            )
            continue
        match = _GAIN_LINE_RE.search(line)
        if match:
            qty = int(match.group("qty"))
            name = match.group("name").strip()
            if qty > 0 and name not in _NON_COLLECT_NAMES:
                gain_records.append(
                    {
                        "date": file_date,
                        "title": "路线获取",
                        "items": [{"name": name, "qty": qty}],
                        "notes": [],
                    }
                )

    # 已有收尾汇总通知时，单条「获取」行是同一批收益的拆分，跳过以避免重复计数
    has_summary_items = any(record["items"] for record in summary_records)
    records = summary_records + ([] if has_summary_items else gain_records)

    notes_by_title: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _ONEDRAGON_SUMMARY_RE.search(line)
        if match:
            body = match.group("body").strip().strip('"“”')
            clauses = [part.strip() for part in re.split(r"[；;]", body) if part.strip()]
            notes_by_title.append(
                {
                    "date": file_date,
                    "title": "一条龙结束汇总",
                    "items": [],
                    "notes": clauses or [body],
                }
            )
            continue
        match = _NOTIFY_SUMMARY_RE.search(line)
        if match and "一条龙" not in line:
            body = match.group("body").strip()
            if body:
                notes_by_title.append(
                    {"date": file_date, "title": "汇总通知", "items": [], "notes": [body]}
                )
    if pickups:
        # 每个文件按材料名汇总当天的拾取次数，数量即日志中的拾取次数。
        records.append(
            {
                "date": file_date,
                "title": "掉落与拾取",
                "items": [
                    {"name": name, "qty": qty}
                    for name, qty in sorted(pickups.items(), key=lambda pair: (-pair[1], pair[0]))
                ],
                "notes": [],
            }
        )
    if rewards:
        # 秘境 / 首领 / 培养计划奖励识别结果：按文件累计每种培养材料数量。
        records.append(
            {
                "date": file_date,
                "title": "培养材料",
                "items": [
                    {"name": name, "qty": qty}
                    for name, qty in sorted(rewards.items(), key=lambda pair: (-pair[1], pair[0]))
                ],
                "notes": [],
            }
        )
    return records + notes_by_title


def _parse_m7a(text: str, file_date: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    steps: list[str] = []
    seen_steps: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        date = _date_from_line(line) or file_date
        if "|" in line:
            match = _M7A_STEP_RE.match(line)
            if match:
                title = match.group("title").strip()
                if (
                    2 <= len(title) <= 30
                    and title not in seen_steps
                    and title not in {"完成", "开始运行"}
                    and "兑换码" not in title
                ):
                    seen_steps.add(title)
                    steps.append(title)
        if any(keyword in line for keyword in ("获得", "奖励", "领取")):
            for match in _GENERIC_GAIN_RE.finditer(line):
                qty = int(match.group("qty"))
                name = match.group("name").strip()
                if qty > 0 and name not in _NON_COLLECT_NAMES:
                    records.append(
                        {
                            "date": date,
                            "title": "奖励记录",
                            "items": [{"name": name, "qty": qty}],
                            "notes": [],
                        }
                    )
    for title in steps:
        records.append(
            {"date": file_date, "title": title, "items": [], "notes": ["日志记录的步骤"]}
        )
    return records


def _parse_maa(text: str, file_date: str) -> list[dict[str, Any]]:
    """解析 MAA 的「关卡 掉落统计」段，仅取括号里的本段增量 (+N)，避免累计数重复。"""
    records: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    in_block = False
    current_date = file_date

    def finish_block() -> None:
        nonlocal items
        if items:
            records.append(
                {
                    "date": current_date,
                    "title": "掉落统计",
                    "items": items,
                    "notes": [],
                }
            )
        items = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _MAA_DROP_HEADER_RE.search(line):
            finish_block()
            in_block = True
            current_date = _date_from_line(line) or file_date
            continue
        if not in_block:
            continue
        if line.startswith("[") or "当前次数" in line:
            finish_block()
            in_block = False
            continue
        match = _MAA_DROP_ITEM_RE.match(line)
        if not match:
            finish_block()
            in_block = False
            continue
        inc = match.group("inc")
        if not inc:
            # 没有 (+N) 的是历史累计未变化项，不计入本段收益。
            continue
        name = match.group("name").strip()
        qty = int(inc)
        if qty > 0 and name and name not in _NON_COLLECT_NAMES:
            items.append({"name": name, "qty": qty})
    finish_block()
    return records


def _parse_m9a(text: str, file_date: str) -> list[dict[str, Any]]:
    """解析 M9A 的「掉落统计」与「材料掉落总结」；有总结时只用总结，避免重复计数。"""
    lines = text.splitlines()
    drop_records: list[dict[str, Any]] = []
    summary_records: list[dict[str, Any]] = []

    def collect_block(header_index: int) -> tuple[list[dict[str, Any]], int]:
        items: list[dict[str, Any]] = []
        index = header_index + 1
        while index < len(lines):
            match = _M9A_HINT_RE.match(lines[index].strip())
            if not match:
                break
            body = match.group("body").strip()
            item_match = _M9A_ITEM_RE.match(body)
            if item_match:
                name = item_match.group("name").strip()
                qty = int(item_match.group("qty"))
                if (
                    qty > 0
                    and name
                    and name not in _NON_COLLECT_NAMES
                    and not re.fullmatch(r"\[[^\]]+\]", name)
                ):
                    items.append({"name": name, "qty": qty})
            index += 1
        return items, index

    index = 0
    while index < len(lines):
        match = _M9A_HINT_RE.match(lines[index].strip())
        if match:
            body = match.group("body").strip()
            if "材料掉落总结" in body:
                items, next_index = collect_block(index)
                if items:
                    summary_records.append(
                        {
                            "date": file_date,
                            "title": "材料掉落总结",
                            "items": items,
                            "notes": [],
                        }
                    )
                index = next_index
                continue
            if "掉落统计" in body:
                items, next_index = collect_block(index)
                if items:
                    drop_records.append(
                        {
                            "date": file_date,
                            "title": "掉落统计",
                            "items": items,
                            "notes": [],
                        }
                    )
                index = next_index
                continue
        index += 1
    return summary_records if summary_records else drop_records


def _parse_maaend(text: str, file_date: str) -> list[dict[str, Any]]:
    """解析 MaaEnd 的「获得以下物品」块，物品行格式为「名称 ×数量」。"""
    records: list[dict[str, Any]] = []
    lines = text.splitlines()
    items: list[dict[str, Any]] = []
    in_block = False
    current_date = file_date

    def finish_block() -> None:
        nonlocal items
        if items:
            records.append(
                {
                    "date": current_date,
                    "title": "获得物品",
                    "items": items,
                    "notes": [],
                }
            )
        items = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if _MAAEND_HEADER_RE.search(line):
            finish_block()
            in_block = True
            current_date = _date_from_line(line) or file_date
            continue
        if not in_block:
            continue
        match = _MAAEND_ITEM_RE.match(line)
        if not match:
            finish_block()
            in_block = False
            continue
        name = match.group("name").strip()
        qty = int(match.group("qty"))
        if qty > 0 and name and name not in _NON_COLLECT_NAMES:
            items.append({"name": name, "qty": qty})
    finish_block()
    return records


def _baah_resource_values(body: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for key in ("credit", "diamond"):
        match = re.search(rf"['\"]{key}['\"]\s*:\s*['\"]([^'\"]+)['\"]", body)
        if not match:
            continue
        try:
            values[key] = int(match.group(1).replace(",", "").strip())
        except ValueError:
            continue
    return values


def _parse_baah(text: str, file_date: str) -> list[dict[str, Any]]:
    """解析 BAAH 进出游戏时的资源 OCR 差值（信用点 / 青辉石）。"""
    records: list[dict[str, Any]] = []
    enter_values: dict[str, int] | None = None
    labels = (("credit", "信用点"), ("diamond", "青辉石"))
    for raw_line in text.splitlines():
        match = _BAAH_RES_RE.search(raw_line.strip())
        if not match:
            continue
        action = match.group(1)
        values = _baah_resource_values(match.group("body"))
        if action == "进入":
            enter_values = values
            continue
        if enter_values is None:
            continue
        items: list[dict[str, Any]] = []
        for key, label in labels:
            if key in values and key in enter_values:
                delta = values[key] - enter_values[key]
                if delta > 0:
                    items.append({"name": label, "qty": delta})
        if items:
            records.append(
                {
                    "date": file_date,
                    "title": "资源变化",
                    "items": items,
                    "notes": [],
                }
            )
        enter_values = None
    return records


def _parse_general(text: str, file_date: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or not any(keyword in line for keyword in _GENERIC_KEYWORDS):
            continue
        date = _date_from_line(line) or file_date
        matched = False
        for match in _GENERIC_GAIN_RE.finditer(line):
            qty = int(match.group("qty"))
            name = match.group("name").strip()
            if qty <= 0 or name in _NON_COLLECT_NAMES:
                continue
            records.append(
                {
                    "date": date,
                    "title": "奖励记录",
                    "items": [{"name": name, "qty": qty}],
                    "notes": [],
                }
            )
            matched = True
        if matched:
            continue
        for match in _GENERIC_TIMES_RE.finditer(line):
            qty = int(match.group("qty"))
            name = match.group("name").strip()
            if qty > 0 and name not in _NON_COLLECT_NAMES:
                records.append(
                    {
                        "date": date,
                        "title": "奖励记录",
                        "items": [{"name": name, "qty": qty}],
                        "notes": [],
                    }
                )
    return records


def parse_log_file(software: str, path: Path, file_date: str) -> list[dict[str, Any]]:
    """读取单个日志文件并返回原始记录（未去重）。"""
    try:
        size = path.stat().st_size
        if size <= 0 or size > MAX_FILE_BYTES:
            return []
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    if software == "bettergi":
        return _parse_bettergi(text, file_date)
    if software == "m7a":
        return _parse_m7a(text, file_date)
    if software == "maa":
        return _parse_maa(text, file_date)
    if software == "maaend":
        return _parse_maaend(text, file_date)
    if software == "m9a":
        return _parse_m9a(text, file_date)
    if software == "baah":
        return _parse_baah(text, file_date)
    return _parse_general(text, file_date)


def _file_date(path: Path) -> str:
    for candidate in (path.name, path.parent.name):
        date = _date_from_filename(candidate)
        if date:
            return date
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    except OSError:
        return datetime.now().strftime("%Y-%m-%d")


def _normalize_file_id(path: Path | str) -> str:
    """规范化日志文件完整路径，用作缓存键 / 去重键 / 记录归属标识。"""
    raw = Path(path)
    try:
        resolved = raw.resolve()
    except (OSError, RuntimeError):
        resolved = Path(os.path.abspath(os.fspath(raw)))
    return os.path.normcase(str(resolved))


def _entry_key(software: str, script: str, file_id: str, record: dict[str, Any], index: int) -> str:
    payload = json.dumps(
        {
            "software": software,
            "script": script,
            "file": file_id,
            "date": record.get("date", ""),
            "title": record.get("title", ""),
            "items": record.get("items", []),
            "notes": record.get("notes", []),
            "n": index,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


# ── 存储与扫描 ───────────────────────────────────────────────────────────────


def _store_path(data_dir: str | os.PathLike[str]) -> Path:
    return Path(data_dir) / STORE_FILE


def _empty_store() -> dict[str, Any]:
    return {
        "schema": STORE_SCHEMA,
        "parserVersion": PARSER_VERSION,
        "scannedAt": "",
        "entries": {},
        "files": {},
        "sources": [],
    }


def load_store(data_dir: str | os.PathLike[str]) -> dict[str, Any]:
    path = _store_path(data_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return _empty_store()
    if not isinstance(raw, dict) or raw.get("schema") != STORE_SCHEMA:
        return _empty_store()
    entries = raw.get("entries")
    files = raw.get("files")
    sources = raw.get("sources")
    return {
        "schema": STORE_SCHEMA,
        "parserVersion": int(raw.get("parserVersion") or 1),
        "scannedAt": str(raw.get("scannedAt") or ""),
        "entries": entries if isinstance(entries, dict) else {},
        "files": files if isinstance(files, dict) else {},
        "sources": sources if isinstance(sources, list) else [],
    }


def _save_store(data_dir: str | os.PathLike[str], store: dict[str, Any]) -> None:
    path = _store_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass


def clear_store(data_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """清空已收集的汇总记录（保留文件缓存以免重复解析未变化日志）。"""
    with _STORE_LOCK:
        store = load_store(data_dir)
        store["entries"] = {}
        store["files"] = {}
        store["sources"] = []
        store["scannedAt"] = ""
        _save_store(data_dir, store)
    return store


def _trim_entries(store: dict[str, Any]) -> None:
    entries: dict[str, Any] = store["entries"]
    if len(entries) <= MAX_ENTRIES:
        return
    ordered = sorted(
        entries.items(),
        key=lambda pair: (str(pair[1].get("date") or ""), str(pair[1].get("collectedAt") or "")),
    )
    for key, _ in ordered[: len(entries) - MAX_ENTRIES]:
        entries.pop(key, None)
        for file_info in store["files"].values():
            keys = file_info.get("keys")
            if isinstance(keys, list) and key in keys:
                keys.remove(key)


def _source_summary(source: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": source.get("name") or "",
        "software": source.get("software") or "general",
        "scriptType": source.get("scriptType") or "",
        "game": source.get("game") or "",
        "configured": bool(source.get("configured")),
        "dirs": list(source.get("dirs") or [])[:4],
    }


def scan_logs(
    data_dir: str | os.PathLike[str],
    days: int = DEFAULT_DAYS,
    sources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """扫描各软件日志并累计到存储；返回最新汇总数据。"""
    days = _clamp_days(days)
    discovered = sources if sources is not None else discover_sources(days)
    now_iso = _now_iso()

    with _STORE_LOCK:
        store = load_store(data_dir)
        entries: dict[str, Any] = store["entries"]
        if store.get("parserVersion") != PARSER_VERSION:
            # 解析规则或记录标识升级：丢弃旧的增量缓存强制重新解析日志。
            # v5 起记录键与 file 字段使用规范化完整路径，旧版仅含文件名的键与新键并存会重复计数，
            # 因此升级时一并清空旧记录，由新规则重新生成。
            store["files"] = {}
            store["parserVersion"] = PARSER_VERSION
            entries.clear()
        file_cache: dict[str, Any] = store["files"]
        stale_keys = [
            key
            for key, entry in entries.items()
            if isinstance(entry, dict) and not _entry_in_scope(entry)
        ]
        for key in stale_keys:
            entries.pop(key, None)
            for file_info in file_cache.values():
                keys = file_info.get("keys") if isinstance(file_info, dict) else None
                if isinstance(keys, list) and key in keys:
                    keys.remove(key)
        source_rows: list[dict[str, Any]] = []
        for source in discovered:
            software = str(source.get("software") or "general")
            script = str(source.get("name") or "")
            files = [Path(path) for path in (source.get("files") or [])]
            source_entry_keys: set[str] = set()
            for path in files:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                file_id = _normalize_file_id(path)
                cache_key = file_id
                cached = file_cache.get(cache_key) if isinstance(file_cache.get(cache_key), dict) else {}
                cached_keys = [k for k in (cached.get("keys") or []) if k in entries]
                if (
                    cached
                    and cached.get("mtime") == stat.st_mtime
                    and cached.get("size") == stat.st_size
                    and len(cached_keys) == len(cached.get("keys") or [])
                ):
                    source_entry_keys.update(cached_keys)
                    continue
                raw_records = parse_log_file(software, path, _file_date(path))
                seen: dict[str, int] = {}
                new_keys: list[str] = []
                for record in raw_records:
                    signature = _entry_key(software, script, file_id, record, 0)
                    occurrence = seen.get(signature, 0) + 1
                    seen[signature] = occurrence
                    key = _entry_key(software, script, file_id, record, occurrence)
                    new_keys.append(key)
                    existing = entries.get(key)
                    if existing is not None:
                        continue
                    entries[key] = {
                        "key": key,
                        "software": software,
                        "script": script,
                        "scriptType": source.get("scriptType") or "",
                        "date": record.get("date") or "",
                        "title": record.get("title") or "",
                        "items": record.get("items") or [],
                        "notes": record.get("notes") or [],
                        "file": file_id,
                        "collectedAt": now_iso,
                    }
                # 同一文件重新解析后，移除已经不存在于该文件的旧记录（例如日志被截断）
                old_keys = cached.get("keys") if isinstance(cached.get("keys"), list) else []
                new_key_set = set(new_keys)
                for old_key in old_keys:
                    if old_key not in new_key_set and entries.get(old_key, {}).get("file") == file_id:
                        entries.pop(old_key, None)
                file_cache[cache_key] = {
                    "mtime": stat.st_mtime,
                    "size": stat.st_size,
                    "keys": new_keys,
                    "scannedAt": now_iso,
                }
                source_entry_keys.update(new_keys)

            row = _source_summary(source)
            row["files"] = len(files)
            row["entries"] = len(source_entry_keys)
            row["found"] = bool(files)
            source_rows.append(row)

        _trim_entries(store)
        store["scannedAt"] = now_iso
        store["sources"] = source_rows
        _save_store(data_dir, store)
    # 预取当前窗口内材料的图标（失败不阻塞，页面先用文字占位）
    try:
        from . import item_icons

        window_entries = entries_in_window(store, days)
        names: list[tuple[str, str]] = []
        for entry in window_entries:
            software = str(entry.get("software") or "").strip()
            script = str(entry.get("script") or "").strip()
            hint = f"{software} {script}".strip()
            for item in entry.get("items") or []:
                if not isinstance(item, dict):
                    continue
                item_name = str(item.get("name") or "").strip()
                if item_name:
                    names.append((item_name, hint))
        item_icons.prefetch_icons(data_dir, names)
    except Exception:
        pass
    return build_payload(store, days=days, data_dir=data_dir)


def _aggregate_materials(entries: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    totals: dict[str, dict[str, Any]] = {}
    for entry in entries:
        script = str(entry.get("script") or "")
        software = str(entry.get("software") or "").strip()
        date = str(entry.get("date") or "")
        for item in entry.get("items") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            try:
                qty = int(item.get("qty") or 0)
            except (TypeError, ValueError):
                qty = 0
            if not name or qty <= 0 or name in _NON_COLLECT_NAMES:
                continue
            material = totals.get(name)
            if material is None:
                material = {
                    "name": name,
                    "qty": 0,
                    "count": 0,
                    "scripts": {},
                    "software": set(),
                    "lastDate": "",
                }
                totals[name] = material
            material["qty"] += qty
            material["count"] += 1
            if script:
                material["scripts"][script] = material["scripts"].get(script, 0) + qty
            if software:
                material["software"].add(software)
            if date and date > material["lastDate"]:
                material["lastDate"] = date
    materials = sorted(totals.values(), key=lambda item: (-item["qty"], item["name"]))
    for material in materials:
        material["scripts"] = sorted(material["scripts"].keys())
        material["software"] = sorted(material.get("software") or [])
    return materials


def _material_icon(
    data_dir: str | os.PathLike[str] | None,
    resolver: Any,
    material: dict[str, Any],
) -> str:
    if data_dir is None or resolver is None:
        return ""
    icon_hint = " ".join(
        [
            *(material.get("software") or []),
            *(material.get("scripts") or []),
        ]
    )
    return resolver.icon_data_uri(data_dir, material["name"], wiki=icon_hint)


def _material_groups(
    entries: Iterable[dict[str, Any]],
    data_dir: str | os.PathLike[str] | None = None,
    resolver: Any = None,
) -> list[dict[str, Any]]:
    """按游戏 / 软件分组聚合材料，避免不同游戏同名材料被混在一起。"""
    grouped_entries: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        software = str(entry.get("software") or "other").strip().lower() or "other"
        grouped_entries.setdefault(software, []).append(entry)

    groups: list[dict[str, Any]] = []
    for software, group_entries in grouped_entries.items():
        materials = _aggregate_materials(group_entries)
        if not materials:
            continue
        public_materials: list[dict[str, Any]] = []
        for material in materials:
            row = dict(material)
            row["icon"] = _material_icon(data_dir, resolver, row)
            public_materials.append(row)
        scripts: list[str] = []
        for entry in group_entries:
            script = str(entry.get("script") or "").strip()
            if script and script not in scripts:
                scripts.append(script)
        groups.append(
            {
                "software": software,
                "game": _software_game_label(software, group_entries),
                "scripts": scripts,
                "entries": len(group_entries),
                "materialCount": len(public_materials),
                "qty": sum(int(item.get("qty") or 0) for item in public_materials),
                "materials": public_materials,
            }
        )
    return groups


def build_payload(
    store: dict[str, Any],
    *,
    days: int = DEFAULT_DAYS,
    enabled: bool = True,
    auto_after_task: bool = True,
    attach_to_notification: bool = False,
    data_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    days = _clamp_days(days)
    entries = entries_in_window(store, days)
    materials = _aggregate_materials(entries)
    public_materials: list[dict[str, Any]] = []
    resolver = None
    if data_dir is not None:
        try:
            from . import item_icons as resolver  # type: ignore[no-redef]
        except Exception:
            resolver = None
    for material in materials[:PUBLIC_MATERIAL_LIMIT]:
        row = dict(material)
        row["icon"] = _material_icon(data_dir, resolver, row)
        public_materials.append(row)
    public_material_groups = _material_groups(entries, data_dir, resolver)
    sources = store.get("sources")
    if not isinstance(sources, list):
        sources = []
    return {
        "enabled": bool(enabled),
        "autoAfterTask": bool(auto_after_task),
        "attachToNotification": bool(attach_to_notification),
        "days": days,
        "windowStart": _window_start_date(days),
        "windowEnd": _window_end_date(),
        "lastScanAt": str(store.get("scannedAt") or ""),
        "totals": {
            "entries": len(entries),
            "materials": len(materials),
            "qty": sum(int(item.get("qty") or 0) for item in materials),
        },
        "sources": sources[:PUBLIC_SOURCE_LIMIT],
        "materials": public_materials,
        "materialGroups": public_material_groups,
        "entries": entries[:PUBLIC_ENTRY_LIMIT],
    }


def _software_game_label(software: str, entries: Iterable[dict[str, Any]] = ()) -> str:
    """软件来源对应的游戏名（用于通知汇总图标题）。"""
    labels = {
        "bettergi": "原神",
        "m7a": "崩坏：星穹铁道",
        "maa": "明日方舟",
        "maaend": "明日方舟：终末地",
        "m9a": "重返未来：1999",
        "baah": "蔚蓝档案",
        "mss": "星塔旅人",
        "aalc": "边狱巴士",
        "maafgo": "FGO",
    }
    key = str(software or "").strip().lower()
    if key in labels:
        return labels[key]
    for entry in entries:
        script = str(entry.get("script") or "").strip()
        if script:
            return script
    return key or "其他游戏"


def group_entries_by_game(
    store: dict[str, Any], days: int
) -> dict[str, dict[str, Any]]:
    """按游戏 / 软件分组聚合当前时间窗口内的材料（供通知汇总图使用）。"""
    groups: dict[str, dict[str, Any]] = {}
    for entry in entries_in_window(store, days):
        software = str(entry.get("software") or "other").lower()
        group = groups.setdefault(
            software,
            {"software": software, "game": "", "entries": [], "materials": []},
        )
        group["entries"].append(entry)
        if not group["game"]:
            group["game"] = _software_game_label(software, [entry])
    for group in groups.values():
        group["materials"] = _aggregate_materials(group["entries"])
    return groups