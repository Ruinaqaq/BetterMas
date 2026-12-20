"""活动日历：活动源同步、时效台账与未来 7 天时间线。

从 SRA 公开活动接口（starrailassistant.top，与宿主首页 / 游戏日历同源）读取所选游戏的
活动起止时间，换算成活动台账并生成未来 7 天时间线。接口时间为北京时间、不带时区。

本模块只依赖标准库，不碰宿主与配置；落盘、调度与路由在 plugin.py。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import tempfile
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

UTC8 = timezone(timedelta(hours=8))
DAY = timedelta(days=1)

STORE_FILENAME = "activity_calendar.json"
STORE_VERSION = 1

SRA_ACTIVITY_BASE = "https://starrailassistant.top/api/v1/activity"
#: 可选活动源（与宿主游戏日历的 SRA 兜底源一致）：(游戏标识, 展示名)
SRA_GAMES: tuple[tuple[str, str], ...] = (
    ("ys", "原神"),
    ("sr", "星穹铁道"),
    ("zzz", "绝区零"),
    ("ww", "鸣潮"),
    ("ak", "明日方舟"),
    ("end", "终末地"),
    ("nte", "异环"),
    ("xtlr", "星塔旅人"),
)
SRA_GAME_LABELS: dict[str, str] = dict(SRA_GAMES)

SRA_TIMEOUT_SECONDS = 20
#: 活动结束超过该时长后仍未出现在最新活动列表里，就从台账中移除
ACTIVITY_STALE_HOURS = 24
#: 结束前不超过该天数的进行中活动标记为「即将结束」
ENDING_SOON_DAYS = 3
#: 未来时间线覆盖的自然日天数（含当天）
TIMELINE_DAYS = 7
#: 活动同步间隔（小时）
MIN_INTERVAL_HOURS = 1
MAX_INTERVAL_HOURS = 48
DEFAULT_INTERVAL_HOURS = 6
MAX_ACTIVITY_NAME = 80
MAX_ACTIVITY_COVER = 500
MAX_SYNC_MESSAGE = 300

_STATUS_ORDER = {"ending": 0, "ongoing": 0, "upcoming": 1, "ended": 2}
_SYNC_FETCH_TIMEOUT = SRA_TIMEOUT_SECONDS


# ==================== 基础工具 ====================


def to_tz(value: datetime) -> datetime:
    """统一转成 UTC+8；无时区的按 UTC+8 解释。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC8)
    return value.astimezone(UTC8)


def iso(value: datetime) -> str:
    return to_tz(value).isoformat()


def parse_time(value: object) -> datetime | None:
    """宽松解析时间：datetime / ISO 串（Z、偏移、无时区按北京时间）/ ``Y/m/d H:M:S``。"""
    if isinstance(value, datetime):
        return to_tz(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y/%m/%d %H:%M:%S")
        except ValueError:
            parsed = None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC8)
    return parsed.astimezone(UTC8)


def game_label(code: object) -> str:
    text = str(code or "").strip()
    return SRA_GAME_LABELS.get(text, text)


def parse_games(value: object) -> list[str]:
    """把配置里的游戏选择归一成合法的游戏标识列表（按 SRA_GAMES 顺序去重）。"""
    if isinstance(value, str):
        raw: Iterable[object] = re.split(r"[,，;；\s]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw = value
    else:
        raw = ()
    picked = {str(item or "").strip().lower() for item in raw if str(item or "").strip()}
    return [code for code, _ in SRA_GAMES if code in picked]


def games_text(value: object) -> str:
    return ",".join(parse_games(value))


def clamp_interval_hours(value: object, fallback: int = DEFAULT_INTERVAL_HOURS) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = fallback
    return max(MIN_INTERVAL_HOURS, min(MAX_INTERVAL_HOURS, number))


def game_options() -> list[dict[str, str]]:
    return [{"value": code, "label": label} for code, label in SRA_GAMES]


# ==================== 活动源解析与抓取 ====================


def activity_external_key(source: str, name: str, start_at: datetime | None) -> str:
    """活动的幂等键：游戏源 + 开始日期 + 活动名（复刻换开始日期即视为新活动）。"""
    stamp = f"{to_tz(start_at):%Y%m%d}" if start_at is not None else "na"
    return f"sra:{source}:{stamp}:{name}"[:120]


def activity_cover(value: object) -> str:
    """清洗活动头图地址：只保留 http/https 链接，非法或缺失时返回空串。"""
    text = str(value or "").strip()
    if not text or len(text) > MAX_ACTIVITY_COVER:
        return ""
    if not re.match(r"^https?://", text, flags=re.IGNORECASE):
        return ""
    return text


def parse_sra_payload(
    payload: object, *, source: str, now: datetime
) -> list[dict[str, Any]]:
    """解析 SRA 活动列表：丢弃结束超过 24 小时的活动，其余换算成台账条目。"""
    if not isinstance(payload, dict):
        return []
    items = payload.get("activities")
    if not isinstance(items, list):
        return []
    horizon = to_tz(now) - timedelta(hours=ACTIVITY_STALE_HOURS)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        start_at = parse_time(entry.get("startTime"))
        end_at = parse_time(entry.get("endTime"))
        if end_at is None or end_at < horizon:
            continue
        if start_at is not None and start_at > end_at:
            start_at = None
        key = activity_external_key(source, name, start_at)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "externalKey": key,
                "game": source,
                "name": name[:MAX_ACTIVITY_NAME],
                "startAt": iso(start_at) if start_at is not None else None,
                "endAt": iso(end_at),
                "cover": activity_cover(entry.get("cover")),
            }
        )
    return out


def fetch_sra_activities_sync(source: str) -> dict[str, Any]:
    """取某个游戏的 SRA 活动 JSON；失败抛 ValueError（中文原因，可直接写进同步状态）。"""
    url = f"{SRA_ACTIVITY_BASE}/{source}.json"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "AutoMas-BetterMas-ActivityCalendar",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=SRA_TIMEOUT_SECONDS) as response:
            if getattr(response, "status", 200) != 200:
                raise ValueError(f"HTTP {response.status}")
            raw = response.read()
    except urllib.error.HTTPError as error:
        raise ValueError(f"HTTP {error.code}") from None
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        reason = getattr(error, "reason", error)
        raise ValueError(str(reason)) from None
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        raise ValueError("返回内容不是有效的 JSON") from None
    if not isinstance(payload, dict):
        raise ValueError("活动数据格式无法识别")
    return payload


async def fetch_sra_activities(source: str) -> dict[str, Any]:
    return await asyncio.to_thread(fetch_sra_activities_sync, source)


Fetcher = Callable[[str], Awaitable[Mapping[str, Any]]]


# ==================== 存储 ====================


def new_store() -> dict[str, Any]:
    return {
        "version": STORE_VERSION,
        "lastSyncAt": None,
        "sync": {},
        "activities": [],
    }


def _normalize_activity(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    key = str(raw.get("externalKey") or "").strip()
    game = str(raw.get("game") or "").strip()
    name = str(raw.get("name") or "").strip()
    end_at = parse_time(raw.get("endAt"))
    if not key or not game or not name or end_at is None:
        return None
    start_raw = raw.get("startAt")
    start_at = parse_time(start_raw) if start_raw else None
    if start_at is not None and start_at > end_at:
        start_at = None
    return {
        "externalKey": key[:120],
        "game": game[:32],
        "name": name[:MAX_ACTIVITY_NAME],
        "startAt": iso(start_at) if start_at is not None else None,
        "endAt": iso(end_at),
        "cover": activity_cover(raw.get("cover")),
    }


def normalize_activities(raw: object) -> list[dict[str, Any]]:
    """把存储里的活动条目清洗成规范结构（丢弃缺字段或时间无法解析的脏数据）。"""
    if not isinstance(raw, (list, tuple)):
        return []
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in raw:
        entry = _normalize_activity(item)
        if entry is None or entry["externalKey"] in seen:
            continue
        seen.add(entry["externalKey"])
        out.append(entry)
    out.sort(key=lambda row: (row["endAt"], row["name"], row["game"]))
    return out


def load_store(data_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """读取活动日历存储；不存在或损坏时回退为空存储。"""
    path = Path(data_dir) / STORE_FILENAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return new_store()
    if not isinstance(raw, dict):
        return new_store()
    sync_raw = raw.get("sync")
    sync: dict[str, Any] = dict(sync_raw) if isinstance(sync_raw, dict) else {}
    last_sync = str(raw.get("lastSyncAt") or sync.get("lastAt") or "") or None
    return {
        "version": STORE_VERSION,
        "lastSyncAt": last_sync,
        "sync": sync,
        "activities": normalize_activities(raw.get("activities")),
    }


def save_store(data_dir: str | os.PathLike[str], store: Mapping[str, Any]) -> None:
    """原子写入活动日历存储（先写临时文件再替换，避免中途异常留下半截 JSON）。"""
    directory = Path(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": STORE_VERSION,
        "lastSyncAt": store.get("lastSyncAt"),
        "sync": dict(store.get("sync") or {}),
        "activities": normalize_activities(store.get("activities")),
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, temp_name = tempfile.mkstemp(
        prefix=".activity_calendar.", suffix=".tmp", dir=str(directory)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp_name, directory / STORE_FILENAME)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


# ==================== 同步与合并 ====================


def _sync_message(done: list[str], failed: list[str], total: int, created: int, updated: int, removed: int) -> str:
    detail = f"已同步 {len(done)} 个游戏共 {total} 条（新增 {created}，更新 {updated}，移除过期 {removed}）"
    if failed and not done:
        text = "；".join(failed) or "没有可同步的活动源"
    elif failed:
        text = "；".join(failed) + "；" + detail
    elif done:
        text = detail
    else:
        text = "没有可同步的活动源"
    return text[:MAX_SYNC_MESSAGE]


async def sync_activities(
    games: object,
    existing: Iterable[Mapping[str, Any]],
    now: datetime,
    *,
    fetch: Fetcher | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按所选游戏同步活动：成功同步的游戏以最新列表为准，失败的游戏保留旧数据。

    返回 ``(activities, outcome)``；``activities`` 已按结束时间排序，可直接落盘。
    """
    now = to_tz(now)
    selected = parse_games(games)
    old_list = normalize_activities(list(existing))
    if not selected:
        outcome = {
            "lastAt": iso(now),
            "ok": False,
            "available": True,
            "failedGames": [],
            "message": "还没有选择要同步活动的游戏",
            "created": 0,
            "updated": 0,
            "removed": 0,
            "total": len(old_list),
        }
        return old_list, outcome

    fetcher: Fetcher = fetch or fetch_sra_activities
    done: list[str] = []
    failed: list[str] = []
    fresh: dict[str, dict[str, Any]] = {}
    for code in selected:
        label = game_label(code)
        try:
            payload = await fetcher(code)
        except Exception as error:  # noqa: BLE001 - 单个游戏失败不影响其余游戏
            reason = str(error) or type(error).__name__
            failed.append(f"{label}：{reason}")
            continue
        entries = parse_sra_payload(payload, source=code, now=now)
        if not isinstance(payload, Mapping) or not isinstance(payload.get("activities"), list):
            failed.append(f"{label}：活动数据格式无法识别")
            continue
        done.append(code)
        for entry in entries:
            fresh[entry["externalKey"]] = entry

    old_by_key = {entry["externalKey"]: entry for entry in old_list}
    done_set = set(done)
    selected_set = set(selected)
    kept: dict[str, dict[str, Any]] = {}
    created = updated = removed = 0
    for key, entry in fresh.items():
        old_entry = old_by_key.get(key)
        if old_entry is None:
            created += 1
        elif (
            old_entry.get("endAt") != entry["endAt"]
            or old_entry.get("startAt") != entry["startAt"]
            or old_entry.get("name") != entry["name"]
            or old_entry.get("cover", "") != entry.get("cover", "")
        ):
            updated += 1
        kept[key] = entry
    for old_entry in old_list:
        code = old_entry["game"]
        key = old_entry["externalKey"]
        if code in done_set:
            if key not in kept:
                removed += 1  # 同步成功但活动已下架 / 结束超过 24 小时
        elif code in selected_set:
            kept[key] = old_entry  # 该游戏同步失败：保留旧数据
        else:
            removed += 1  # 游戏已不在同步范围

    activities = normalize_activities(list(kept.values()))
    outcome = {
        "lastAt": iso(now),
        "ok": not failed and bool(done),
        "available": True,
        "failedGames": [code for code in selected if code not in done_set],
        "message": _sync_message(done, failed, len(activities), created, updated, removed),
        "created": created,
        "updated": updated,
        "removed": removed,
        "total": len(activities),
    }
    return activities, outcome


def should_auto_sync(
    store: Mapping[str, Any],
    *,
    enabled: bool,
    games: object,
    interval_hours: object,
    now: datetime,
) -> bool:
    """自动同步是否到点：开启开关、选了游戏，且距上次同步已满一个同步间隔。"""
    if not enabled or not parse_games(games):
        return False
    sync = store.get("sync") if isinstance(store, Mapping) else None
    last_raw = None
    if isinstance(sync, Mapping):
        last_raw = sync.get("lastAt")
    if not last_raw and isinstance(store, Mapping):
        last_raw = store.get("lastSyncAt")
    last = parse_time(last_raw)
    if last is None:
        return True
    interval = timedelta(hours=clamp_interval_hours(interval_hours))
    return to_tz(now) - last >= interval


# ==================== 台账与未来 7 天时间线 ====================


def _activity_status(
    start_at: datetime | None, end_at: datetime, now: datetime
) -> tuple[str, int]:
    """返回 ``(状态, 剩余天数)``；状态取值 upcoming / ongoing / ending / ended。"""
    if now >= end_at:
        return "ended", 0
    seconds = (end_at - now).total_seconds()
    days_left = max(1, int(math.ceil(seconds / 86400)))
    if start_at is not None and now < start_at:
        return "upcoming", days_left
    if end_at - now <= timedelta(days=ENDING_SOON_DAYS):
        return "ending", days_left
    return "ongoing", days_left


def build_view(
    store: Mapping[str, Any],
    *,
    enabled: bool,
    games: object,
    interval_hours: object,
    now: datetime,
) -> dict[str, Any]:
    """组装活动日历页面所需的完整视图：设置快照、同步状态、时效台账、未来 7 天时间线。"""
    now = to_tz(now)
    selected = parse_games(games)
    selected_set = set(selected)
    raw_store = store if isinstance(store, Mapping) else new_store()
    all_activities = normalize_activities(raw_store.get("activities"))
    activities = [row for row in all_activities if row["game"] in selected_set]

    ledger: list[dict[str, Any]] = []
    summary = {"total": len(activities), "ongoing": 0, "ending": 0, "upcoming": 0, "ended": 0}
    for entry in activities:
        start_at = parse_time(entry.get("startAt")) if entry.get("startAt") else None
        end_at = parse_time(entry.get("endAt"))
        if end_at is None:
            continue
        status, days_left = _activity_status(start_at, end_at, now)
        summary[status] = int(summary.get(status, 0)) + 1
        ledger.append(
            {
                **entry,
                "gameLabel": game_label(entry["game"]),
                "status": status,
                "daysLeft": days_left,
            }
        )
    ledger.sort(
        key=lambda row: (
            _STATUS_ORDER.get(str(row["status"]), 9),
            row["endAt"],
            row["name"],
            row["game"],
        )
    )

    today = now.date()
    days: list[dict[str, Any]] = []
    buckets: dict[str, dict[str, Any]] = {}
    for offset in range(TIMELINE_DAYS):
        day = today + timedelta(days=offset)
        bucket = {
            "date": day.isoformat(),
            "weekday": day.isoweekday(),
            "isToday": offset == 0,
            "isTomorrow": offset == 1,
            "events": [],
        }
        days.append(bucket)
        buckets[day.isoformat()] = bucket
    horizon_end = datetime.combine(today + timedelta(days=TIMELINE_DAYS), time(0, 0), tzinfo=UTC8)
    for entry in activities:
        for kind, field in (("start", "startAt"), ("end", "endAt")):
            raw = entry.get(field)
            if not raw:
                continue
            at = parse_time(raw)
            if at is None or at <= now or at >= horizon_end:
                continue
            bucket = buckets.get(at.date().isoformat())
            if bucket is None:
                continue
            bucket["events"].append(
                {
                    "id": f"{entry['externalKey']}|{kind}",
                    "kind": kind,
                    "at": iso(at),
                    "time": f"{at:%H:%M}",
                    "game": entry["game"],
                    "gameLabel": game_label(entry["game"]),
                    "title": entry["name"],
                }
            )
    for bucket in days:
        bucket["events"].sort(key=lambda event: (event["at"], event["id"]))
    timeline_total = sum(len(bucket["events"]) for bucket in days)

    sync_raw = raw_store.get("sync")
    sync: Mapping[str, Any] = sync_raw if isinstance(sync_raw, Mapping) else {}
    last_at = sync.get("lastAt") or raw_store.get("lastSyncAt")
    sync_view = {
        "lastAt": str(last_at) if last_at else None,
        "ok": bool(sync.get("ok", False)),
        "available": bool(sync.get("available", True)),
        "message": str(sync.get("message") or ""),
        "created": int(sync.get("created") or 0),
        "updated": int(sync.get("updated") or 0),
        "removed": int(sync.get("removed") or 0),
        "total": int(sync.get("total") or len(activities)),
        "failedGames": list(sync.get("failedGames") or []),
    }
    return {
        "enabled": bool(enabled),
        "games": selected,
        "gamesText": ",".join(selected),
        "intervalHours": clamp_interval_hours(interval_hours),
        "gameOptions": game_options(),
        "minIntervalHours": MIN_INTERVAL_HOURS,
        "maxIntervalHours": MAX_INTERVAL_HOURS,
        "endingSoonDays": ENDING_SOON_DAYS,
        "timelineDays": TIMELINE_DAYS,
        "now": iso(now),
        "today": today.isoformat(),
        "sync": sync_view,
        "summary": summary,
        "activities": ledger,
        "timeline": {
            "start": days[0]["date"],
            "end": days[-1]["date"],
            "total": timeline_total,
            "days": days,
        },
    }


__all__ = [
    "ACTIVITY_STALE_HOURS",
    "DEFAULT_INTERVAL_HOURS",
    "ENDING_SOON_DAYS",
    "MAX_INTERVAL_HOURS",
    "MIN_INTERVAL_HOURS",
    "SRA_ACTIVITY_BASE",
    "SRA_GAMES",
    "SRA_GAME_LABELS",
    "STORE_FILENAME",
    "TIMELINE_DAYS",
    "UTC8",
    "activity_cover",
    "activity_external_key",
    "build_view",
    "clamp_interval_hours",
    "fetch_sra_activities",
    "fetch_sra_activities_sync",
    "game_label",
    "game_options",
    "games_text",
    "iso",
    "load_store",
    "new_store",
    "normalize_activities",
    "parse_games",
    "parse_sra_payload",
    "parse_time",
    "save_store",
    "should_auto_sync",
    "sync_activities",
    "to_tz",
]