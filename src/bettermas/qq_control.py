"""QQ 官方机器人控制。

AUTO-MAS 的通知渠道 ``openclaw_qq`` 已经维护了官方 QQ 机器人网关（扫码绑定、
令牌刷新、私聊 / 群聊事件接入）。本模块不再新建第二条网关连接，而是在宿主
已绑定的机器人实例上挂一层指令分发：

- 仅私聊（C2C）且发送者为 QQ 机器人绑定管理员（``OpenClawQQTargetOpenId``）；
- 基础查询始终可用（状态 / 任务 / 队列 / 托管 / 插件 / 日志 / 查询帮助）；
- 任务启停、插件管理、高危操作由三个权限开关控制，默认关闭；未开启时指令
  会被拒绝且不会出现在 QQ 指令面板中；
- 其它无关指令原样交回宿主；总开关默认关闭，启用后会接管本模块支持的同名
  私聊指令（如 /重试、/启动队列、/帮助），关闭总开关即恢复宿主原生指令。

挂接通过包装宿主 ``OpenClawQQSender._handle_command`` 实例方法完成：插件停用
或重载时恢复原方法。宿主的 QQ 通知渠道不存在或接口变化时自动降级，并在
设置页状态接口中报告原因，不影响插件其它功能。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import io
import json
import logging
import re
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlencode

from .qq_text_image import render_plugin_cards_image, render_qq_text_image

logger = logging.getLogger("bettermas")

HOST_CHANNEL_KEY = "openclaw_qq"
TEXT_CHUNK_LIMIT = 1500
MAX_REPLY_CHUNKS = 4
COMMAND_MAX_AGE_SECONDS = 300
COMMAND_FUTURE_TOLERANCE_SECONDS = 30
POLL_INTERVAL_SECONDS = 5.0
PANEL_API_BASE = "https://api.bot.qq.com"
PANEL_REMARK = "bettermas-qq-readonly"
PANEL_REQUEST_TIMEOUT_SECONDS = 10.0
PANEL_RETRY_SECONDS = 60.0
PANEL_RATE_LIMIT_RETRY_SECONDS = 120.0
FIRST_HELP_RETRY_SECONDS = 60.0
FIRST_HELP_STATE_FILENAME = "qq_help_sent.json"
PANEL_TARGET_CHUNK_LIMIT = 20
MEDIA_API_BASE = "https://api.sgroup.qq.com"
MEDIA_UPLOAD_TIMEOUT_SECONDS = 60.0
MEDIA_MAX_BYTES = 30 * 1024 * 1024
RECORD_DEFAULT_SECONDS = 5.0
RECORD_MIN_SECONDS = 1.0
RECORD_MAX_SECONDS = 30.0
QQ_LOG_DIRECT_MAX_BYTES = 3_500_000
QQ_MEDIA_FILE_MAX_BYTES = 5 * 1024 * 1024
STOP_TASK_TIMEOUT_SECONDS = 15.0
STOP_ALL_TIMEOUT_SECONDS = 20.0
REPLY_SEQ_CACHE_LIMIT = 512
QQ_IMAGE_QUERY_TITLES = {
    "status": "运行状态",
    "tasks": "任务列表",
    "queues": "调度队列",
    "scripts": "托管配置",
    "plugins": "插件列表",
    "help": "查询帮助",
}
QQ_IMAGE_QUERY_MIN_CHARS = 100
QQ_IMAGE_QUERY_MIN_LINES = 5
QQ_ACTION_IMAGE_TITLES = {
    "retry_script": "重试托管",
    "start_queue": "启动队列",
    "stop_task": "停止任务",
    "stop_all": "停止全部任务",
    "enable_plugin": "插件管理",
    "disable_plugin": "插件管理",
    "reload_plugin": "插件管理",
    "uninstall_plugin": "插件管理",
}
QQ_CHOICE_TTL_SECONDS = 300.0
QQ_CHOICE_LIMIT = 12

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_MENTION_RE = re.compile(r"^\s*<@!?[^>]+>\s*")
_CHOICE_REPLY_RE = re.compile(r"^\s*/?\s*(?:#\s*|序号\s*)?(\d{1,3})\s*[.。、]?\s*$")
_COMMAND_PREFIXES = frozenset({"q", "qq", "查", "查询", "query"})
_HOST_STATE_LABELS = {
    "connected": "已连接",
    "connecting": "连接中",
    "reconnecting": "重连中",
    "disconnected": "未连接",
}
_TASK_MODE_LABELS = {
    "AutoProxy": "自动代理",
    "ScriptConfig": "托管配置",
    "ScriptView": "脚本查看",
}
_TASK_TRIGGER_LABELS = {
    "manual": "手动",
    "startup": "开机启动",
    "timed": "定时",
    "cycle": "循环",
}
_TASK_STATUS_LABELS = {
    "pending": "等待中",
    "running": "运行中",
    "stopping": "正在停止",
    "success": "成功",
    "error": "失败",
    "cancelled": "已取消",
}
_OUTCOME_LABELS = {
    "success": "成功",
    "error": "失败",
    "cancelled": "已取消",
}
_CMD_DESC = {
    "status": "查看 AUTO-MAS 运行状态与任务概览",
    "tasks": "查看运行中与最近结束的任务",
    "queues": "查看调度队列与下次触发时间",
    "scripts": "查看托管配置与最近运行结果",
    "plugins": "查看插件启用状态",
    "logs": "发送日志文件（可带日期/脚本名）",
    "help": "查看全部只读查询指令",
}


@dataclass(frozen=True)
class QQQueryCommand:
    """一条只读查询指令的展示信息；真正解析以 ``tokens`` 为准。"""

    key: str
    command: str
    aliases: str
    description: str
    tokens: tuple[str, ...]


QQ_QUERY_COMMANDS: tuple[QQQueryCommand, ...] = (
    QQQueryCommand(
        key="status",
        command="/状态",
        aliases="状态 / status / state",
        description=_CMD_DESC["status"],
        tokens=("状态", "status", "state", "查状态", "查询状态"),
    ),
    QQQueryCommand(
        key="tasks",
        command="/任务",
        aliases="任务 / tasks / task",
        description=_CMD_DESC["tasks"],
        tokens=(
            "任务",
            "tasks",
            "task",
            "tasklist",
            "task_list",
            "list_tasks",
            "查任务",
            "查询任务",
        ),
    ),
    QQQueryCommand(
        key="queues",
        command="/队列",
        aliases="队列 / queues / queue",
        description=_CMD_DESC["queues"],
        tokens=(
            "队列",
            "queues",
            "queue",
            "queuelist",
            "queue_list",
            "list_queues",
            "查队列",
            "查询队列",
        ),
    ),
    QQQueryCommand(
        key="scripts",
        command="/托管",
        aliases="托管 / scripts / script",
        description=_CMD_DESC["scripts"],
        tokens=(
            "托管",
            "scripts",
            "script",
            "scriptlist",
            "script_list",
            "list_scripts",
            "查托管",
            "查询托管",
        ),
    ),
    QQQueryCommand(
        key="plugins",
        command="/插件",
        aliases="插件 / plugins / plugin",
        description=_CMD_DESC["plugins"],
        tokens=(
            "插件",
            "plugins",
            "plugin",
            "pluginlist",
            "plugin_list",
            "list_plugins",
            "查插件",
            "查询插件",
        ),
    ),
    QQQueryCommand(
        key="logs",
        command="/日志",
        aliases="日志 / logs / log",
        description=_CMD_DESC["logs"],
        tokens=("日志", "logs", "log", "logfile", "查日志", "查询日志"),
    ),
    QQQueryCommand(
        key="help",
        command="/查询帮助",
        aliases="查询帮助 / 帮助 / help / ?",
        description=_CMD_DESC["help"],
        tokens=(
            "查询帮助",
            "帮助",
            "help",
            "qhelp",
            "qq帮助",
            "帮助查询",
            "commands",
            "usage",
            "?",
        ),
    ),
)

# QQ 指令面板元素名称最多 14 字符、描述最多 30 字符（约 15 个汉字）。
_PANEL_CMD_DESC = {
    "status": "查看运行状态与任务概览",
    "tasks": "查看运行中与最近任务",
    "queues": "查看调度队列",
    "scripts": "查看托管脚本",
    "plugins": "查看插件启用状态",
    "logs": "发送日志文件（日期/脚本）",
    "help": "查看全部查询指令",
}
QQ_PANEL_ITEMS: tuple[dict[str, str], ...] = tuple(
    {
        "type": "command",
        "name": command.command.lstrip("/"),
        "desc": _PANEL_CMD_DESC[command.key],
    }
    for command in QQ_QUERY_COMMANDS
)

QQ_CAPABILITY_KEYS = ("taskControl", "pluginManage", "highRisk")
QQ_CAPABILITY_LABELS = {
    "taskControl": "任务启停",
    "pluginManage": "插件管理",
    "highRisk": "高危操作",
}
QQ_PANEL_ITEM_LIMIT = 20


@dataclass(frozen=True)
class QQActionCommand:
    """一条受权限开关控制的快捷指令。"""

    key: str
    category: str
    command: str
    aliases: str
    description: str
    usage: str
    tokens: tuple[str, ...]
    panel_name: str
    panel_description: str


@dataclass(frozen=True)
class QQMediaPayload:
    """QQ 富媒体回复内容，支持截屏图片、录制视频、文本图片与日志文件。"""

    kind: str
    data: bytes
    summary: str
    width: int = 0
    height: int = 0
    duration: float = 0.0
    filename: str = ""


QQ_ACTION_COMMANDS: tuple[QQActionCommand, ...] = (
    QQActionCommand(
        key="retry_script",
        category="taskControl",
        command="/重试托管",
        aliases="重试 / retry / rerun / 重试托管",
        description="重试指定托管脚本",
        usage="重试托管 <托管完整名称>",
        tokens=(
            "重试",
            "retry",
            "retry_script",
            "retryscript",
            "retry-script",
            "rerun",
            "重试托管",
            "重试脚本",
        ),
        panel_name="重试托管",
        panel_description="重试指定托管脚本",
    ),
    QQActionCommand(
        key="start_queue",
        category="taskControl",
        command="/启动队列",
        aliases="启动队列 / start / start_queue",
        description="启动一次指定调度队列",
        usage="启动队列 <队列完整名称>",
        tokens=("启动队列", "start", "start_queue", "startqueue", "start-queue"),
        panel_name="启动队列",
        panel_description="启动一次指定队列",
    ),
    QQActionCommand(
        key="stop_task",
        category="taskControl",
        command="/停止任务",
        aliases="停止任务 / 停止 / stop / stop_task",
        description="停止指定或当前运行任务",
        usage="停止任务 [任务名]",
        tokens=(
            "停止任务",
            "停止",
            "终止任务",
            "stop",
            "stop_task",
            "stoptask",
            "stop-task",
        ),
        panel_name="停止任务",
        panel_description="停止正在运行的任务",
    ),
    QQActionCommand(
        key="enable_plugin",
        category="pluginManage",
        command="/启用插件",
        aliases="启用插件 / 开启插件 / enable / enable_plugin",
        description="启用指定插件",
        usage="启用插件 <插件名称>",
        tokens=(
            "启用插件",
            "开启插件",
            "enable",
            "enable_plugin",
            "enableplugin",
            "enable-plugin",
            "plugin_enable",
        ),
        panel_name="启用插件",
        panel_description="启用指定插件",
    ),
    QQActionCommand(
        key="disable_plugin",
        category="pluginManage",
        command="/禁用插件",
        aliases="禁用插件 / 停用插件 / 关闭插件 / disable",
        description="禁用指定插件",
        usage="禁用插件 <插件名称>",
        tokens=(
            "禁用插件",
            "停用插件",
            "关闭插件",
            "disable",
            "disable_plugin",
            "disableplugin",
            "disable-plugin",
            "plugin_disable",
        ),
        panel_name="禁用插件",
        panel_description="禁用指定插件",
    ),
    QQActionCommand(
        key="reload_plugin",
        category="pluginManage",
        command="/重载插件",
        aliases="重载插件 / 重新加载插件 / reload",
        description="重载指定插件",
        usage="重载插件 <插件名称>",
        tokens=(
            "重载插件",
            "重新加载插件",
            "reload",
            "reload_plugin",
            "reloadplugin",
            "reload-plugin",
            "plugin_reload",
        ),
        panel_name="重载插件",
        panel_description="重载指定插件",
    ),
    QQActionCommand(
        key="stop_all",
        category="highRisk",
        command="/停止全部任务",
        aliases="停止全部任务 / 停止全部 / stopall / stop_all",
        description="停止全部正在运行的任务（高危）",
        usage="停止全部任务",
        tokens=(
            "停止全部任务",
            "停止全部",
            "stopall",
            "stop_all",
            "stop-all",
            "stop_all_tasks",
        ),
        panel_name="停止全部任务",
        panel_description="停止全部运行任务",
    ),
    QQActionCommand(
        key="uninstall_plugin",
        category="highRisk",
        command="/卸载插件",
        aliases="卸载插件 / 删除插件 / uninstall",
        description="卸载指定插件（高危）",
        usage="卸载插件 <插件名称>",
        tokens=(
            "卸载插件",
            "删除插件",
            "uninstall",
            "uninstall_plugin",
            "uninstallplugin",
            "uninstall-plugin",
            "plugin_uninstall",
        ),
        panel_name="卸载插件",
        panel_description="卸载指定插件（高危）",
    ),
    QQActionCommand(
        key="screenshot",
        category="basic",
        command="/截屏",
        aliases="截屏 / 截图 / screenshot",
        description="截取当前屏幕并发送图片",
        usage="截屏",
        tokens=("截屏", "截图", "screenshot", "screencap", "capture", "截个屏"),
        panel_name="截屏",
        panel_description="截取当前屏幕画面",
    ),
    QQActionCommand(
        key="record_screen",
        category="basic",
        command="/录屏",
        aliases="录屏 / 录制屏幕 / record / screenrecord",
        description="录制一段屏幕视频并发送",
        usage="录屏 [秒数，默认 5 秒]",
        tokens=(
            "录屏",
            "录制屏幕",
            "屏幕录制",
            "screenrecord",
            "record_screen",
            "recordscreen",
            "record-screen",
            "screen_record",
            "record",
        ),
        panel_name="录屏",
        panel_description="录制屏幕视频（默认5秒）",
    ),
)
QQ_ACTION_SPECS: dict[str, QQActionCommand] = {
    command.key: command for command in QQ_ACTION_COMMANDS
}
# 常见英文双词写法，如 enable plugin BetterMas / stop task 日常。
_ACTION_PHRASES: tuple[tuple[str, str], ...] = (
    ("enable plugin", "enable_plugin"),
    ("plugins enable", "enable_plugin"),
    ("plugin enable", "enable_plugin"),
    ("disable plugin", "disable_plugin"),
    ("plugins disable", "disable_plugin"),
    ("plugin disable", "disable_plugin"),
    ("reload plugin", "reload_plugin"),
    ("plugins reload", "reload_plugin"),
    ("plugin reload", "reload_plugin"),
    ("uninstall plugin", "uninstall_plugin"),
    ("plugins uninstall", "uninstall_plugin"),
    ("plugin uninstall", "uninstall_plugin"),
    ("remove plugin", "uninstall_plugin"),
    ("stop task", "stop_task"),
    ("stop all tasks", "stop_all"),
    ("stop all", "stop_all"),
    ("start queue", "start_queue"),
    ("retry script", "retry_script"),
    ("record screen", "record_screen"),
    ("screen record", "record_screen"),
)

_TOKEN_MAP: dict[str, str] = {}
for _command in QQ_QUERY_COMMANDS:
    for _token in _command.tokens:
        _TOKEN_MAP[_token.casefold()] = _command.key

_ACTION_TOKEN_MAP: dict[str, str] = {}
for _action in QQ_ACTION_COMMANDS:
    for _token in _action.tokens:
        _ACTION_TOKEN_MAP[_token.casefold()] = _action.key


def parse_qq_query_command(content: str) -> str | None:
    """解析 QQ 消息正文中的只读查询指令，非本功能指令返回 ``None``。

    支持 ``/状态``、``状态``、``/status``、``查询 状态``、``query status``
    等写法；``/插件 enable X`` 这类插件管理写法交回动作指令解析。
    """

    text = str(content or "").strip()
    if not text:
        return None
    text = _MENTION_RE.sub("", text).strip()
    text = text.lstrip("/").strip()
    if not text:
        return None
    parts = text.split()
    if not parts:
        return None
    first = parts[0].casefold()
    if first in {"plugin", "plugins"} and len(parts) > 1:
        if parts[1].casefold() in {"enable", "disable", "reload", "uninstall"}:
            return None
    if first in _COMMAND_PREFIXES:
        if len(parts) == 1:
            return "help" if first in {"q", "qq", "查询", "query"} else None
        return _TOKEN_MAP.get(parts[1].casefold())
    return _TOKEN_MAP.get(first)


def parse_qq_log_argument(content: str) -> str:
    """提取 ``/日志`` 指令后的参数（日期或脚本名称），其他指令返回空字符串。"""

    text = str(content or "").strip()
    if not text:
        return ""
    text = _MENTION_RE.sub("", text).strip()
    text = text.lstrip("/").strip()
    if not text:
        return ""
    parts = text.split(maxsplit=1)
    if not parts:
        return ""
    first = parts[0].casefold()
    if first in _COMMAND_PREFIXES:
        if len(parts) < 2:
            return ""
        rest = parts[1].strip().split(maxsplit=1)
        if not rest:
            return ""
        token = rest[0].casefold()
        argument = rest[1].strip() if len(rest) == 2 else ""
    else:
        token = first
        argument = parts[1].strip() if len(parts) == 2 else ""
    return argument if _TOKEN_MAP.get(token) == "logs" else ""


def should_render_query_image(key: str, text: str) -> bool:
    """判断查询结果是否信息量较多，适合转为图片发送。"""

    if key not in QQ_IMAGE_QUERY_TITLES:
        return False
    stripped = str(text or "").strip()
    if not stripped:
        return False
    lines = [line for line in stripped.splitlines() if line.strip()]
    return (
        len(stripped) >= QQ_IMAGE_QUERY_MIN_CHARS
        or len(lines) >= QQ_IMAGE_QUERY_MIN_LINES
    )


def should_render_action_image(text: str) -> bool:
    """操作指令返回的长文本（如 list 列表或较长帮助）同样转为图片。"""

    stripped = str(text or "").strip()
    if not stripped:
        return False
    lines = [line for line in stripped.splitlines() if line.strip()]
    return (
        len(stripped) >= QQ_IMAGE_QUERY_MIN_CHARS
        or len(lines) >= QQ_IMAGE_QUERY_MIN_LINES
    )


def parse_qq_action_command(content: str) -> tuple[str, str, bool] | None:
    """解析受权限开关控制的操作指令，返回 ``(key, argument, passthrough)``。

    为兼容历史调用保留第三个返回值，但重试 / 启动队列现在统一由 BetterMas
    校验参数与候选列表，不再直接透传给宿主原生处理器。
    """

    text = str(content or "").strip()
    if not text:
        return None
    text = _MENTION_RE.sub("", text).strip()
    text = text.lstrip("/").strip()
    if not text:
        return None
    for phrase, key in _ACTION_PHRASES:
        pattern = r"^" + r"\s+".join(re.escape(part) for part in phrase.split())
        match = re.match(pattern + r"(?:\s+(.*))?$", text, flags=re.IGNORECASE)
        if match:
            argument = (match.group(1) or "").strip()
            if argument.startswith("-- "):
                head = argument[2:].split(maxsplit=1)[0].casefold()
                if head in {"帮助", "help", "list", "列表", "--"}:
                    argument = argument[2:].strip()
            return key, argument, False
    parts = text.split(maxsplit=1)
    if not parts:
        return None
    key = _ACTION_TOKEN_MAP.get(parts[0].casefold())
    if key is None:
        return None
    argument = parts[1].strip() if len(parts) == 2 else ""
    if argument.startswith("-- "):
        head = argument[2:].split(maxsplit=1)[0].casefold()
        if head in {"帮助", "help", "list", "列表", "--"}:
            argument = argument[2:].strip()
    return key, argument, False


def parse_qq_choice_reply(content: str) -> int | None:
    """解析用户对候选列表的序号回复（支持 ``1``、``#1``、``1.``、``序号1``）。"""

    match = _CHOICE_REPLY_RE.match(str(content or ""))
    if not match:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


def _rank_choice_candidates(
    candidates: list[dict[str, str]], query: str
) -> list[dict[str, str]]:
    """把与输入最接近的候选排在前面，其余候选保留在后面。"""

    raw = str(query or "").strip().casefold()
    if not raw or not candidates:
        return list(candidates)

    def _norm(value: str) -> str:
        return re.sub(r"[\s_\-]+", "", str(value or "").casefold())

    normalized_query = _norm(raw)
    matched: list[tuple[int, int, dict[str, str]]] = []
    rest: list[dict[str, str]] = []
    for index, candidate in enumerate(candidates):
        values = [
            str(candidate.get("value", "")),
            str(candidate.get("label", "")),
        ]
        folded = [value.casefold() for value in values if value]
        normalized = [_norm(value) for value in values if value]
        if any(value == raw for value in folded):
            rank = 0
        elif any(value.startswith(raw) for value in folded) or (
            normalized_query
            and any(value.startswith(normalized_query) for value in normalized)
        ):
            rank = 1
        elif any(raw in value for value in folded) or (
            normalized_query
            and any(normalized_query in value for value in normalized)
        ):
            rank = 2
        else:
            rest.append(candidate)
            continue
        matched.append((rank, index, candidate))
    matched.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in matched] + rest


def build_qq_panel_items(
    capabilities: dict[str, bool] | None = None,
) -> list[dict[str, str]]:
    """按当前已开启的权限生成 QQ 指令面板元素，基础查询始终包含。"""

    caps = capabilities or {}
    items = [dict(item) for item in QQ_PANEL_ITEMS]

    def _append(action: QQActionCommand) -> None:
        items.append(
            {
                "type": "command",
                "name": action.panel_name,
                "desc": action.panel_description,
            }
        )

    for action in QQ_ACTION_COMMANDS:
        if action.category == "basic":
            _append(action)
    for action in QQ_ACTION_COMMANDS:
        if action.category != "basic" and bool(caps.get(action.category, False)):
            _append(action)
    return items[:QQ_PANEL_ITEM_LIMIT]


def qq_help_text() -> str:
    """生成 QQ 私聊中的指令帮助。"""

    lines = ["AUTO-MAS QQ 机器人（BetterMas）", "", "基础查询（始终可用）："]
    for command in QQ_QUERY_COMMANDS:
        lines.append(f"{command.command}（{command.aliases}）：{command.description}")
    lines.extend(
        [
            "",
            "屏幕工具（始终可用）：",
            "/截屏：截取当前屏幕并发送图片",
            "/录屏（录屏 / screenrecord）：录制屏幕视频并发送，默认 5 秒，可指定 1-30 秒，如 /录屏 10",
            "",
            "参数填写示例：",
            "/日志：当天应用日志；/日志 2026-12-28：指定日期应用日志",
            "/日志 BetterGI：指定脚本当天日志；/日志 BetterGI 2026-12-28：指定脚本的指定日期日志",
            "查看参数说明可发送 /日志 帮助；启停/插件指令在指令后空一格填写完整名称，如 /启用插件 BetterMas；",
            "漏写或写错名称时会返回带序号的候选列表，直接回复数字序号即可选择（5 分钟内有效）。",
            "",
            "说明：只读查询与截屏/录屏为基础功能，始终可用，仅绑定管理员私聊可以触发。",
            "任务启停、插件管理、高危操作指令默认关闭，需在 AUTO-MAS 的 BetterMas 设置页开启对应权限开关后才会出现在指令面板并生效。",
            "支持中英文指令，如 /状态 /status、/任务 /tasks、/插件 /plugins、/日志 /log、/帮助 /help；",
            "也可使用：查询 状态、query tasks、q help；私聊指令面板中可直接点击发送。",
        ]
    )
    return "\n".join(lines)


def split_qq_text(text: str, limit: int = TEXT_CHUNK_LIMIT) -> list[str]:
    """按行切分长回复，保证每段不超过 QQ 文本块限制。"""

    text = str(text or "").strip()
    if not text:
        return []
    chunks: list[str] = []
    current = ""
    for line in text.splitlines():
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [text]


def _mask_id(value: Any, head: int = 4, tail: int = 4) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= head + tail:
        return "*" * len(text)
    return f"{text[:head]}…{text[-tail:]}"


def _panel_not_found_error(exc: BaseException) -> bool:
    text = str(exc)
    return "40030006" in text or "指令面板不存在" in text


def _panel_token_error(exc: BaseException) -> bool:
    text = str(exc)
    lowered = text.lower()
    return "401" in text or "token" in lowered or "令牌" in text


def _panel_retry_delay(exc: BaseException) -> float:
    text = str(exc)
    if (
        "40030009" in text
        or "429" in text
        or "rate" in text.lower()
        or "频繁" in text
        or "限流" in text
    ):
        return PANEL_RATE_LIMIT_RETRY_SECONDS
    return PANEL_RETRY_SECONDS


def _panel_chunks(values: list[str], size: int = PANEL_TARGET_CHUNK_LIMIT) -> list[list[str]]:
    return [values[index : index + size] for index in range(0, len(values), size)]


def _enum_text(value: Any) -> str:
    raw = getattr(value, "value", value)
    return str(raw or "")


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _collection_items(collection: Any) -> list[Any]:
    """把 ConfigCollection / 字典 / 列表统一转换为值列表。"""

    if collection is None:
        return []
    items = getattr(collection, "items", None)
    if callable(items):
        try:
            return [value for _key, value in items()]
        except Exception:  # noqa: BLE001 - 非集合对象退回迭代
            pass
    values = getattr(collection, "values", None)
    if callable(values):
        try:
            return list(values())
        except Exception:  # noqa: BLE001
            pass
    try:
        return list(collection)
    except Exception:  # noqa: BLE001
        return []


def _fmt_dt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        try:
            if value.tzinfo is not None:
                value = value.astimezone()
            return value.strftime("%m-%d %H:%M")
        except Exception:  # noqa: BLE001
            return str(value)
    text = str(value or "").strip()
    return text[:16] if text else ""


def _task_info(task: Any) -> Any:
    info = _attr(task, "info")
    return info


def _task_name(task: Any) -> str:
    info = _task_info(task)
    return str(_attr(info, "name", "") or "").strip()


def _script_entry_name(entry: Any, fallback: str = "") -> str:
    info = getattr(entry, "Info", None) or getattr(entry, "info", None)
    name = str(getattr(info, "Name", "") or getattr(info, "name", "") or "").strip()
    return name or fallback


class AutoMasQQDataProvider:
    """从 AUTO-MAS 宿主读取只读数据并生成私聊回复文本。

    所有宿主访问都放在方法内部按需导入，便于在测试中单独验证指令解析、
    权限与回复逻辑，而不需要启动完整宿主。
    """

    async def reply_for(self, key: str, argument: str = "") -> str | QQMediaPayload:
        if key == "help":
            return qq_help_text()
        if key == "logs":
            return await self._query_logs(argument)
        handler: Callable[[], Any] | None = getattr(self, f"_query_{key}", None)
        if handler is None:
            return qq_help_text()
        result = handler()
        if asyncio.iscoroutine(result):
            return await result
        return result

    @staticmethod
    def _config() -> Any:
        from auto_mas_core import Config

        return Config

    @staticmethod
    def _task_manager() -> Any:
        from auto_mas_core.host.core import TaskManager

        return TaskManager

    # ── 状态 ────────────────────────────────────────────────────────────────

    async def _query_status(self) -> str:
        Config = self._config()
        manager = self._task_manager()
        version = str(getattr(Config, "VERSION", "") or "").strip()
        title = f"AUTO-MAS {version} 运行状态" if version else "AUTO-MAS 运行状态"
        idle = bool(getattr(manager, "idle", True))
        running = int(getattr(manager, "running_count", 0) or 0)
        creating = int(getattr(manager, "creating_count", 0) or 0)
        finishing = int(getattr(manager, "finishing_count", 0) or 0)
        stopping_all = bool(getattr(manager, "stopping_all", False))
        lines = [f"{title}：{'空闲' if idle else '运行中'}"]
        if creating or finishing or stopping_all:
            detail = f"运行中 {running} 个，创建中 {creating} 个，收尾中 {finishing} 个"
            if stopping_all:
                detail += "，正在停止全部任务"
            lines.append(detail)
        elif running:
            lines.append(f"运行中任务：{running} 个")
        running_lines = self._running_task_lines(manager)
        if running_lines:
            lines.append("当前任务：")
            lines.extend(running_lines[:5])
        script_count = len(_collection_items(getattr(Config, "ScriptConfig", None)))
        queue_count = len(_collection_items(getattr(Config, "QueueConfig", None)))
        lines.append(f"已配置托管 {script_count} 个，调度队列 {queue_count} 个。")
        return "\n".join(lines)

    @staticmethod
    def _running_task_lines(manager: Any) -> list[str]:
        lines: list[str] = []
        try:
            task_info = manager.task_info
            values = list(dict(task_info).values()) if task_info is not None else []
        except Exception:  # noqa: BLE001 - 宿主旧版或正在停止
            logger.debug("bettermas: 读取运行任务列表失败", exc_info=True)
            values = []
        for task in values[:8]:
            info = _task_info(task)
            name = str(_attr(info, "name", "") or "未命名任务").strip()
            mode = _TASK_MODE_LABELS.get(
                _enum_text(_attr(info, "mode", "")), _enum_text(_attr(info, "mode", "")) or "未知模式"
            )
            trigger = _TASK_TRIGGER_LABELS.get(
                _enum_text(_attr(info, "trigger", "")),
                _enum_text(_attr(info, "trigger", "")) or "未知触发",
            )
            status = _TASK_STATUS_LABELS.get(
                _enum_text(_attr(info, "status", "")),
                _enum_text(_attr(info, "status", "")) or "未知状态",
            )
            lines.append(f"- {name}（{mode}｜{trigger}｜{status}）")
        return lines

    # ── 任务 ────────────────────────────────────────────────────────────────

    async def _query_tasks(self) -> str:
        manager = self._task_manager()
        lines: list[str] = []
        try:
            running = list(dict(manager.task_info).values())
        except Exception:  # noqa: BLE001
            running = []
        if running:
            lines.append(f"运行中任务（{len(running)}）")
            for index, task in enumerate(running[:8], 1):
                info = _task_info(task)
                name = str(_attr(info, "name", "") or "未命名任务").strip()
                mode = _TASK_MODE_LABELS.get(
                    _enum_text(_attr(info, "mode", "")),
                    _enum_text(_attr(info, "mode", "")) or "未知模式",
                )
                trigger = _TASK_TRIGGER_LABELS.get(
                    _enum_text(_attr(info, "trigger", "")),
                    _enum_text(_attr(info, "trigger", "")) or "未知触发",
                )
                status = _TASK_STATUS_LABELS.get(
                    _enum_text(_attr(info, "status", "")),
                    _enum_text(_attr(info, "status", "")) or "未知状态",
                )
                lines.append(f"{index}. {name}｜{mode}｜{trigger}｜{status}")
                script_parts: list[str] = []
                for script in _collection_items(getattr(task, "scripts", None)):
                    script_info = getattr(script, "info", None)
                    script_name = str(getattr(script_info, "name", "") or "未命名托管").strip()
                    script_status = str(getattr(script_info, "status", "") or "").strip()
                    users = _collection_items(getattr(script, "users", None))
                    user_suffix = f"，{len(users)} 用户" if users else ""
                    script_parts.append(
                        f"{script_name}（{script_status or '状态未知'}{user_suffix}）"
                    )
                if script_parts:
                    lines.append("   " + "；".join(script_parts[:6]))
        else:
            lines.append("当前没有运行中的任务。")

        finished: list[Any] = []
        getter = getattr(manager, "get_finished_snapshot", None)
        if callable(getter):
            try:
                snapshot = getter()
                finished = list(getattr(snapshot, "tasks", None) or [])
            except Exception:  # noqa: BLE001
                logger.debug("bettermas: 读取最近结束任务失败", exc_info=True)
        if finished:
            lines.append("最近结束：")
            for item in reversed(finished[-3:]):
                name = _task_name(getattr(item, "task", None)) or "未命名任务"
                outcome_raw = _enum_text(getattr(item, "outcome", ""))
                outcome = _OUTCOME_LABELS.get(outcome_raw, outcome_raw or "未知结果")
                when = _fmt_dt(getattr(item, "finishedAt", ""))
                result = str(getattr(item, "result", "") or "").strip().replace("\n", " ")
                if len(result) > 60:
                    result = result[:60] + "…"
                row = f"- {name}｜{outcome}"
                if when:
                    row += f"｜{when}"
                if result:
                    row += f"｜{result}"
                lines.append(row)
        else:
            lines.append("最近结束：无记录")
        return "\n".join(lines)

    # ── 队列 ────────────────────────────────────────────────────────────────

    async def _query_queues(self) -> str:
        Config = self._config()
        queues = _collection_items(getattr(Config, "QueueConfig", None))
        if not queues:
            return "尚未配置调度队列。"
        lines = [f"调度队列（{len(queues)}）"]
        for index, queue in enumerate(queues[:12], 1):
            info = getattr(queue, "Info", None)
            name = str(getattr(info, "Name", "") or "未命名队列").strip()
            tags: list[str] = []
            if bool(getattr(info, "CycleEnabled", False)):
                next_run = _fmt_dt(getattr(getattr(queue, "Cycle", None), "NextRunAt", None))
                tags.append(f"循环触发：开（下次 {next_run}）" if next_run else "循环触发：开")
            else:
                tags.append("循环触发：关")
            if bool(getattr(info, "TimeEnabled", False)):
                tags.append("定时触发：开")
            queue_items = getattr(queue, "QueueItem", None)
            try:
                item_count = len(queue_items) if queue_items is not None else 0
            except Exception:  # noqa: BLE001
                item_count = len(_collection_items(queue_items))
            tags.append(f"{item_count} 项")
            lines.append(f"{index}. {name}｜" + "｜".join(tags))
        return "\n".join(lines)

    # ── 托管 ────────────────────────────────────────────────────────────────

    async def _query_scripts(self) -> str:
        Config = self._config()
        entries = _collection_items(getattr(Config, "ScriptConfig", None))
        if not entries:
            return "尚未配置托管。"
        overview: dict[str, Any] = {}
        getter = getattr(Config, "get_script_status_overview", None)
        if callable(getter):
            try:
                for row in await getter():
                    overview[str(getattr(row, "scriptId", ""))] = row
            except Exception:  # noqa: BLE001
                logger.debug("bettermas: 读取托管概览失败", exc_info=True)
        lines = [f"托管配置（{len(entries)}）"]
        script_collection = getattr(Config, "ScriptConfig", None)
        for index, (uid, entry) in enumerate(
            (script_collection.items() if hasattr(script_collection, "items") else []), 1
        ):
            if index > 15:
                break
            name = _script_entry_name(entry, str(uid))
            tags: list[str] = []
            row = overview.get(str(uid))
            if row is not None:
                tags.append("已排期" if bool(getattr(row, "scheduled", False)) else "未排期")
                last_at = _fmt_dt(getattr(row, "lastRunAt", None))
                if last_at:
                    failed = bool(getattr(row, "lastFailed", False))
                    tags.append(f"最近 {last_at} {'失败' if failed else '成功'}")
                else:
                    tags.append("暂无运行记录")
            user_data = getattr(entry, "UserData", None)
            if user_data is not None:
                try:
                    tags.append(f"{len(user_data)} 个账号")
                except Exception:  # noqa: BLE001
                    pass
            lines.append(f"{index}. {name}" + (f"｜{'｜'.join(tags)}" if tags else ""))
        return "\n".join(lines)

    # ── 插件 ────────────────────────────────────────────────────────────────

    async def _query_plugins(self) -> str:
        Config = self._config()
        records = _collection_items(getattr(Config, "plugin_registry", None))
        if not records:
            return "没有读取到插件注册表。"
        enabled_count = 0
        rows: list[str] = []
        for record in records:
            info = getattr(record, "info", None)
            name = str(
                getattr(info, "display_name", "")
                or getattr(info, "plugin_name", "")
                or getattr(info, "package_name", "")
                or "未知插件"
            ).strip()
            version = str(getattr(info, "version", "") or "").strip()
            enabled = bool(getattr(info, "enabled", False))
            if enabled:
                enabled_count += 1
            mark = "✅" if enabled else "⛔"
            row = f"{mark} {name}"
            if version:
                row += f" {version}"
            if not enabled:
                row += "（未启用）"
            rows.append(row)
        header = f"AUTO-MAS 插件（{len(records)} 个，已启用 {enabled_count} 个）"
        return "\n".join([header, *rows])

    async def plugin_cards(self) -> list[dict[str, Any]]:
        """返回插件卡片数据（含头像、官方/本地标签与启用状态）。"""

        Config = self._config()
        records = _collection_items(getattr(Config, "plugin_registry", None))
        if not records:
            return []

        icon_getter = None
        try:
            from app.core.i18n import PluginResources

            icon_getter = getattr(PluginResources, "get_plugin_icon", None)
        except Exception:  # noqa: BLE001 - 独立测试环境可能没有宿主包
            icon_getter = None

        async def _icon_for(record: Any, plugin_name: str) -> str:
            icon = _attr(record, "iconPng") or _attr(record, "icon_png")
            if isinstance(icon, str) and icon.strip():
                return icon
            if callable(icon_getter) and plugin_name:
                try:
                    result = icon_getter(plugin_name)
                    if asyncio.iscoroutine(result):
                        result = await result
                    if isinstance(result, str):
                        return result
                except Exception:  # noqa: BLE001
                    return ""
            return ""

        plugin_names = []
        for record in records:
            info = _attr(record, "info")
            plugin_names.append(str(_attr(info, "plugin_name", "") or "").strip())
        icons = await asyncio.gather(
            *(_icon_for(record, plugin_name) for record, plugin_name in zip(records, plugin_names))
        )

        cards: list[dict[str, Any]] = []
        for record, plugin_name, icon in zip(records, plugin_names, icons):
            info = _attr(record, "info")
            name = str(
                _attr(info, "display_name", "")
                or plugin_name
                or _attr(info, "package_name", "")
                or "未知插件"
            ).strip()
            version = str(_attr(info, "version", "") or "").strip()
            description = str(_attr(info, "description", "") or "").strip()
            enabled = bool(_attr(info, "enabled", False))
            source = str(_attr(info, "source", "") or "").strip()
            local = bool(_attr(info, "is_local", False)) or source == "local"
            author = str(_attr(info, "author", "") or "").strip().casefold()
            official = (not local) and author == "auto-mas team"
            cards.append(
                {
                    "name": name,
                    "version": version,
                    "description": description,
                    "enabled": enabled,
                    "official": official,
                    "local": local,
                    "icon_png": icon,
                }
            )
        return cards

    # ── 日志 ────────────────────────────────────────────────────────────────

    @staticmethod
    def _parse_log_query(argument: str) -> tuple[str, date | None, str | None]:
        tokens = str(argument or "").split()
        if not tokens:
            return "", None, None
        dates: list[date] = []
        name_tokens: list[str] = []
        for token in tokens:
            candidate = token.strip()
            parsed: date | None = None
            folded = candidate.casefold()
            if folded in {"今天", "today"}:
                parsed = date.today()
            elif folded in {"昨天", "yesterday"}:
                parsed = date.today() - timedelta(days=1)
            elif re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", candidate):
                parts = candidate.split("-")
                try:
                    parsed = date(int(parts[0]), int(parts[1]), int(parts[2]))
                except ValueError:
                    parsed = None
            elif re.fullmatch(r"\d{4}/\d{1,2}/\d{1,2}", candidate):
                parts = candidate.split("/")
                try:
                    parsed = date(int(parts[0]), int(parts[1]), int(parts[2]))
                except ValueError:
                    parsed = None
            elif re.fullmatch(r"\d{8}", candidate):
                try:
                    parsed = datetime.strptime(candidate, "%Y%m%d").date()
                except ValueError:
                    parsed = None
            if parsed is not None:
                dates.append(parsed)
            elif re.fullmatch(r"[\d\-/]+", candidate) and any(ch.isdigit() for ch in candidate):
                return "", None, "日期格式无效，请使用 YYYY-MM-DD，例如：/日志 2026-12-29。"
            else:
                name_tokens.append(candidate)
        if len(dates) > 1:
            return "", None, "一次只能查询一个日期。"
        target = dates[0] if dates else None
        if target is not None and target > date.today():
            return "", None, "不能查询未来日期的日志。"
        return " ".join(name_tokens).strip(), target, None

    async def _query_logs(self, argument: str = "") -> str | QQMediaPayload:
        Config = self._config()
        if str(argument or "").strip().casefold() in {"帮助", "help", "?", "？"}:
            script_names = [
                _script_entry_name(entry, f"托管 {index}")
                for index, entry in enumerate(
                    _collection_items(getattr(Config, "ScriptConfig", None)), start=1
                )
            ]
            lines = [
                "用法：/日志 [日期] [脚本名称]",
                "• /日志：发送当天 AUTO-MAS 应用日志",
                "• /日志 2026-12-28：发送指定日期应用日志",
                "• /日志 BetterGI：发送脚本当天日志",
                "• /日志 BetterGI 2026-12-28：发送脚本指定日期日志",
                "日期支持 2026-12-28、20261228，也可以写 今天 / 昨天；日期与脚本名顺序可互换。",
            ]
            if script_names:
                lines.append(f"当前可用的脚本名称：{'、'.join(script_names)}")
            else:
                lines.append("当前未配置托管脚本，只能查询 AUTO-MAS 应用日志。")
            return "\n".join(lines)
        script_name, target_date, error = self._parse_log_query(argument)
        if error:
            return error
        if script_name:
            return await self._script_log_reply(
                Config, script_name, target_date or date.today()
            )
        log_path = getattr(Config, "log_path", None)
        if not log_path:
            return "未找到 AUTO-MAS 日志路径。"
        path = Path(str(log_path))
        if target_date is None:
            target_date = date.today()
        data = await asyncio.to_thread(
            self._read_app_log_for_date, path, target_date
        )
        if not data:
            return f"未找到 AUTO-MAS 在 {target_date.isoformat()} 的日志记录。"
        return await asyncio.to_thread(
            self._build_log_payload,
            data,
            f"app-{target_date.isoformat()}.log",
        )

    @staticmethod
    def _build_log_payload(data: bytes, filename: str) -> QQMediaPayload:
        if len(data) > QQ_LOG_DIRECT_MAX_BYTES:
            buffer = io.BytesIO()
            with zipfile.ZipFile(
                buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
            ) as archive:
                archive.writestr(filename, data)
            zipped = buffer.getvalue()
            if len(zipped) > QQ_MEDIA_FILE_MAX_BYTES:
                limit_mb = QQ_MEDIA_FILE_MAX_BYTES / 1048576
                raise RuntimeError(
                    f"日志「{filename}」压缩后仍为 {len(zipped) / 1048576:.2f} MB，"
                    f"超过 QQ 直传限制（{limit_mb:g}MB），请指定具体日期或脚本名称缩小范围。"
                )
            return QQMediaPayload(
                kind="file",
                data=zipped,
                filename=f"{filename}.zip",
                summary=(
                    f"{filename}.zip（原日志 {len(data) / 1048576:.2f} MB，"
                    "超过 QQ 直传限制，已压缩发送）"
                ),
            )
        return QQMediaPayload(
            kind="file",
            data=data,
            filename=filename,
            summary=f"{filename}（{len(data) / 1024:.1f} KB）",
        )

    @staticmethod
    def _filter_log_day(text: str, day: str) -> list[str]:
        selected: list[str] = []
        in_block = False
        for line in text.splitlines():
            if line.startswith(day):
                selected.append(line)
                in_block = True
            elif in_block and (
                line.startswith((" ", "\t")) or line.startswith("Traceback")
            ):
                selected.append(line)
            else:
                in_block = False
        return selected

    @classmethod
    def _read_app_log_for_date(cls, path: Path, target: date) -> bytes:
        day = target.isoformat()
        lines: list[str] = []
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
                lines.extend(cls._filter_log_day(_ANSI_RE.sub("", text), day))
            except OSError:
                pass
        parent = path.parent
        if parent.is_dir():
            archives: list[tuple[date | None, Path]] = []
            for archive in parent.glob("app.*.log.zip"):
                match = re.match(r"app\.(\d{4}-\d{2}-\d{2})_", archive.name)
                rotation: date | None = None
                if match:
                    try:
                        rotation = date.fromisoformat(match.group(1))
                    except ValueError:
                        rotation = None
                archives.append((rotation, archive))
            archives.sort(key=lambda item: (item[0] or date.min, item[1].name))
            for rotation, archive in archives:
                if rotation is not None and rotation < target:
                    continue
                try:
                    with zipfile.ZipFile(archive) as bundle:
                        for info in bundle.infolist():
                            if info.is_dir() or info.file_size > 64 * 1024 * 1024:
                                continue
                            raw = bundle.read(info)
                            text = raw.decode("utf-8", errors="replace")
                            lines.extend(
                                cls._filter_log_day(_ANSI_RE.sub("", text), day)
                            )
                except (OSError, zipfile.BadZipFile):
                    continue
        if not lines:
            return b""
        return ("\n".join(lines) + "\n").encode("utf-8")

    async def _script_log_reply(
        self, Config: Any, script_name: str, target_date: date
    ) -> str | QQMediaPayload:
        entries = _collection_items(getattr(Config, "ScriptConfig", None))
        if not entries:
            return "没有读取到托管配置，无法查找脚本日志。"
        folded = script_name.casefold()
        exact: list[tuple[str, Any]] = []
        partial: list[tuple[str, Any]] = []
        names: list[str] = []
        for index, entry in enumerate(entries, start=1):
            name = _script_entry_name(entry, f"托管 {index}")
            names.append(name)
            if name.casefold() == folded:
                exact.append((name, entry))
            elif folded in name.casefold():
                partial.append((name, entry))
        matches = exact or partial
        if not matches:
            return (
                f"未找到名为「{script_name}」的托管。"
                f"可用托管：{'、'.join(names)}"
            )
        if len(matches) > 1:
            return (
                f"「{script_name}」匹配到多个托管："
                f"{'、'.join(name for name, _entry in matches)}，请填写完整名称。"
            )
        display_name, entry = matches[0]
        script_cfg = _attr(entry, "Script")
        if script_cfg is None:
            return f"托管「{display_name}」未配置脚本运行信息。"
        raw_log_path = str(_attr(script_cfg, "LogPath", "") or "").strip()
        log_format = str(_attr(script_cfg, "LogPathFormat", "") or "").strip()
        if not raw_log_path:
            return f"托管「{display_name}」未配置日志路径。"
        sample = Path(raw_log_path)
        info = _attr(entry, "Info")
        root_raw = str(_attr(info, "RootPath", "") or "").strip()
        dirs: list[Path] = []
        for directory in [sample.parent, *(
            [Path(root_raw) / "log", Path(root_raw)] if root_raw else []
        )]:
            if directory not in dirs:
                dirs.append(directory)

        target_path: Path | None = None
        recent_dates: list[str] = []
        for directory in dirs:
            if not directory.is_dir():
                continue
            if log_format:
                if log_format.endswith("******"):
                    prefix = target_date.strftime(log_format[: -len("******")])
                    try:
                        candidates = sorted(
                            (
                                item
                                for item in directory.iterdir()
                                if item.is_file() and item.name.startswith(prefix)
                            ),
                            key=lambda item: item.name,
                            reverse=True,
                        )
                    except OSError:
                        candidates = []
                    if candidates:
                        target_path = candidates[0]
                        break
                else:
                    try:
                        filename = target_date.strftime(log_format)
                    except ValueError:
                        return "托管日志文件名格式无效。"
                    if sample.suffix and not filename.lower().endswith(
                        sample.suffix.lower()
                    ):
                        filename += sample.suffix
                    candidate = directory / filename
                    if candidate.is_file():
                        target_path = candidate
                        break
            else:
                if sample.is_file() and datetime.fromtimestamp(
                    sample.stat().st_mtime
                ).date() == target_date:
                    target_path = sample
                    break
        if target_path is None and log_format and not log_format.endswith("******"):
            for directory in dirs:
                if not directory.is_dir():
                    continue
                for offset in range(14):
                    day = date.today() - timedelta(days=offset)
                    try:
                        day_name = day.strftime(log_format)
                    except ValueError:
                        break
                    if sample.suffix and not day_name.lower().endswith(
                        sample.suffix.lower()
                    ):
                        day_name += sample.suffix
                    if (directory / day_name).is_file():
                        recent_dates.append(day.isoformat())
        if target_path is None:
            message = (
                f"未找到脚本「{display_name}」在 {target_date.isoformat()} 的日志文件。"
            )
            if recent_dates:
                unique_dates = list(dict.fromkeys(recent_dates))[:5]
                message += f"最近有日志的日期：{'、'.join(unique_dates)}"
            return message
        try:
            data = await asyncio.to_thread(target_path.read_bytes)
        except OSError as exc:
            return f"读取脚本日志失败：{type(exc).__name__}"
        if not data:
            return f"脚本日志「{target_path.name}」为空。"
        return await asyncio.to_thread(
            self._build_log_payload, data, target_path.name
        )


class AutoMasQQActionExecutor:
    """执行任务启停 / 插件管理 / 高危操作指令，复用宿主现有业务入口。"""

    def __init__(
        self,
        *,
        config: Any = None,
        task_manager: Any = None,
        plugin_manager: Any = None,
        host_command_runner: Callable[[str, str], Any] | None = None,
        pending_store: dict[str, Any] | None = None,
    ) -> None:
        self._config_override = config
        self._task_manager_override = task_manager
        self._plugin_manager_override = plugin_manager
        self._host_command_runner = host_command_runner
        self._pending_store = pending_store if pending_store is not None else {}

    @staticmethod
    def _sender_openid(sender: Any) -> str:
        if sender is None:
            return ""
        try:
            _app_id, _secret, openid = sender._credentials()
        except Exception:  # noqa: BLE001
            return ""
        return str(openid or "").strip()

    def _remember_choices(
        self,
        action_key: str,
        candidates: list[dict[str, str]],
        sender: Any,
    ) -> None:
        openid = self._sender_openid(sender)
        if not openid or not candidates:
            return
        self._pending_store[openid] = {
            "action": action_key,
            "candidates": [dict(item) for item in candidates[:QQ_CHOICE_LIMIT]],
            "expires": time.time() + QQ_CHOICE_TTL_SECONDS,
        }

    def _prompt_choices(
        self,
        action_key: str,
        header: str,
        candidates: list[dict[str, str]],
        sender: Any,
    ) -> str:
        limited = list(candidates[:QQ_CHOICE_LIMIT])
        lines = [header]
        for index, item in enumerate(limited, 1):
            label = str(item.get("label") or item.get("value") or "").strip()
            meta = str(item.get("meta") or "").strip()
            suffix = f"（{meta}）" if meta else ""
            lines.append(f"{index}. {label}{suffix}")
        if len(candidates) > len(limited):
            lines.append(
                f"……其余 {len(candidates) - len(limited)} 项未列出，可补充更完整的名称。"
            )
        lines.append("回复数字序号即可选择（5 分钟内有效）。")
        self._remember_choices(action_key, limited, sender)
        return "\n".join(lines)

    def _config(self) -> Any:
        if self._config_override is not None:
            return self._config_override
        from auto_mas_core import Config

        return Config

    def _task_manager(self) -> Any:
        if self._task_manager_override is not None:
            return self._task_manager_override
        from auto_mas_core.host.core import TaskManager

        return TaskManager

    def _plugin_manager(self) -> Any:
        if self._plugin_manager_override is not None:
            return self._plugin_manager_override
        from app.core.plugin import Plugin

        return Plugin

    async def execute(
        self, key: str, argument: str = "", *, sender: Any = None
    ) -> str:
        spec = QQ_ACTION_SPECS.get(str(key))
        if spec is None:
            return "未知操作指令。"
        arg = str(argument or "").strip()
        try:
            if key == "retry_script":
                return await self._start_from_config("script", arg, sender)
            if key == "start_queue":
                return await self._start_from_config("queue", arg, sender)
            if key == "stop_task":
                return await self._stop_task(arg, sender)
            if key == "stop_all":
                return await self._stop_all()
            if key == "enable_plugin":
                return await self._plugin_action(
                    "enable_plugin", "enable", arg, sender
                )
            if key == "disable_plugin":
                return await self._plugin_action(
                    "disable_plugin", "disable", arg, sender
                )
            if key == "reload_plugin":
                return await self._plugin_action(
                    "reload_plugin", "reload", arg, sender
                )
            if key == "uninstall_plugin":
                return await self._plugin_action(
                    "uninstall_plugin", "uninstall", arg, sender
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - QQ 回复中返回友好错误
            logger.exception("bettermas: QQ 操作指令 %s 执行失败", key)
            detail = " ".join(str(exc).split())
            if len(detail) > 160:
                detail = detail[:160] + "…"
            return f"操作失败：{detail or type(exc).__name__}"
        return f"不支持的操作指令：{key}"

    @staticmethod
    def parse_record_seconds(argument: str) -> float:
        """解析录屏秒数参数，缺省 5 秒，允许 1-30 秒。"""

        text = str(argument or "").strip()
        if not text:
            return RECORD_DEFAULT_SECONDS
        match = re.fullmatch(
            r"(\d+(?:\.\d+)?)\s*(?:秒|s|sec)?", text, flags=re.IGNORECASE
        )
        if not match:
            raise ValueError("请使用：录屏 [秒数]，例如：录屏 5（支持 1-30 秒）。")
        seconds = float(match.group(1))
        if not (RECORD_MIN_SECONDS <= seconds <= RECORD_MAX_SECONDS):
            raise ValueError("录屏秒数需在 1-30 秒之间，例如：录屏 5。")
        return seconds

    def _recorder_root(self) -> Path:
        try:
            data_path = getattr(self._config(), "data_path", None)
            if data_path:
                return Path(str(data_path)) / "bettermas" / "recorder"
        except Exception:  # noqa: BLE001
            pass
        return Path(tempfile.gettempdir()) / "auto-mas-bettermas" / "recorder"

    @staticmethod
    def _capture_screenshot_sync() -> QQMediaPayload:
        try:
            from PIL import ImageGrab  # type: ignore
        except ImportError as exc:
            raise RuntimeError("缺少 Pillow 依赖，无法截屏。") from exc
        try:
            try:
                image = ImageGrab.grab(all_screens=True)
            except TypeError:
                image = ImageGrab.grab()
            width, height = int(image.width), int(image.height)
            if width <= 0 or height <= 0:
                raise RuntimeError("截屏尺寸无效")
            if image.mode != "RGB":
                image = image.convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=90)
            data = buffer.getvalue()
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError(f"截屏失败：{type(exc).__name__}: {exc}") from exc
        if not data:
            raise RuntimeError("截屏结果为空")
        if len(data) > MEDIA_MAX_BYTES:
            raise RuntimeError("截屏图片超过 QQ 机器人 30MB 上限")
        return QQMediaPayload(
            kind="image",
            data=data,
            summary=f"{width}×{height}，{len(data) / 1024:.0f} KB",
            width=width,
            height=height,
        )

    async def capture_screenshot(self) -> QQMediaPayload:
        """截取当前全部屏幕并编码为 JPEG。"""

        return await asyncio.to_thread(self._capture_screenshot_sync)

    async def record_screen(self, seconds: float) -> QQMediaPayload:
        """调用 BetterMas 内置录屏后端录制一段 720p 屏幕视频。"""

        from .recorder import RecorderError, ensure_executable, record_once

        root = self._recorder_root()
        try:
            executable = await ensure_executable(root)
        except RecorderError as exc:
            raise RuntimeError(str(exc)) from exc
        with tempfile.TemporaryDirectory(prefix="bettermas-qq-record-") as temp_dir:
            output = Path(temp_dir) / "screen.mp4"
            common = {
                "seconds": float(seconds),
                "fps": 30,
                "resolution": "720p",
                "capture_mode": "fullscreen",
                "show_cursor": True,
                "record_system_audio": False,
            }
            try:
                await record_once(executable, output, hardware_encoding=True, **common)
            except RecorderError:
                await record_once(executable, output, hardware_encoding=False, **common)
            try:
                data = await asyncio.to_thread(output.read_bytes)
            except OSError as exc:
                raise RuntimeError(f"读取录屏文件失败：{exc}") from exc
            width = height = 0
            try:
                from .recorder import _video_probe

                _frames, _fps, width, height = _video_probe(output)
            except Exception:  # noqa: BLE001 - 仅影响摘要里的分辨率信息
                pass
        if not data:
            raise RuntimeError("录屏文件为空")
        if len(data) > MEDIA_MAX_BYTES:
            raise RuntimeError("录屏视频超过 QQ 机器人 30MB 上限，请缩短录屏秒数")
        size_text = f"{width}×{height}，" if width and height else ""
        return QQMediaPayload(
            kind="video",
            data=data,
            summary=f"{seconds:g} 秒，{size_text}{len(data) / 1024:.0f} KB",
            width=width,
            height=height,
            duration=float(seconds),
        )

    async def _run_host_command(self, action: str, name: str, sender: Any) -> str:
        if self._host_command_runner is not None:
            result = self._host_command_runner(action, name)
        else:
            dependencies = getattr(sender, "dependencies", None)
            runner = getattr(dependencies, "notification_command_executor", None)
            if callable(runner):
                result = runner(action, name)
            else:
                from app.core.notify.commands import execute_notification_command

                result = execute_notification_command(action, name)
        if inspect.isawaitable(result):
            result = await result
        return str(result or "")

    def _script_choices(self) -> list[dict[str, str]] | None:
        try:
            config = self._config()
        except Exception:  # noqa: BLE001 - 宿主模块不可用时退回原生处理器
            return None
        collection = getattr(config, "ScriptConfig", None)
        if collection is None:
            return None
        pairs: list[tuple[Any, Any]] = []
        items = getattr(collection, "items", None)
        if callable(items):
            try:
                pairs = list(items())
            except Exception:  # noqa: BLE001
                pairs = []
        if not pairs:
            entries = _collection_items(collection)
            pairs = list(enumerate(entries, 1))
        choices: list[dict[str, str]] = []
        seen: set[str] = set()
        for uid, entry in pairs:
            name = _script_entry_name(entry, str(uid) or "未命名脚本").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            choices.append({"value": name, "label": name})
        return choices

    def _queue_choices(self) -> list[dict[str, str]] | None:
        try:
            config = self._config()
        except Exception:  # noqa: BLE001 - 宿主模块不可用时退回原生处理器
            return None
        collection = getattr(config, "QueueConfig", None)
        if collection is None:
            return None
        choices: list[dict[str, str]] = []
        seen: set[str] = set()
        for index, queue in enumerate(_collection_items(collection), 1):
            info = getattr(queue, "Info", None)
            name = str(
                getattr(info, "Name", "") or getattr(queue, "Name", "") or ""
            ).strip()
            if not name:
                name = f"未命名队列 {index}"
            if name in seen:
                continue
            seen.add(name)
            choices.append({"value": name, "label": name})
        return choices

    async def _start_from_config(self, kind: str, argument: str, sender: Any) -> str:
        if kind == "script":
            label = "托管"
            command = "重试托管"
            action_key = "retry_script"
            list_action = "list_scripts"
            start_action = "retry_script"
            query_hint = "/托管"
            choices_getter = self._script_choices
        else:
            label = "队列"
            command = "启动队列"
            action_key = "start_queue"
            list_action = "list_queues"
            start_action = "start_queue"
            query_hint = "/队列"
            choices_getter = self._queue_choices
        if not argument:
            choices = choices_getter()
            if choices is not None:
                if not choices:
                    return f"尚未配置{label}，请先在 AUTO-MAS 中添加。"
                return self._prompt_choices(
                    action_key,
                    f"请回复序号选择要{('重试' if kind == 'script' else '启动')}的{label}：",
                    choices,
                    sender,
                )
            return (
                f"请使用：{command} <{label}完整名称>；"
                f"可发送 {query_hint} 查看名称，或发送 {command} list 查看完整列表。"
            )
        lowered = argument.casefold()
        if lowered in {"帮助", "help", "?", "？"}:
            return (
                f"用法：{command} <{label}完整名称>，名称须与 AUTO-MAS 中完全一致。"
                f"可发送 {command} list 查看全部{label}。"
            )
        if lowered in {"list", "列表"} or lowered.startswith(("list ", "列表 ")):
            page = argument.split(maxsplit=1)
            page_arg = page[1].strip() if len(page) == 2 else ""
            if page_arg:
                return await self._run_host_command(
                    list_action, page_arg, sender
                )
            return await self._run_host_command(list_action, "", sender)
        choices = choices_getter()
        if choices is not None:
            exact = any(item["value"] == argument for item in choices)
            if not exact:
                if not choices:
                    return f"尚未配置{label}，请先在 AUTO-MAS 中添加。"
                ranked = _rank_choice_candidates(choices, argument)
                return self._prompt_choices(
                    action_key,
                    f"未找到{label}「{argument}」。请回复序号选择：",
                    ranked,
                    sender,
                )
        return await self._run_host_command(start_action, argument, sender)

    @staticmethod
    def _running_task_entries(manager: Any) -> list[dict[str, str]]:
        try:
            task_info = getattr(manager, "task_info", None)
        except Exception:  # noqa: BLE001
            return []
        if task_info is None:
            return []
        try:
            raw_items = list(dict(task_info).items())
        except Exception:  # noqa: BLE001
            try:
                raw_items = [
                    (getattr(task, "id", ""), task) for task in list(task_info)
                ]
            except Exception:  # noqa: BLE001
                return []
        entries: list[dict[str, str]] = []
        for task_id, task in raw_items:
            info = _task_info(task)
            name = str(_attr(info, "name", "") or "未命名任务").strip() or "未命名任务"
            status = _enum_text(_attr(info, "status", ""))
            entries.append(
                {
                    "id": str(task_id) if task_id is not None else "",
                    "name": name,
                    "status": status,
                }
            )
        return entries

    async def _stop_task(self, argument: str, sender: Any = None) -> str:
        manager = self._task_manager()
        entries = self._running_task_entries(manager)
        if not entries:
            return "当前没有正在运行或等待中的任务。"
        choices: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in entries:
            name = item["name"]
            if name in seen:
                continue
            seen.add(name)
            status = _TASK_STATUS_LABELS.get(item["status"], item["status"])
            choices.append(
                {
                    "value": name,
                    "label": name,
                    "meta": status or "运行中",
                }
            )
        if not argument:
            header = (
                f"当前有 {len(entries)} 个运行中的任务，"
                "请回复序号选择要停止的任务："
            )
            return self._prompt_choices("stop_task", header, choices, sender)
        folded = argument.casefold()
        matches = [
            item
            for item in entries
            if item["name"] == argument or item["name"].casefold() == folded
        ]
        if not matches:
            ranked = _rank_choice_candidates(choices, argument)
            header = (
                f"未找到正在运行的任务「{argument}」。"
                "请回复序号选择要停止的任务："
            )
            return self._prompt_choices("stop_task", header, ranked, sender)
        if len(matches) > 1:
            return "存在多个同名的运行中任务，请先在 AUTO-MAS 中区分名称后再试。"
        target = matches[0]
        if target["status"] in {"stopping", "cancelling"}:
            return f"任务「{target['name']}」正在停止中，请稍后发送 /任务 查看。"
        stop = getattr(manager, "stop", None)
        if not callable(stop):
            return "当前 AUTO-MAS 版本不支持停止任务，请在 MAS 中手动操作。"
        if not target["id"]:
            return "无法识别该运行任务的 ID，请在 AUTO-MAS 中手动停止。"
        try:
            result = stop(target["id"])
            if inspect.isawaitable(result):
                await asyncio.wait_for(
                    asyncio.shield(result), timeout=STOP_TASK_TIMEOUT_SECONDS
                )
        except asyncio.TimeoutError:
            return (
                f"已提交停止任务「{target['name']}」请求，任务仍在收尾，"
                "请稍后发送 /任务 查看。"
            )
        except Exception as exc:  # noqa: BLE001
            detail = " ".join(str(exc).split())
            if len(detail) > 120:
                detail = detail[:120] + "…"
            return f"停止任务失败：{detail or type(exc).__name__}"
        return f"已停止任务：{target['name']}"

    async def _stop_all(self) -> str:
        manager = self._task_manager()
        entries = self._running_task_entries(manager)
        creating = int(getattr(manager, "creating_count", 0) or 0)
        idle = bool(getattr(manager, "idle", True))
        if not entries and not creating and idle:
            return "当前没有正在运行的任务。"
        stop = getattr(manager, "stop", None)
        if not callable(stop):
            return "当前 AUTO-MAS 版本不支持停止全部任务，请在 MAS 中手动操作。"
        try:
            result = stop("ALL")
            if inspect.isawaitable(result):
                await asyncio.wait_for(
                    asyncio.shield(result), timeout=STOP_ALL_TIMEOUT_SECONDS
                )
        except asyncio.TimeoutError:
            return "已提交停止全部任务请求，任务仍在收尾，请稍后发送 /状态 查看。"
        except Exception as exc:  # noqa: BLE001
            detail = " ".join(str(exc).split())
            if len(detail) > 120:
                detail = detail[:120] + "…"
            return f"停止全部任务失败：{detail or type(exc).__name__}"
        return "已停止全部运行中的任务。"

    @staticmethod
    def _plugin_names(record: Any) -> list[str]:
        info = getattr(record, "info", None)
        names: list[str] = []
        for key in ("display_name", "plugin_name", "package_name"):
            value = str(_attr(info, key, "") or "").strip()
            if value and value not in names:
                names.append(value)
        return names

    @classmethod
    def _plugin_display_name(cls, record: Any) -> str:
        names = cls._plugin_names(record)
        return names[0] if names else "未知插件"

    @staticmethod
    def _plugin_is_self(record: Any) -> bool:
        info = getattr(record, "info", None)
        for key in ("plugin_name", "package_name"):
            if str(_attr(info, key, "") or "").strip().casefold() == "bettermas":
                return True
        display = str(_attr(info, "display_name", "") or "").strip().casefold()
        return "bettermas" in display

    def _find_plugin(self, argument: str) -> tuple[Any, str]:
        records = _collection_items(
            getattr(self._config(), "plugin_registry", None)
        )
        if not argument:
            return None, "请使用：启用插件 / 禁用插件 / 重载插件 / 卸载插件 <插件名称>；可发送 /插件 查看插件名称。"
        folded = argument.casefold()
        matches: list[Any] = []
        seen: set[int] = set()
        for record in records:
            if any(name.casefold() == folded for name in self._plugin_names(record)):
                marker = id(record)
                if marker not in seen:
                    seen.add(marker)
                    matches.append(record)
        if not matches:
            available = "、".join(
                self._plugin_display_name(record) for record in records[:12]
            )
            if available:
                return None, f"未找到插件「{argument}」。已安装：{available}"
            return None, "未读取到插件注册表，请确认 AUTO-MAS 插件列表可用。"
        if len(matches) > 1:
            return None, f"存在多个同名插件「{argument}」，请先在插件管理中区分名称。"
        return matches[0], ""

    def _plugin_choices(self, action: str) -> list[dict[str, str]]:
        records = _collection_items(
            getattr(self._config(), "plugin_registry", None)
        )
        choices: list[dict[str, str]] = []
        seen: set[str] = set()
        for record in records:
            info = getattr(record, "info", None)
            enabled = bool(_attr(info, "enabled", False))
            is_core = bool(_attr(info, "is_core", False))
            if self._plugin_is_self(record):
                continue
            if action == "enable" and enabled:
                continue
            if action in {"disable", "reload"} and (not enabled or is_core):
                continue
            if action == "uninstall" and is_core:
                continue
            name = self._plugin_display_name(record)
            if not name or name in seen:
                continue
            seen.add(name)
            version = str(_attr(info, "version", "") or "").strip()
            meta_parts = []
            if version:
                meta_parts.append(
                    version if version.casefold().startswith("v") else f"v{version}"
                )
            meta_parts.append("已启用" if enabled else "未启用")
            choices.append(
                {
                    "value": name,
                    "label": name,
                    "meta": "｜".join(meta_parts),
                }
            )
        return choices

    async def _plugin_action(
        self,
        action_key: str,
        action: str,
        argument: str,
        sender: Any = None,
    ) -> str:
        verb = {
            "enable": "启用",
            "disable": "禁用",
            "reload": "重载",
            "uninstall": "卸载",
        }[action]
        argument = argument.strip()
        if argument.casefold() in {"帮助", "help", "?", "？"}:
            return (
                f"用法：{verb}插件 <插件名称>，名称须与 AUTO-MAS 中一致；"
                "可发送 /插件 查看带名称的插件卡片。"
            )
        if not argument:
            choices = self._plugin_choices(action)
            if not choices:
                return f"当前没有可{verb}的插件，请确认插件状态或发送 /插件 查看。"
            return self._prompt_choices(
                action_key,
                f"请回复序号选择要{verb}的插件：",
                choices,
                sender,
            )
        record, error = self._find_plugin(argument)
        if error:
            if "多个同名" in error:
                return error
            choices = self._plugin_choices(action)
            if choices:
                ranked = _rank_choice_candidates(choices, argument)
                return self._prompt_choices(
                    action_key,
                    f"未找到插件「{argument}」。请回复序号选择要{verb}的插件：",
                    ranked,
                    sender,
                )
            return error
        info = getattr(record, "info", None)
        name = self._plugin_display_name(record)
        enabled = bool(_attr(info, "enabled", False))
        is_core = bool(_attr(info, "is_core", False))
        if self._plugin_is_self(record):
            if action == "enable":
                return "BetterMas 正在运行，无需重复启用。"
            return (
                f"出于稳定性与安全考虑，QQ 机器人不能{verb} BetterMas 自身，"
                "请在 AUTO-MAS 插件管理中操作。"
            )
        if action == "enable" and enabled:
            return f"插件「{name}」已经启用。"
        if action == "disable" and not enabled:
            return f"插件「{name}」当前未启用。"
        if action == "reload" and not enabled:
            return f"插件「{name}」当前未启用，无法重载；请先启用。"
        if action in {"disable", "reload", "uninstall"} and is_core:
            return f"核心插件「{name}」不可{verb}。"
        manager = self._plugin_manager()
        method = getattr(manager, action, None)
        if not callable(method):
            return "当前 AUTO-MAS 版本不支持该插件操作。"
        result = method(record)
        if inspect.isawaitable(result):
            await result
        return f"已提交{verb}插件：{name}"


class QQControl:
    """在 AUTO-MAS 已绑定的 QQ 官方机器人上挂载查询与受控操作指令。"""

    def __init__(
        self,
        *,
        enabled: Callable[[], bool],
        provider: Any = None,
        capabilities: Callable[[], dict[str, bool]] | None = None,
        action_executor: Any = None,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        state_path: Path | str | None = None,
    ) -> None:
        self._enabled = enabled
        self._provider = provider
        self._capabilities_fn = capabilities
        self._action_executor = action_executor
        self._poll_interval = max(0.5, float(poll_interval or POLL_INTERVAL_SECONDS))
        self._task: asyncio.Task[None] | None = None
        self._sender: Any = None
        self._last_error = ""
        self._panel_state_path = Path(state_path) if state_path else None
        self._panel_state_loaded = False
        self._panel_state: dict[str, Any] = {}
        self._help_state_path = (
            self._panel_state_path.with_name(FIRST_HELP_STATE_FILENAME)
            if self._panel_state_path is not None
            else None
        )
        self._help_state_loaded = False
        self._help_sent_bindings: dict[str, str] = {}
        self._help_next_attempt_at = 0.0
        self._help_sending = False
        self._help_lock = asyncio.Lock()
        self._panel_ready = False
        self._panel_key: tuple[Any, ...] | None = None
        self._panel_error = ""
        self._panel_next_attempt_at = 0.0
        self._panel_syncing = False
        self._panel_lock = asyncio.Lock()
        self._admin_name = ""
        self._admin_profile_key: tuple[str, str] | None = None
        self._admin_profile_next_at = 0.0
        self._pending_choices: dict[str, dict[str, Any]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._reply_seqs: dict[str, int] = {}

    # ── 后台任务 / 宿主兼容 / 消息序号 ───────────────────────────────────────

    def _schedule_background(self, coro: Any) -> asyncio.Task[Any]:
        """把耗时的查询 / 动作执行移出宿主 QQ 网关读取循环。"""

        task = asyncio.create_task(coro, name="bettermas-qq-command")

        def _on_done(done: asyncio.Task[Any]) -> None:
            self._background_tasks.discard(done)
            try:
                done.result()
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - 后台任务异常只记录，不影响宿主网关
                logger.exception("bettermas: QQ 机器人在后台处理指令失败")

        self._background_tasks.add(task)
        task.add_done_callback(_on_done)
        return task

    async def _wait_background(self) -> None:
        """等待当前所有后台指令完成（停用 / 测试等待使用）。"""

        while self._background_tasks:
            tasks = list(self._background_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _cancel_background_tasks(self) -> None:
        tasks = list(self._background_tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _host_channel_enabled(self, sender: Any) -> bool:
        """与宿主 ``_handle_command`` 一致：QQ 通知渠道关闭或解绑时不再处理 / 发送。"""

        enabled_fn = getattr(sender, "_enabled", None)
        if not callable(enabled_fn):
            # 测试替身没有宿主配置入口，保持放行。
            return True
        try:
            return bool(enabled_fn())
        except Exception:  # noqa: BLE001
            return False

    @asynccontextmanager
    async def _send_guard(self, sender: Any):
        """尽量复用宿主发送锁，避免与通知推送、解绑 / 重绑并发冲突。"""

        lock = getattr(sender, "_send_lock", None)
        if lock is None:
            yield
            return
        async with lock:
            yield

    def _next_reply_seq(self, sender: Any, message_id: str) -> int:
        """同一被动回复 ``msg_id`` 的 ``msg_seq`` 递增且不重复（文字 / 媒体共用）。"""

        if not message_id:
            return self._next_message_seq(sender)
        current = self._reply_seqs.get(message_id, 0) + 1
        self._reply_seqs[message_id] = current
        if len(self._reply_seqs) > REPLY_SEQ_CACHE_LIMIT:
            oldest = next(iter(self._reply_seqs))
            self._reply_seqs.pop(oldest, None)
        return current

    def _reply_body(
        self, sender: Any, message_id: str, *, msg_type: int, content: str, **extra: Any
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "msg_type": msg_type,
            "msg_seq": self._next_reply_seq(sender, message_id),
            "content": content,
        }
        if message_id:
            body["msg_id"] = message_id
        body.update(extra)
        return body

    def _get_action_executor(self) -> Any:
        if self._action_executor is not None:
            executor = self._action_executor
            if hasattr(executor, "_pending_store"):
                executor._pending_store = self._pending_choices
            return executor
        return AutoMasQQActionExecutor(pending_store=self._pending_choices)

    # ── 生命周期 ────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._loop(), name="bettermas-qq-control")

    async def stop(self, *, remove_panel: bool = False) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._cancel_background_tasks()
        if remove_panel:
            sender = self._sender
            if sender is not None and self._saved_panel_id():
                try:
                    await asyncio.wait_for(self._delete_saved_panel(sender), timeout=6.0)
                except Exception:  # noqa: BLE001 - 停用时清理失败不阻塞宿主
                    logger.warning("bettermas: 停用时移除 QQ 指令面板失败", exc_info=True)
        self._detach()

    async def tick(self, *, force_panel: bool = False) -> None:
        """按当前开关与宿主状态挂接 / 解除挂接，并同步 QQ 指令面板。"""

        if not self._is_enabled():
            await self._handle_disabled()
            return
        try:
            sender = self._resolve_sender()
        except Exception as exc:  # noqa: BLE001 - 宿主旧版或通知渠道未注册
            self._last_error = str(exc) or type(exc).__name__
            return
        try:
            self._attach(sender)
            self._last_error = ""
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc) or type(exc).__name__
            return
        await self._maybe_sync_panel(sender, force=force_panel)
        await self._maybe_send_first_help(sender)
        await self._maybe_refresh_admin_profile(sender)

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("bettermas: QQ 机器人控制巡检异常")
            await asyncio.sleep(self._poll_interval)

    def _capabilities(self) -> dict[str, bool]:
        caps = {key: False for key in QQ_CAPABILITY_KEYS}
        if not callable(self._capabilities_fn):
            return caps
        try:
            raw = self._capabilities_fn()
        except Exception:  # noqa: BLE001
            logger.debug("bettermas: 读取 QQ 机器人权限开关失败", exc_info=True)
            return caps
        if isinstance(raw, dict):
            for key in QQ_CAPABILITY_KEYS:
                caps[key] = bool(raw.get(key, False))
        return caps

    async def _maybe_refresh_admin_profile(self, sender: Any) -> None:
        """读取绑定管理员的 QQ 昵称，用于状态区展示；失败时回退脱敏 OpenID。"""

        try:
            app_id, client_secret, openid = sender._credentials()
        except Exception:  # noqa: BLE001
            return
        if not all((app_id, client_secret, openid)):
            return
        key = (str(app_id), str(openid))
        now = time.monotonic()
        if self._admin_profile_key != key:
            self._admin_profile_key = key
            self._admin_name = ""
            self._admin_profile_next_at = 0.0
        if now < self._admin_profile_next_at:
            return
        try:
            payload = await self._panel_api(
                sender,
                str(app_id),
                str(client_secret),
                "GET",
                f"/v2/users/{quote(str(openid), safe='')}/info",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._admin_profile_next_at = now + 60.0
            logger.debug("bettermas: 读取 QQ 管理员昵称失败（%s）", exc)
            return
        self._admin_name = str(payload.get("username") or "").strip()
        self._admin_profile_next_at = now + 600.0

    # ── 首次绑定自动发送查询帮助 ─────────────────────────────────────────────

    @staticmethod
    def _binding_key(app_id: str, openid: str) -> str:
        raw = f"{app_id}:{openid}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

    def _load_help_state(self) -> dict[str, str]:
        if self._help_state_loaded:
            return self._help_sent_bindings
        self._help_state_loaded = True
        path = self._help_state_path
        if path is None:
            self._help_sent_bindings = {}
            return self._help_sent_bindings
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            payload = {}
        except Exception:  # noqa: BLE001
            logger.warning("bettermas: 读取 QQ 首次查询帮助发送状态失败", exc_info=True)
            payload = {}
        raw_sent = payload.get("sent") if isinstance(payload, dict) else None
        if isinstance(raw_sent, dict):
            self._help_sent_bindings = {
                str(key): str(value)
                for key, value in raw_sent.items()
                if str(key) and str(value)
            }
        else:
            self._help_sent_bindings = {}
        return self._help_sent_bindings

    def _help_was_sent(self, app_id: str, openid: str) -> bool:
        return self._binding_key(app_id, openid) in self._load_help_state()

    def _mark_help_sent(self, app_id: str, openid: str) -> None:
        sent = dict(self._load_help_state())
        sent[self._binding_key(app_id, openid)] = datetime.now(UTC).isoformat()
        if len(sent) > 20:
            sent = dict(list(sent.items())[-20:])
        self._help_sent_bindings = sent
        path = self._help_state_path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_name(path.name + ".tmp")
            tmp_path.write_text(
                json.dumps({"sent": sent}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp_path.replace(path)
        except OSError:
            logger.warning("bettermas: 保存 QQ 首次查询帮助发送状态失败", exc_info=True)

    @staticmethod
    def _next_message_seq(sender: Any, fallback: int = 1) -> int:
        next_seq = getattr(sender, "_next_msg_seq", None)
        try:
            return int(next_seq()) if callable(next_seq) else fallback
        except Exception:  # noqa: BLE001
            return fallback

    async def _send_proactive_text(
        self,
        sender: Any,
        app_id: str,
        client_secret: str,
        user_openid: str,
        text: str,
    ) -> None:
        """向绑定管理员主动发送纯文字消息（不带被动回复 msg_id）。"""

        chunks = split_qq_text(text)
        if not chunks:
            return
        if len(chunks) > MAX_REPLY_CHUNKS:
            chunks = chunks[:MAX_REPLY_CHUNKS]
            chunks[-1] = chunks[-1].rstrip() + "\n…（内容过长，已截断）"
        for index, chunk in enumerate(chunks, 1):
            if not self._host_channel_enabled(sender):
                return
            async with self._send_guard(sender):
                if not self._host_channel_enabled(sender):
                    return
                await sender._send_message_with_token(
                    app_id=app_id,
                    client_secret=client_secret,
                    user_openid=user_openid,
                    group_target=None,
                    body={
                        "msg_type": 0,
                        "msg_seq": self._next_message_seq(sender, index),
                        "content": chunk,
                    },
                )

    async def _maybe_send_first_help(self, sender: Any) -> None:
        """首次启用并绑定 QQBot 后，向绑定管理员自动发送一份查询帮助图片。"""

        try:
            app_id, client_secret, openid = sender._credentials()
        except Exception:  # noqa: BLE001
            return
        if not all((app_id, client_secret, openid)):
            return
        app_id = str(app_id)
        client_secret = str(client_secret)
        openid = str(openid)
        try:
            host_enabled_fn = getattr(sender, "_enabled", None)
            host_enabled = bool(host_enabled_fn()) if callable(host_enabled_fn) else False
        except Exception:  # noqa: BLE001
            host_enabled = False
        if not host_enabled:
            return
        try:
            status_obj = sender.status()
            gateway_online = str(getattr(status_obj, "state", "") or "") == "connected"
        except Exception:  # noqa: BLE001
            gateway_online = False
        gateway_online = gateway_online or bool(
            getattr(sender, "_gateway_online", False)
        )
        if not gateway_online:
            return
        if self._help_was_sent(app_id, openid):
            return
        if self._help_sending:
            return
        if time.monotonic() < self._help_next_attempt_at:
            return
        self._help_sending = True
        try:
            async with self._help_lock:
                if self._help_was_sent(app_id, openid):
                    return
                text = qq_help_text()
                try:
                    try:
                        image_bytes = await asyncio.to_thread(
                            render_qq_text_image,
                            QQ_IMAGE_QUERY_TITLES["help"],
                            text,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001
                        logger.warning(
                            "bettermas: 首次 QQ 查询帮助图片渲染失败，回退为文字",
                            exc_info=True,
                        )
                        await self._send_proactive_text(
                            sender, app_id, client_secret, openid, text
                        )
                    else:
                        await self._send_media_reply(
                            sender,
                            app_id,
                            client_secret,
                            openid,
                            "",
                            QQMediaPayload(
                                kind="image",
                                data=image_bytes,
                                summary="查询帮助图片",
                            ),
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._help_next_attempt_at = (
                        time.monotonic() + FIRST_HELP_RETRY_SECONDS
                    )
                    detail = " ".join(str(exc).split())
                    if len(detail) > 160:
                        detail = detail[:160] + "…"
                    logger.warning(
                        "bettermas: 首次 QQ 查询帮助发送失败（%s），稍后重试",
                        detail or type(exc).__name__,
                    )
                    return
                self._mark_help_sent(app_id, openid)
                self._help_next_attempt_at = 0.0
                logger.info("bettermas: 已向绑定管理员自动发送首次 QQ 查询帮助")
        finally:
            self._help_sending = False

    # ── QQ 指令面板（官方 /v2/panels） ──────────────────────────────────────

    def _load_panel_state(self) -> dict[str, Any]:
        if self._panel_state_loaded:
            return self._panel_state
        self._panel_state_loaded = True
        path = self._panel_state_path
        if path is None:
            self._panel_state = {}
            return self._panel_state
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            payload = {}
        except Exception:  # noqa: BLE001
            logger.warning("bettermas: 读取 QQ 指令面板状态文件失败", exc_info=True)
            payload = {}
        self._panel_state = payload if isinstance(payload, dict) else {}
        return self._panel_state

    def _saved_panel_id(self) -> str:
        return str(self._load_panel_state().get("panel_id") or "").strip()

    def _save_panel_state(self, panel_id: str, app_id: str) -> None:
        self._panel_state_loaded = True
        self._panel_state = {
            "panel_id": str(panel_id),
            "app_id": str(app_id),
            "updatedAt": datetime.now(UTC).isoformat(),
        }
        path = self._panel_state_path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_name(path.name + ".tmp")
            tmp_path.write_text(
                json.dumps(self._panel_state, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp_path.replace(path)
        except OSError:
            logger.warning("bettermas: 保存 QQ 指令面板状态文件失败", exc_info=True)

    def _clear_panel_state(self) -> None:
        self._panel_state_loaded = True
        self._panel_state = {}
        path = self._panel_state_path
        if path is None:
            return
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.debug("bettermas: 清除 QQ 指令面板状态文件失败", exc_info=True)

    def _desired_panel(self) -> dict[str, Any]:
        return {
            "items": build_qq_panel_items(self._capabilities()),
            "remark": PANEL_REMARK,
        }

    @staticmethod
    def _panel_matches(current: Any, desired: dict[str, Any]) -> bool:
        if not isinstance(current, dict):
            return False
        if str(current.get("remark") or "") != PANEL_REMARK:
            return False
        items = current.get("items")
        expected = desired.get("items") or []
        if not isinstance(items, list) or len(items) != len(expected):
            return False
        for got, want in zip(items, expected):
            if not isinstance(got, dict):
                return False
            if str(got.get("type") or "") != want["type"]:
                return False
            if str(got.get("name") or "") != want["name"]:
                return False
            if str(got.get("desc") or "") != want["desc"]:
                return False
        return True

    @staticmethod
    def _friendly_panel_error(exc: BaseException) -> str:
        text = " ".join(str(exc).split())
        return (text or type(exc).__name__)[:240]

    async def _panel_api(
        self,
        sender: Any,
        app_id: str,
        client_secret: str,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ensure_token = getattr(sender, "_ensure_access_token", None)
        request_json = getattr(sender, "_request_json", None)
        invalidate = getattr(sender, "_invalidate_access_token", None)
        if not callable(ensure_token) or not callable(request_json):
            raise RuntimeError("当前 AUTO-MAS 的 QQ 机器人渠道不支持指令面板同步")
        url = f"{PANEL_API_BASE}{path}"
        if query:
            url = f"{url}?{urlencode(query)}"
        for attempt in range(2):
            token = await ensure_token(app_id, client_secret)
            headers = {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "AUTO-MAS-BetterMas/1.0",
                "Authorization": f"QQBot {token}",
                "X-Union-Appid": app_id,
            }
            try:
                payload = await request_json(
                    method,
                    url,
                    body=body,
                    headers=headers,
                    timeout=PANEL_REQUEST_TIMEOUT_SECONDS,
                )
            except Exception as exc:  # noqa: BLE001
                if attempt == 0 and _panel_token_error(exc) and callable(invalidate):
                    invalidate()
                    continue
                raise
            if isinstance(payload, dict):
                code_raw = payload.get("code")
                try:
                    code = int(code_raw) if code_raw not in (None, "") else None
                except (TypeError, ValueError):
                    code = None
                if code not in (None, 0):
                    message = str(payload.get("message") or payload.get("msg") or "未知错误")
                    if attempt == 0 and code in (401, 401001, 11200, 11201) and callable(invalidate):
                        invalidate()
                        continue
                    raise RuntimeError(f"QQ 指令面板接口错误（{code}）：{message}")
            return payload if isinstance(payload, dict) else {}
        raise RuntimeError("QQ 指令面板接口失败：访问令牌重试后仍无效")

    async def _list_panels(
        self, sender: Any, app_id: str, client_secret: str
    ) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(5):
            query = {"scope": "c2c", "limit": "50"}
            if cursor:
                query["cursor"] = cursor
            payload = await self._panel_api(
                sender, app_id, client_secret, "GET", "/v2/panels", query=query
            )
            batch = payload.get("records")
            if isinstance(batch, list):
                records.extend(item for item in batch if isinstance(item, dict))
            next_cursor = str(payload.get("next_cursor") or "").strip()
            if payload.get("is_end") or not next_cursor:
                break
            cursor = next_cursor
        return records

    async def _maybe_sync_panel(self, sender: Any, *, force: bool = False) -> None:
        try:
            app_id, client_secret, openid = sender._credentials()
        except Exception:  # noqa: BLE001
            return
        if not all((app_id, client_secret, openid)):
            self._panel_ready = False
            self._panel_key = None
            return
        try:
            host_enabled_fn = getattr(sender, "_enabled", None)
            host_enabled = bool(host_enabled_fn()) if callable(host_enabled_fn) else False
        except Exception:  # noqa: BLE001
            host_enabled = False
        if not host_enabled:
            self._panel_ready = False
            self._panel_key = None
            return
        key = (
            str(app_id),
            str(openid),
            tuple((name, bool(self._capabilities().get(name, False))) for name in QQ_CAPABILITY_KEYS),
        )
        if self._panel_key != key:
            self._panel_ready = False
        if not force and self._panel_ready and self._panel_key == key:
            return
        now = time.monotonic()
        if not force and now < self._panel_next_attempt_at:
            return
        if self._panel_syncing:
            return
        self._panel_syncing = True
        try:
            async with self._panel_lock:
                if not force and self._panel_ready and self._panel_key == key:
                    return
                try:
                    await self._sync_panel(sender, str(app_id), str(client_secret), str(openid))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._panel_ready = False
                    self._panel_key = None
                    self._panel_error = self._friendly_panel_error(exc)
                    self._panel_next_attempt_at = time.monotonic() + _panel_retry_delay(exc)
                    logger.warning("bettermas: QQ 指令面板同步失败（%s）", self._panel_error)
                else:
                    self._panel_ready = True
                    self._panel_key = key
                    self._panel_error = ""
                    self._panel_next_attempt_at = 0.0
        finally:
            self._panel_syncing = False

    async def _sync_panel(
        self, sender: Any, app_id: str, client_secret: str, openid: str
    ) -> None:
        desired = self._desired_panel()
        state = self._load_panel_state()
        panel_id = ""
        if str(state.get("app_id") or app_id) == app_id:
            panel_id = str(state.get("panel_id") or "").strip()
        detail: dict[str, Any] | None = None
        if panel_id:
            try:
                detail = await self._panel_api(
                    sender,
                    app_id,
                    client_secret,
                    "GET",
                    f"/v2/panels/{quote(panel_id, safe='')}",
                )
            except Exception as exc:  # noqa: BLE001
                if _panel_not_found_error(exc):
                    panel_id = ""
                    self._clear_panel_state()
                else:
                    raise
        if not panel_id:
            for record in await self._list_panels(sender, app_id, client_secret):
                candidate_panel = record.get("panel")
                if not isinstance(candidate_panel, dict):
                    continue
                if str(candidate_panel.get("remark") or "") != PANEL_REMARK:
                    continue
                candidate_id = str(record.get("panel_id") or "").strip()
                if not candidate_id:
                    continue
                try:
                    detail = await self._panel_api(
                        sender,
                        app_id,
                        client_secret,
                        "GET",
                        f"/v2/panels/{quote(candidate_id, safe='')}",
                    )
                except Exception as exc:  # noqa: BLE001
                    if _panel_not_found_error(exc):
                        continue
                    raise
                panel_id = candidate_id
                break
        if panel_id and isinstance(detail, dict):
            scope = str(detail.get("scope") or "")
            target_type = str(detail.get("target_type") or "")
            if scope != "c2c" or target_type != "specific":
                # 同备注但不是面向指定管理员的旧面板：删除后按当前管理员重建。
                await self._panel_api(
                    sender,
                    app_id,
                    client_secret,
                    "DELETE",
                    f"/v2/panels/{quote(panel_id, safe='')}",
                )
                panel_id = ""
                detail = None
        if not panel_id:
            payload = await self._panel_api(
                sender,
                app_id,
                client_secret,
                "POST",
                "/v2/panels",
                body={
                    "scope": "c2c",
                    "target_type": "specific",
                    "user_openids": [openid],
                    "panel": desired,
                },
            )
            panel_id = str(payload.get("panel_id") or "").strip()
            if not panel_id:
                raise RuntimeError("QQ 指令面板创建响应缺少 panel_id")
            self._save_panel_state(panel_id, app_id)
            logger.info("bettermas: 已创建 QQ 指令面板")
            return
        if not self._panel_matches(detail.get("panel") if isinstance(detail, dict) else None, desired):
            await self._panel_api(
                sender,
                app_id,
                client_secret,
                "PUT",
                f"/v2/panels/{quote(panel_id, safe='')}",
                body={"panel": desired},
            )
        current_users = detail.get("user_openids") if isinstance(detail, dict) else None
        if not isinstance(current_users, list):
            current_users = []
        users = [str(item) for item in current_users if str(item)]
        target_path = f"/v2/panels/{quote(panel_id, safe='')}/target"
        if openid not in users:
            await self._panel_api(
                sender,
                app_id,
                client_secret,
                "PUT",
                target_path,
                body={"op": "add", "user_openids": [openid]},
            )
        extras = [item for item in users if item != openid]
        for chunk in _panel_chunks(extras):
            await self._panel_api(
                sender,
                app_id,
                client_secret,
                "PUT",
                target_path,
                body={"op": "del", "user_openids": chunk},
            )
        if panel_id != str(state.get("panel_id") or "") or str(state.get("app_id") or "") != app_id:
            self._save_panel_state(panel_id, app_id)
        logger.info("bettermas: QQ 指令面板已同步")

    async def _delete_saved_panel(self, sender: Any) -> None:
        state = self._load_panel_state()
        panel_id = str(state.get("panel_id") or "").strip()
        if not panel_id:
            return
        try:
            app_id, client_secret, _openid = sender._credentials()
        except Exception:  # noqa: BLE001
            return
        if not all((app_id, client_secret)):
            return
        if state.get("app_id") and str(state.get("app_id")) != str(app_id):
            self._clear_panel_state()
            return
        try:
            await self._panel_api(
                sender,
                str(app_id),
                str(client_secret),
                "DELETE",
                f"/v2/panels/{quote(panel_id, safe='')}",
            )
        except Exception as exc:  # noqa: BLE001
            if not _panel_not_found_error(exc):
                raise
        self._clear_panel_state()
        logger.info("bettermas: 已移除 QQ 指令面板")

    async def _handle_disabled(self) -> None:
        await self._cancel_background_tasks()
        self._panel_ready = False
        self._panel_key = None
        sender = self._sender
        if sender is None:
            try:
                sender = self._resolve_sender()
            except Exception:  # noqa: BLE001
                sender = None
        if sender is not None and self._saved_panel_id():
            now = time.monotonic()
            if now >= self._panel_next_attempt_at:
                try:
                    await self._delete_saved_panel(sender)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._panel_error = self._friendly_panel_error(exc)
                    self._panel_next_attempt_at = now + _panel_retry_delay(exc)
                    logger.warning(
                        "bettermas: 停用 QQ 只读查询时移除指令面板失败（%s）",
                        self._panel_error,
                    )
                else:
                    self._panel_error = ""
                    self._panel_next_attempt_at = 0.0
        self._detach()

    # ── 状态快照（供设置页展示，不返回 Secret / 完整 OpenID） ─────────────────

    def snapshot(self) -> dict[str, Any]:
        enabled = self._is_enabled()
        data: dict[str, Any] = {
            "enabled": enabled,
            "supported": False,
            "hooked": False,
            "hostBound": False,
            "hostEnabled": False,
            "gatewayOnline": False,
            "adminName": self._admin_name,
            "adminMasked": "",
            "appIdMasked": "",
            "hostState": "",
            "hostMessage": "",
            "lastError": self._last_error,
            "capabilities": self._capabilities(),
            "panelState": "disabled" if not enabled else "pending",
            "panelReady": False,
            "panelError": self._panel_error,
            "commands": [
                {
                    "key": command.key,
                    "command": command.command,
                    "aliases": command.aliases,
                }
                for command in QQ_QUERY_COMMANDS
            ],
        }
        sender = self._sender
        if sender is None:
            try:
                sender = self._resolve_sender()
            except Exception as exc:  # noqa: BLE001
                if enabled and not self._last_error:
                    data["lastError"] = str(exc) or type(exc).__name__
                sender = None
        if sender is None:
            return data
        data["supported"] = True
        data["hooked"] = getattr(sender, "_bettermas_qq_owner", None) is self
        try:
            app_id, _secret, user_openid = sender._credentials()
            data["hostBound"] = bool(app_id and _secret and user_openid)
            data["adminMasked"] = _mask_id(user_openid)
            data["appIdMasked"] = _mask_id(app_id)
        except Exception:  # noqa: BLE001
            logger.debug("bettermas: 读取 QQ 机器人绑定信息失败", exc_info=True)
        try:
            enabled_fn = getattr(sender, "_enabled", None)
            data["hostEnabled"] = bool(enabled_fn()) if callable(enabled_fn) else False
        except Exception:  # noqa: BLE001
            data["hostEnabled"] = False
        try:
            status_obj = sender.status()
            state = str(getattr(status_obj, "state", "") or "")
            data["hostState"] = state
            data["hostMessage"] = str(getattr(status_obj, "message", "") or "")
            data["gatewayOnline"] = state == "connected" or bool(
                getattr(sender, "_gateway_online", False)
            )
        except Exception:  # noqa: BLE001
            logger.debug("bettermas: 读取 QQ 机器人网关状态失败", exc_info=True)
        if enabled:
            if not (data["hostEnabled"] and data["hostBound"]):
                data["panelState"] = "waiting"
            elif self._panel_syncing:
                data["panelState"] = "syncing"
            elif self._panel_ready:
                data["panelState"] = "ready"
                data["panelReady"] = True
            elif self._panel_error:
                data["panelState"] = "error"
            else:
                data["panelState"] = "pending"
        else:
            data["panelState"] = "disabled"
        return data

    # ── 宿主挂接 ─────────────────────────────────────────────────────────────

    @staticmethod
    def _resolve_sender() -> Any:
        from auto_mas_core.services import Notify

        return Notify.channel_sender(HOST_CHANNEL_KEY)

    def _attach(self, sender: Any) -> None:
        if getattr(sender, "_bettermas_qq_owner", None) is self:
            self._sender = sender
            return
        original = getattr(sender, "_bettermas_qq_orig", None)
        if original is None:
            original = getattr(sender, "_handle_command", None)
        if original is None or not callable(original):
            raise RuntimeError("当前 AUTO-MAS 的 QQ 机器人渠道不支持指令分发")
        controller = self

        async def hooked_handle_command(data: dict[str, Any], *, group: bool = False) -> None:
            handled = False
            try:
                handled = await controller._handle_incoming(data, group=group)
            except Exception:  # noqa: BLE001 - 插件异常不影响宿主原指令
                logger.exception("bettermas: QQ 只读查询处理异常")
            if not handled:
                await original(data, group=group)

        sender._bettermas_qq_orig = original
        sender._bettermas_qq_owner = self
        sender._bettermas_qq_wrapper = hooked_handle_command
        sender._handle_command = hooked_handle_command
        self._sender = sender
        logger.info("bettermas: 已挂接 QQ 机器人控制")

    def _detach(self) -> None:
        sender = self._sender
        if sender is None:
            try:
                sender = self._resolve_sender()
            except Exception:  # noqa: BLE001
                sender = None
        if sender is None:
            self._sender = None
            return
        if getattr(sender, "_bettermas_qq_owner", None) is self:
            original = getattr(sender, "_bettermas_qq_orig", None)
            if original is not None:
                sender._handle_command = original
            for attr in (
                "_bettermas_qq_orig",
                "_bettermas_qq_owner",
                "_bettermas_qq_wrapper",
            ):
                if hasattr(sender, attr):
                    try:
                        delattr(sender, attr)
                    except Exception:  # noqa: BLE001
                        pass
            logger.info("bettermas: 已解除 QQ 机器人控制挂接")
        self._sender = None

    # ── 消息处理 ─────────────────────────────────────────────────────────────

    def _is_enabled(self) -> bool:
        try:
            return bool(self._enabled())
        except Exception:  # noqa: BLE001
            return False

    async def _handle_incoming(self, data: dict[str, Any], *, group: bool = False) -> bool:
        """处理私聊消息；返回 True 表示已由本功能处理，不再交回宿主。"""

        if not self._is_enabled() or group or not isinstance(data, dict):
            return False
        author = data.get("author")
        content = data.get("content")
        message_id = data.get("id")
        if (
            not isinstance(author, dict)
            or not isinstance(content, str)
            or not isinstance(message_id, str)
            or not message_id
        ):
            return False
        author_openid = str(author.get("user_openid") or "").strip()
        choice_index = parse_qq_choice_reply(content)
        has_choice_reply = bool(
            choice_index is not None
            and author_openid
            and self._pending_choices.get(author_openid)
        )
        if has_choice_reply:
            query_key = None
            action = None
        else:
            query_key = parse_qq_query_command(content)
            action = None if query_key is not None else parse_qq_action_command(content)
        if query_key is None and action is None and not has_choice_reply:
            return False
        action_key = ""
        action_arg = ""
        action_spec: QQActionCommand | None = None
        if action is not None:
            action_key, action_arg, _passthrough = action
            action_spec = QQ_ACTION_SPECS.get(action_key)
            if action_spec is None:
                return False
        sender = self._sender
        if sender is None:
            try:
                sender = self._resolve_sender()
            except Exception:  # noqa: BLE001
                return False
        if not self._host_channel_enabled(sender):
            return False
        if not self._is_fresh(data):
            # 已识别为本功能指令但事件过期：消费掉，不回复也不再交给宿主。
            return True
        try:
            app_id, client_secret, bound_openid = sender._credentials()
        except Exception:  # noqa: BLE001
            return False
        if not all((app_id, client_secret, bound_openid)):
            return False
        if not self._claim_message(sender, message_id):
            return True
        user_openid = str(author.get("user_openid") or "").strip()
        if user_openid != bound_openid:
            if user_openid:
                await self._safe_send(
                    sender,
                    app_id,
                    client_secret,
                    user_openid,
                    message_id,
                    "无权限：仅 QQ 机器人绑定的管理员可在私聊中使用指令。",
                )
            return True
        if has_choice_reply and choice_index is not None:
            await self._handle_choice_reply(
                sender,
                app_id,
                client_secret,
                bound_openid,
                message_id,
                choice_index,
            )
            return True
        # 管理员发送新的查询或操作指令时，取消上一轮尚未回复的候选选择。
        self._pending_choices.pop(user_openid, None)
        if query_key is not None:
            provider = self._provider or AutoMasQQDataProvider()
            if query_key == "logs":
                self._schedule_background(
                    self._reply_to_query(
                        sender,
                        app_id,
                        client_secret,
                        bound_openid,
                        message_id,
                        query_key,
                        content,
                        provider,
                    )
                )
            else:
                await self._reply_to_query(
                    sender,
                    app_id,
                    client_secret,
                    bound_openid,
                    message_id,
                    query_key,
                    content,
                    provider,
                )
            return True
        assert action_spec is not None
        capabilities = self._capabilities()
        if action_spec.category != "basic" and not capabilities.get(
            action_spec.category, False
        ):
            label = QQ_CAPABILITY_LABELS.get(
                action_spec.category, action_spec.category
            )
            reply = (
                f"「{label}」功能未开启，无法使用该指令。"
                "请在 AUTO-MAS 的 BetterMas 设置 → QQ 机器人中开启对应权限开关。"
            )
            await self._safe_send(
                sender, app_id, client_secret, bound_openid, message_id, reply
            )
            return True
        executor = self._get_action_executor()
        if action_key in {"screenshot", "record_screen"}:
            self._schedule_background(
                self._handle_media_action(
                    sender,
                    app_id,
                    client_secret,
                    bound_openid,
                    message_id,
                    action_key,
                    action_arg,
                    executor,
                )
            )
            return True
        self._schedule_background(
            self._execute_action_command(
                sender,
                app_id,
                client_secret,
                bound_openid,
                message_id,
                action_key,
                action_arg,
                action_spec,
                executor,
            )
        )
        return True

    async def _reply_to_query(
        self,
        sender: Any,
        app_id: str,
        client_secret: str,
        bound_openid: str,
        message_id: str,
        query_key: str,
        content: str,
        provider: Any,
    ) -> None:
        if not self._host_channel_enabled(sender):
            return
        try:
            if query_key == "logs":
                argument = parse_qq_log_argument(content)
                accepts_argument = True
                try:
                    parameters = inspect.signature(provider.reply_for).parameters
                    accepts_argument = "argument" in parameters or any(
                        parameter.kind
                        in (
                            inspect.Parameter.VAR_POSITIONAL,
                            inspect.Parameter.VAR_KEYWORD,
                        )
                        for parameter in parameters.values()
                    )
                except (TypeError, ValueError):
                    accepts_argument = True
                if accepts_argument:
                    reply = await provider.reply_for(query_key, argument)
                else:
                    reply = await provider.reply_for(query_key)
            else:
                reply = await provider.reply_for(query_key)
        except Exception as exc:  # noqa: BLE001
            logger.exception("bettermas: QQ 查询指令 %s 执行失败", query_key)
            reply = f"查询失败：{self._error_detail(exc)}"
        if isinstance(reply, QQMediaPayload):
            try:
                await self._send_media_reply(
                    sender,
                    app_id,
                    client_secret,
                    bound_openid,
                    message_id,
                    reply,
                )
                logger.info("bettermas: QQ 查询媒体已发送（%s）", reply.summary)
            except Exception as exc:  # noqa: BLE001
                logger.exception("bettermas: QQ 查询媒体发送失败")
                await self._safe_send(
                    sender,
                    app_id,
                    client_secret,
                    bound_openid,
                    message_id,
                    f"发送媒体失败：{self._error_detail(exc)}",
                )
            return
        reply_text = str(reply or "（无内容）")
        if query_key == "plugins":
            plugin_cards_getter = getattr(provider, "plugin_cards", None)
            if callable(plugin_cards_getter):
                try:
                    cards = await plugin_cards_getter()
                    if cards:
                        card_image = await asyncio.to_thread(
                            render_plugin_cards_image, cards
                        )
                        await self._send_media_reply(
                            sender,
                            app_id,
                            client_secret,
                            bound_openid,
                            message_id,
                            QQMediaPayload(
                                kind="image",
                                data=card_image,
                                summary=f"插件列表卡片（{len(cards)} 个）",
                            ),
                        )
                        logger.info(
                            "bettermas: QQ 插件列表卡片已发送（%s 个）", len(cards)
                        )
                        return
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "bettermas: QQ 插件卡片渲染失败，回退文字图片", exc_info=True
                    )
        if should_render_query_image(query_key, reply_text):
            try:
                image_bytes = await asyncio.to_thread(
                    render_qq_text_image,
                    QQ_IMAGE_QUERY_TITLES[query_key],
                    reply_text,
                )
                await self._send_media_reply(
                    sender,
                    app_id,
                    client_secret,
                    bound_openid,
                    message_id,
                    QQMediaPayload(
                        kind="image",
                        data=image_bytes,
                        summary=f"{QQ_IMAGE_QUERY_TITLES[query_key]}图片",
                    ),
                )
                logger.info("bettermas: QQ 查询结果已转为图片发送（%s）", query_key)
                return
            except Exception:  # noqa: BLE001
                logger.warning(
                    "bettermas: QQ 查询结果转图片失败，回退为文字", exc_info=True
                )
        await self._safe_send(
            sender, app_id, client_secret, bound_openid, message_id, reply_text
        )

    async def _execute_action_command(
        self,
        sender: Any,
        app_id: str,
        client_secret: str,
        bound_openid: str,
        message_id: str,
        action_key: str,
        action_arg: str,
        action_spec: QQActionCommand,
        executor: Any,
    ) -> None:
        if not self._host_channel_enabled(sender):
            return
        try:
            reply = await executor.execute(action_key, action_arg, sender=sender)
        except Exception as exc:  # noqa: BLE001
            logger.exception("bettermas: QQ 操作指令 %s 执行失败", action_key)
            reply = f"操作失败：{type(exc).__name__}"
        reply_text = str(reply or "（无内容）")
        if (
            action_spec.category != "basic"
            and bound_openid not in self._pending_choices
            and action_key in QQ_ACTION_IMAGE_TITLES
            and should_render_action_image(reply_text)
        ):
            title = QQ_ACTION_IMAGE_TITLES[action_key]
            try:
                image_bytes = await asyncio.to_thread(
                    render_qq_text_image, title, reply_text
                )
                await self._send_media_reply(
                    sender,
                    app_id,
                    client_secret,
                    bound_openid,
                    message_id,
                    QQMediaPayload(
                        kind="image",
                        data=image_bytes,
                        summary=f"{title}图片",
                    ),
                )
                logger.info("bettermas: QQ 操作结果已转为图片发送（%s）", action_key)
                return
            except Exception:  # noqa: BLE001
                logger.warning(
                    "bettermas: QQ 操作结果转图片失败，回退为文字", exc_info=True
                )
        await self._safe_send(
            sender, app_id, client_secret, bound_openid, message_id, reply_text
        )

    @staticmethod
    def _error_detail(exc: BaseException, limit: int = 160) -> str:
        detail = " ".join(str(exc).split())
        if len(detail) > limit:
            detail = detail[:limit] + "…"
        return detail or type(exc).__name__

    async def _handle_choice_reply(
        self,
        sender: Any,
        app_id: str,
        client_secret: str,
        user_openid: str,
        message_id: str,
        choice_index: int,
    ) -> None:
        """处理管理员回复的候选序号，并继续执行对应的操作指令。"""

        pending = self._pending_choices.get(user_openid)
        if not isinstance(pending, dict):
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                "没有待选择的指令，请重新发送原指令。",
            )
            return
        try:
            expires = float(pending.get("expires") or 0)
        except (TypeError, ValueError):
            expires = 0.0
        if expires < time.time():
            self._pending_choices.pop(user_openid, None)
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                "本次选择已过期，请重新发送原指令。",
            )
            return
        candidates = pending.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            self._pending_choices.pop(user_openid, None)
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                "没有可选的候选项目，请重新发送原指令。",
            )
            return
        if choice_index < 1 or choice_index > len(candidates):
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                f"序号超出范围，请回复 1-{len(candidates)} 之间的数字，或重新发送原指令。",
            )
            return
        action_key = str(pending.get("action") or "")
        action_spec = QQ_ACTION_SPECS.get(action_key)
        if action_spec is None:
            self._pending_choices.pop(user_openid, None)
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                "待选择的指令已失效，请重新发送原指令。",
            )
            return
        capabilities = self._capabilities()
        if action_spec.category != "basic" and not capabilities.get(
            action_spec.category, False
        ):
            self._pending_choices.pop(user_openid, None)
            label = QQ_CAPABILITY_LABELS.get(
                action_spec.category, action_spec.category
            )
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                f"「{label}」功能未开启，无法使用该指令。"
                "请在 AUTO-MAS 的 BetterMas 设置 → QQ 机器人中开启对应权限开关。",
            )
            return
        chosen = candidates[choice_index - 1]
        if isinstance(chosen, dict):
            value = str(chosen.get("value") or chosen.get("label") or "").strip()
        else:
            value = str(chosen or "").strip()
        if not value:
            self._pending_choices.pop(user_openid, None)
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                "无法识别所选项目，请重新发送原指令。",
            )
            return
        self._pending_choices.pop(user_openid, None)
        executor = self._get_action_executor()
        self._schedule_background(
            self._execute_choice_action(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                action_key,
                value,
                executor,
            )
        )

    async def _execute_choice_action(
        self,
        sender: Any,
        app_id: str,
        client_secret: str,
        user_openid: str,
        message_id: str,
        action_key: str,
        value: str,
        executor: Any,
    ) -> None:
        if not self._host_channel_enabled(sender):
            return
        try:
            reply = await executor.execute(action_key, value, sender=sender)
        except Exception as exc:  # noqa: BLE001
            logger.exception("bettermas: QQ 序号选择执行 %s 失败", action_key)
            reply = f"操作失败：{type(exc).__name__}"
        await self._safe_send(
            sender, app_id, client_secret, user_openid, message_id, str(reply)
        )

    async def _handle_media_action(
        self,
        sender: Any,
        app_id: str,
        client_secret: str,
        user_openid: str,
        message_id: str,
        action_key: str,
        argument: str,
        executor: Any,
    ) -> None:
        """处理截屏 / 录屏：调用执行器采集媒体并通过 QQ 富媒体发送。"""

        label = "截屏" if action_key == "screenshot" else "录屏"
        if not self._host_channel_enabled(sender):
            return
        try:
            if action_key == "screenshot":
                capture = getattr(executor, "capture_screenshot", None)
                if not callable(capture):
                    raise RuntimeError("当前处理器不支持截屏")
                payload = await capture()
            else:
                parser = getattr(executor, "parse_record_seconds", None)
                if callable(parser):
                    seconds = parser(argument)
                else:
                    seconds = AutoMasQQActionExecutor.parse_record_seconds(argument)
                await self._safe_send(
                    sender,
                    app_id,
                    client_secret,
                    user_openid,
                    message_id,
                    f"正在录制屏幕 {seconds:g} 秒，请稍候…",
                )
                recorder = getattr(executor, "record_screen", None)
                if not callable(recorder):
                    raise RuntimeError("当前处理器不支持录屏")
                payload = await recorder(seconds)
        except ValueError as exc:
            await self._safe_send(
                sender, app_id, client_secret, user_openid, message_id, str(exc)
            )
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("bettermas: QQ %s 指令执行失败", label)
            detail = " ".join(str(exc).split())
            if len(detail) > 160:
                detail = detail[:160] + "…"
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                f"{label}失败：{detail or type(exc).__name__}",
            )
            return
        if not isinstance(payload, QQMediaPayload) or not payload.data:
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                f"{label}失败：没有可发送的内容。",
            )
            return
        try:
            await self._send_media_reply(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                payload,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("bettermas: QQ %s发送失败", label)
            detail = " ".join(str(exc).split())
            if len(detail) > 160:
                detail = detail[:160] + "…"
            await self._safe_send(
                sender,
                app_id,
                client_secret,
                user_openid,
                message_id,
                f"{label}发送失败：{detail or type(exc).__name__}",
            )
            return
        logger.info("bettermas: QQ %s已发送（%s）", label, payload.summary)

    async def _send_media_reply(
        self,
        sender: Any,
        app_id: str,
        client_secret: str,
        user_openid: str,
        message_id: str,
        payload: QQMediaPayload,
    ) -> None:
        """上传富媒体并发送 QQ C2C 多媒体消息（图片=1，视频=2，文件=4）。

        带 ``message_id`` 时写入 ``msg_id`` 作为被动回复（不占用每月主动消息额度），
        并与文字分段共用同一份 ``msg_seq`` 递增序列；首次帮助图片主动消息不写 ``msg_id``。
        """

        if not self._host_channel_enabled(sender):
            return
        request_with_token = getattr(sender, "_request_with_token", None)
        if not callable(request_with_token):
            raise RuntimeError("当前 AUTO-MAS 的 QQ 机器人渠道不支持富媒体发送")
        if payload.kind == "image":
            file_type = 1
        elif payload.kind == "video":
            file_type = 2
        elif payload.kind == "file":
            file_type = 4
            if not payload.filename:
                raise RuntimeError("发送文件缺少文件名")
            if len(payload.data) > QQ_MEDIA_FILE_MAX_BYTES:
                limit_mb = QQ_MEDIA_FILE_MAX_BYTES / 1048576
                raise RuntimeError(f"文件大小超过 QQ 直传限制（{limit_mb:g}MB）")
        else:
            raise RuntimeError(f"不支持的富媒体类型：{payload.kind}")
        upload_body: dict[str, Any] = {
            "file_type": file_type,
            "srv_send_msg": False,
            "file_data": base64.b64encode(payload.data).decode("ascii"),
        }
        if file_type == 4:
            upload_body["file_name"] = payload.filename
        upload_endpoint = (
            f"{MEDIA_API_BASE}/v2/users/{quote(str(user_openid), safe='')}/files"
        )
        upload = await request_with_token(
            app_id=app_id,
            client_secret=client_secret,
            endpoint=upload_endpoint,
            body=upload_body,
            operation="QQ 富媒体上传",
            timeout=MEDIA_UPLOAD_TIMEOUT_SECONDS,
        )
        if not isinstance(upload, dict):
            raise RuntimeError("QQ 富媒体上传响应无效")
        file_info = upload.get("file_info")
        if not isinstance(file_info, str) or not file_info:
            raise RuntimeError("QQ 富媒体上传响应缺少 file_info")
        if not self._host_channel_enabled(sender):
            return
        async with self._send_guard(sender):
            if not self._host_channel_enabled(sender):
                return
            body = self._reply_body(
                sender,
                message_id,
                msg_type=7,
                content=" ",
                media={"file_info": file_info},
            )
            await sender._send_message_with_token(
                app_id=app_id,
                client_secret=client_secret,
                user_openid=user_openid,
                group_target=None,
                body=body,
            )

    @staticmethod
    def _is_fresh(data: dict[str, Any]) -> bool:
        raw = data.get("timestamp")
        if not raw:
            # QQ 事件一定带 timestamp；缺失仅发生在本地测试，直接放行。
            return True
        try:
            stamp = datetime.fromisoformat(str(raw))
        except (TypeError, ValueError):
            return False
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        age = (datetime.now(UTC) - stamp.astimezone(UTC)).total_seconds()
        return -COMMAND_FUTURE_TOLERANCE_SECONDS <= age <= COMMAND_MAX_AGE_SECONDS

    @staticmethod
    def _claim_message(sender: Any, message_id: str) -> bool:
        """借助宿主去重表记录已处理消息，避免重连后重复回复。"""

        command_ids = getattr(sender, "_command_ids", None)
        if command_ids is None:
            return True
        try:
            if message_id in command_ids:
                return False
            command_ids[message_id] = None
            if len(command_ids) > 1024:
                try:
                    command_ids.popitem(last=False)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            return True
        return True

    async def _safe_send(
        self,
        sender: Any,
        app_id: str,
        client_secret: str,
        user_openid: str,
        message_id: str,
        text: str,
    ) -> None:
        chunks = split_qq_text(text)
        if not chunks:
            return
        if len(chunks) > MAX_REPLY_CHUNKS:
            chunks = chunks[:MAX_REPLY_CHUNKS]
            chunks[-1] = chunks[-1].rstrip() + "\n…（内容过长，已截断）"
        for chunk in chunks:
            if not self._host_channel_enabled(sender):
                return
            try:
                async with self._send_guard(sender):
                    if not self._host_channel_enabled(sender):
                        return
                    body = self._reply_body(
                        sender, message_id, msg_type=0, content=chunk
                    )
                    await sender._send_message_with_token(
                        app_id=app_id,
                        client_secret=client_secret,
                        user_openid=user_openid,
                        group_target=None,
                        body=body,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("bettermas: QQ 指令回复发送失败：%s", type(exc).__name__)
                return
