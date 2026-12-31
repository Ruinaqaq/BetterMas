from __future__ import annotations

import re
from typing import Any, Callable

from auto_mas_core.host.utils import get_logger

logger = get_logger("BetterMas")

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
    text = _ANSI_ESCAPE_RE.sub("", str(line or "")).strip()
    if not text:
        return False
    return any(pattern.search(text) for pattern in _ERROR_PATTERNS)

def set_log_error_sink(sink: Callable[[str], Any] | None) -> None:
    global _sink
    _sink = sink

def clear_log_error_sink(sink: Callable[[str], Any] | None) -> None:
    global _sink
    if _sink is sink or _sink == sink:
        _sink = None

def _scan_new_lines(monitor: Any, lines: Any) -> None:
    if not isinstance(lines, (list, tuple)) or not lines:
        return
    seen_raw = getattr(monitor, "_bettermas_log_seen", None)
    if seen_raw is None:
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
    global _patched_cls
    try:
        from app.utils.common.log.monitor import LogMonitor
    except Exception as exc:  # pragma: no cover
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
