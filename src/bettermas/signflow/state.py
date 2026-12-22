"""BetterMas signflow 状态模型：状态、周期换算、退避与错误分类。

只做纯数据与纯函数，不碰 IO 与宿主模块；落盘在 store.py，调度与状态迁移在
engine.py，方便脱离 AUTO-MAS 宿主做单元测试。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

UTC8 = timezone(timedelta(hours=8))

# ── 状态 ────────────────────────────────────────────────────────────────────

STATE_PENDING = "pending"
STATE_RUNNING = "running"
STATE_WAITING = "waiting"
STATE_DONE = "done"
STATE_FAILED = "failed"
STATE_BLOCKED = "blocked"
STATES: tuple[str, ...] = (
    STATE_PENDING,
    STATE_RUNNING,
    STATE_WAITING,
    STATE_DONE,
    STATE_FAILED,
    STATE_BLOCKED,
)

# ── 单个游戏 / 子任务结果 ────────────────────────────────────────────────────

RESULT_SUCCESS = "success"
RESULT_ALREADY = "already"
RESULT_SKIPPED = "skipped"
RESULT_FAILED = "failed"
RESULT_RISK = "risk"
RESULT_STATUSES: tuple[str, ...] = (
    RESULT_SUCCESS,
    RESULT_ALREADY,
    RESULT_SKIPPED,
    RESULT_FAILED,
    RESULT_RISK,
)
OK_STATUSES: tuple[str, ...] = (RESULT_SUCCESS, RESULT_ALREADY, RESULT_SKIPPED)
SUCCESS_STATUSES: tuple[str, ...] = (RESULT_SUCCESS, RESULT_ALREADY)

# ── 错误归类（SignError.code）───────────────────────────────────────────────

ERR_AUTH = "auth"
ERR_CAPTCHA = "captcha"
ERR_NETWORK = "network"
ERR_PLATFORM = "platform"
ERR_FATAL = "fatal"
ERR_INTERRUPTED = "interrupted"
ERR_NO_PROVIDER = "no_provider"

WAIT_LOGIN = "login"
WAIT_CAPTCHA = "captcha"
WAIT_KINDS: tuple[str, ...] = (WAIT_LOGIN, WAIT_CAPTCHA)

# ── 默认值 ──────────────────────────────────────────────────────────────────

DEFAULT_DAILY_TIME = "08:00"
DEFAULT_RESET_HOUR = 4
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS: tuple[int, ...] = (60, 300)
MAX_HISTORY = 14
MAX_ERROR_LENGTH = 300
MAX_REWARD_LENGTH = 200
MAX_CONCURRENT = 4


@dataclass(slots=True, frozen=True)
class Target:
    """一个可调度的签到对象：账号 × 平台（provider）。"""

    id: str
    name: str = ""
    provider: str = ""
    account_uid: str = ""
    account_name: str = ""
    time: str = ""  # HH:MM；空串使用全局 DailyTime


@dataclass(slots=True)
class GameResult:
    """单个游戏 / 子任务的签到结果。"""

    key: str = ""
    name: str = ""
    status: str = RESULT_SUCCESS
    reward: str = ""
    reason: str = ""
    optional: bool = False

    @property
    def ok(self) -> bool:
        return self.status in OK_STATUSES

    def to_dict(self) -> dict[str, Any]:
        status = self.status if self.status in RESULT_STATUSES else RESULT_FAILED
        return {
            "key": str(self.key)[:120],
            "name": str(self.name)[:80],
            "status": status,
            "reward": str(self.reward)[:MAX_REWARD_LENGTH],
            "reason": str(self.reason)[:MAX_ERROR_LENGTH],
            "optional": bool(self.optional),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "GameResult | None":
        if not isinstance(raw, dict):
            return None
        status = str(raw.get("status") or RESULT_FAILED).strip().lower()
        return cls(
            key=str(raw.get("key") or "")[:120],
            name=str(raw.get("name") or "")[:80],
            status=status if status in RESULT_STATUSES else RESULT_FAILED,
            reward=str(raw.get("reward") or "")[:MAX_REWARD_LENGTH],
            reason=str(raw.get("reason") or "")[:MAX_ERROR_LENGTH],
            optional=bool(raw.get("optional")),
        )


@dataclass(slots=True)
class Outcome:
    """一次平台协议执行的完整结果：逐游戏明细。"""

    results: list[GameResult] = field(default_factory=list)


class SignError(Exception):
    """平台协议抛出的可分类错误，由引擎映射到状态机。

    - ``auth``：登录态失效 / 未登录 → ``waiting(waitKind=login)``；
    - ``captcha``：人机验证 / 风控 → ``waiting(waitKind=captcha)``；
    - ``retryable=True`` 的其他错误 → ``failed`` 并按退避重试；
    - ``retryable=False`` 的其他错误 → ``blocked``（本周期不再自动执行）。
    """

    def __init__(
        self,
        message: str = "",
        *,
        code: str = ERR_PLATFORM,
        retryable: bool = True,
        wait_kind: str = "",
    ) -> None:
        super().__init__(message or code)
        self.code = str(code or ERR_PLATFORM)
        self.retryable = bool(retryable)
        self.wait_kind = str(wait_kind or "")


# ── 时间与周期换算 ──────────────────────────────────────────────────────────


def now_utc8() -> datetime:
    return datetime.now(UTC8)


def iso(value: datetime | None) -> str | None:
    """把时间统一成本地 +08:00 的 ISO 字符串（精确到秒）。"""

    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC8)
    return value.astimezone(UTC8).isoformat(timespec="seconds")


def parse_iso(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC8)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC8)
    return parsed.astimezone(UTC8)


def parse_hhmm(value: Any, fallback: str = DEFAULT_DAILY_TIME) -> tuple[int, int]:
    """解析 HH:MM；非法值按 fallback 处理，再不行退回 08:00。"""

    for candidate in (value, fallback, DEFAULT_DAILY_TIME):
        text = str(candidate or "").strip()
        parts = text.split(":")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            hour, minute = int(parts[0]), int(parts[1])
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return hour, minute
    return 8, 0


def normalize_hhmm(value: Any, fallback: str = DEFAULT_DAILY_TIME) -> str:
    hour, minute = parse_hhmm(value, fallback)
    return f"{hour:02d}:{minute:02d}"


def clamp_reset_hour(value: Any, fallback: int = DEFAULT_RESET_HOUR) -> int:
    try:
        hour = int(value)
    except (TypeError, ValueError):
        return fallback
    return hour if 0 <= hour <= 23 else fallback


def clamp_attempts(value: Any, fallback: int = DEFAULT_MAX_ATTEMPTS) -> int:
    try:
        attempts = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(1, min(10, attempts))


def period_key(now: datetime, reset_hour: int = DEFAULT_RESET_HOUR) -> str:
    """返回时刻所属签到周期（YYYY-MM-DD）；重置小时前算作前一天。

    例：重置小时为 4 时，2026-12-22 03:30 属于 ``2026-12-21`` 周期。
    """

    local = now if now.tzinfo else now.replace(tzinfo=UTC8)
    local = local.astimezone(UTC8)
    return (local - timedelta(hours=clamp_reset_hour(reset_hour))).date().isoformat()


def period_start(period: str, reset_hour: int) -> datetime:
    day = date.fromisoformat(period)
    return datetime(
        day.year, day.month, day.day, clamp_reset_hour(reset_hour), 0, tzinfo=UTC8
    )


def period_end(period: str, reset_hour: int) -> datetime:
    """周期结束时刻，也是下一周期的起点。"""

    return period_start(period, reset_hour) + timedelta(days=1)


def due_at(period: str, hhmm: str, reset_hour: int) -> datetime:
    """周期内配置的执行时刻（精确到分钟，秒为 0）。"""

    hour, minute = parse_hhmm(hhmm)
    day = date.fromisoformat(period)
    target = datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC8)
    if hour < clamp_reset_hour(reset_hour):
        # 例：4 点重置、签到时间 03:00 → 属于该周期次日凌晨
        target += timedelta(days=1)
    return target


def backoff_seconds(
    attempt: int, table: tuple[int, ...] = DEFAULT_BACKOFF_SECONDS
) -> int:
    """第 ``attempt`` 次尝试失败后的等待秒数（超出表长取末项）。"""

    index = max(0, min(int(attempt) - 1, len(table) - 1))
    return int(table[index])


def required_failed(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """返回阻塞「完成」的必需子项失败列表（optional 失败不阻塞）。"""

    return [
        row
        for row in results
        if not row.get("optional") and row.get("status") not in OK_STATUSES
    ]


def count_results(results: list[dict[str, Any]]) -> tuple[int, int]:
    """返回 (成功数, 总数) 供历史与面板展示。"""

    ok = sum(1 for row in results if row.get("status") in OK_STATUSES)
    return ok, len(results)