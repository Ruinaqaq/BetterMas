"""日志报错自动快照：监听宿主 ``LogMonitor`` 回调，命中报错行时通知录屏控制器。

宿主各脚本 / 适配器统一通过 ``app.utils.common.log.monitor.LogMonitor`` 读取日志；
这里只在该类的 ``__init__`` 上包一层回调包装器（不改宿主的日志解析与超时判定），
把每次回调新增的日志行喂给报错检测，命中后调用插件注册的接收函数。

已知限制：仅包装 ``install_log_watcher()`` 之后新建的 ``LogMonitor``；插件热重载或
运行中启用时，此前已经创建的监视器不会被回溯包装，其中后续日志不会触发自动快照，
重新开始任务 / 新建监视器后生效。
"""

from __future__ import annotations

import re
from typing import Any, Callable

from auto_mas_core.host.utils import get_logger

logger = get_logger("BetterMas")

# 明确的报错级别前缀 / 常见失败标记（区分大小写的全大写单词避免误伤普通文本）。
_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[(?:FTL|FATAL|ERR|ERROR|CRITICAL)\]", re.IGNORECASE),
    re.compile(r"\b(?:ERROR|FATAL|CRITICAL)\b"),
    re.compile(r"\bMAS_STEP_FAIL\b"),
    re.compile(r"\bMAS_PLAN_FAIL\b"),
    re.compile(r"Traceback \(most recent call last\)"),
)
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

_sink: Callable[[str], Any] | None = None
_patched_cls: type | None = None


def is_error_log_line(line: str) -> bool:
    """判断单行脚本日志是否属于报错（明确级别标记 / 步骤失败标记 / 异常栈头）。"""
    text = _ANSI_ESCAPE_RE.sub("", str(line or "")).strip()
    if not text:
        return False
    return any(pattern.search(text) for pattern in _ERROR_PATTERNS)


def set_log_error_sink(sink: Callable[[str], Any] | None) -> None:
    """注册 / 注销报错行接收函数（由插件启用 / 停用时调用）。"""
    global _sink
    _sink = sink


def clear_log_error_sink(sink: Callable[[str], Any] | None) -> None:
    """仅当当前接收函数仍是传入对象时才注销，避免旧实例停用误清新实例的监听。"""
    global _sink
    if _sink is sink or _sink == sink:
        _sink = None


def _scan_new_lines(monitor: Any, lines: Any) -> None:
    """从一次回调的累计日志列表里取出新行，命中报错行时通知接收函数。"""
    if not isinstance(lines, (list, tuple)) or not lines:
        return
    seen_raw = getattr(monitor, "_bettermas_log_seen", None)
    if seen_raw is None:
        # 未经过 patched_init（如插件中途启用后才创建的旧监视器）：以当前长度为基线，只检查后续新增行。
        monitor._bettermas_log_seen = len(lines)
        return
    try:
        seen = int(seen_raw or 0)
    except (TypeError, ValueError):
        seen = 0
    if seen > len(lines):
        seen = 0
    new_lines = lines[seen:]
    monitor._bettermas_log_seen = len(lines)
    if not new_lines:
        return
    sink = _sink
    if sink is None:
        return
    for line in new_lines:
        if is_error_log_line(line):
            sink(str(line))
            return


def install_log_watcher() -> bool:
    """给宿主 ``LogMonitor`` 安装报错行监听包装；可重复调用，仅包装一次。"""
    global _patched_cls
    try:
        from app.utils.common.log.monitor import LogMonitor
    except Exception as exc:  # pragma: no cover - 宿主外独立运行
        logger.debug("bettermas: 无法获取宿主 LogMonitor，跳过日志报错监听: %s", exc)
        return False
    if _patched_cls is LogMonitor:
        return True
    original_init = LogMonitor.__init__

    def patched_init(self: Any, *args: Any, **kwargs: Any) -> None:
        original_init(self, *args, **kwargs)
        self._bettermas_log_seen = 0
        callback = getattr(self, "callback", None)
        if callback is None:
            return

        async def wrapped(lines: Any, latest_time: Any) -> Any:
            try:
                _scan_new_lines(self, lines)
            except Exception:
                logger.debug("bettermas: 日志报错检测失败", exc_info=True)
            return await callback(lines, latest_time)

        self.callback = wrapped

    LogMonitor.__init__ = patched_init
    _patched_cls = LogMonitor
    return True
