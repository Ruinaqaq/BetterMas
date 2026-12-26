"""活动日历解析、同步合并、台账与时间线回归测试（无需启动 AUTO-MAS 宿主）。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas"
UTC8 = timezone(timedelta(hours=8))


@pytest.fixture(scope="module")
def activity_calendar():
    """以独立包名加载 activity_calendar，避免执行 bettermas/__init__.py 时依赖 auto_mas_core。"""
    package_name = "_bettermas_activity_calendar_testpkg"
    package = types.ModuleType(package_name)
    package.__path__ = [str(SRC_DIR)]
    sys.modules[package_name] = package
    spec = importlib.util.spec_from_file_location(
        f"{package_name}.activity_calendar", SRC_DIR / "activity_calendar.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    for name in [n for n in list(sys.modules) if n.startswith(package_name)]:
        sys.modules.pop(name, None)


def _now() -> datetime:
    return datetime(2026, 12, 20, 17, 0, tzinfo=UTC8)


def _entry(ac, *, key, game, name, start=None, end):
    return {
        "externalKey": key,
        "game": game,
        "name": name,
        "startAt": ac.iso(start) if start is not None else None,
        "endAt": ac.iso(end),
    }


# ==================== 游戏选择 ====================


def test_parse_games_accepts_text_and_list_and_keeps_canonical_order(activity_calendar):
    ac = activity_calendar
    assert ac.parse_games("sr, ys；unknown,ys") == ["ys", "sr"]
    assert ac.parse_games(["zzz", "sr", "zzz"]) == ["sr", "zzz"]
    assert ac.parse_games("") == []
    assert ac.parse_games(None) == []
    assert ac.games_text(["sr", "ys"]) == "ys,sr"
    assert ac.game_label("ys") == "原神"
    assert ac.game_label("unknown") == "unknown"


def test_clamp_interval_hours(activity_calendar):
    ac = activity_calendar
    assert ac.clamp_interval_hours(0) == ac.MIN_INTERVAL_HOURS
    assert ac.clamp_interval_hours(999) == ac.MAX_INTERVAL_HOURS
    assert ac.clamp_interval_hours("bad") == ac.DEFAULT_INTERVAL_HOURS
    assert ac.clamp_interval_hours(12) == 12


# ==================== 活动源解析 ====================


def test_parse_sra_payload_filters_stale_and_parses_beijing_time(activity_calendar):
    ac = activity_calendar
    now = _now()
    payload = {
        "activities": [
            {
                "name": "  「砺行修远」  ",
                "startTime": "2026-11-02T04:00:00",
                "endTime": "2027-01-25T03:59:59",
                "cover": " https://example.com/cover.jpg ",
            },
            {
                "name": "已结束很久",
                "startTime": "2026-12-01T04:00:00",
                "endTime": "2026-12-19T03:59:59",
            },
            {"name": "缺结束时间", "startTime": "2026-12-01T04:00:00"},
            {
                "name": "  ",
                "startTime": "2026-12-01T04:00:00",
                "endTime": "2027-01-01T00:00:00",
            },
            {
                "name": "「砺行修远」",
                "startTime": "2026-11-02T04:00:00",
                "endTime": "2027-01-26T03:59:59",
            },
        ]
    }
    entries = ac.parse_sra_payload(payload, source="ys", now=now)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["name"] == "「砺行修远」"
    assert entry["game"] == "ys"
    assert entry["startAt"] == "2026-11-02T04:00:00+08:00"
    assert entry["endAt"] == "2027-01-25T03:59:59+08:00"
    assert entry["externalKey"] == "sra:ys:20261102:「砺行修远」"
    assert entry["cover"] == "https://example.com/cover.jpg"
    assert ac.activity_cover("javascript:alert(1)") == ""
    assert ac.activity_cover("ftp://example.com/a.png") == ""
    # 刚好 24 小时内结束的活动仍保留
    edge = {
        "activities": [
            {
                "name": "刚结束",
                "startTime": "2026-12-19T04:00:00",
                "endTime": "2026-12-19T17:00:00",
            }
        ]
    }
    assert len(ac.parse_sra_payload(edge, source="sr", now=now)) == 1
    assert ac.parse_sra_payload({"activities": "bad"}, source="ys", now=now) == []
    assert ac.parse_sra_payload(None, source="ys", now=now) == []


# ==================== 同步合并 ====================


def test_sync_activities_merges_updates_removes_and_keeps_failed_game(activity_calendar):
    ac = activity_calendar
    now = _now()
    existing = [
        _entry(
            ac,
            key=ac.activity_external_key("ys", "A", now - timedelta(days=3)),
            game="ys",
            name="A",
            start=now - timedelta(days=3),
            end=now + timedelta(days=5),
        ),
        _entry(
            ac,
            key=ac.activity_external_key("ys", "B", now - timedelta(days=9)),
            game="ys",
            name="B",
            start=now - timedelta(days=9),
            end=now - timedelta(hours=30),
        ),
        _entry(ac, key="sra:sr:20261218:C", game="sr", name="C", start=now - timedelta(days=2), end=now + timedelta(days=4)),
        _entry(ac, key="sra:zzz:20261219:Z", game="zzz", name="Z", start=now - timedelta(days=1), end=now + timedelta(days=3)),
    ]

    async def fake_fetch(source: str):
        if source == "ys":
            return {
                "activities": [
                    {
                        "name": "A",
                        "startTime": "2026-12-17T17:00:00",
                        "endTime": "2026-12-28T17:00:00",  # 结束时间变了 → updated
                    },
                    {
                        "name": "D",
                        "startTime": "2026-12-20T04:00:00",
                        "endTime": "2027-01-03T03:59:59",  # 新活动 → created
                    },
                ]
            }
        raise ValueError("连接超时")

    activities, outcome = asyncio.run(
        ac.sync_activities(["ys", "sr"], existing, now, fetch=fake_fetch)
    )
    by_key = {row["externalKey"]: row for row in activities}
    key_a = ac.activity_external_key("ys", "A", now - timedelta(days=3))
    key_d = ac.activity_external_key("ys", "D", datetime(2026, 12, 20, 4, 0, tzinfo=UTC8))
    # 未勾选的 zzz 被移除；ys 同步成功以最新列表为准（B 已过期移除）
    assert set(by_key) == {key_a, key_d, "sra:sr:20261218:C"}
    assert by_key["sra:sr:20261218:C"]["endAt"] == ac.iso(now + timedelta(days=4))  # 失败游戏保留旧数据
    assert by_key[key_d]["endAt"] == "2027-01-03T03:59:59+08:00"
    assert outcome["ok"] is False
    assert outcome["failedGames"] == ["sr"]
    assert outcome["created"] == 1
    assert outcome["updated"] == 1
    assert outcome["removed"] == 2
    assert outcome["total"] == 3
    assert "星穹铁道" in outcome["message"]
    assert "新增 1" in outcome["message"] and "更新 1" in outcome["message"]
    assert outcome["lastAt"] == ac.iso(now)
    assert outcome["games"] == ["ys", "sr"]


def test_sync_activities_all_success_and_empty_games(activity_calendar):
    ac = activity_calendar
    now = _now()

    async def fake_fetch(source: str):
        if source == "ys":
            return {
                "activities": [
                    {
                        "name": "新活动",
                        "startTime": "2026-12-21T04:00:00",
                        "endTime": "2027-01-10T03:59:59",
                    }
                ]
            }
        return {"activities": []}

    activities, outcome = asyncio.run(
        ac.sync_activities("ys,zzz", [], now, fetch=fake_fetch)
    )
    assert len(activities) == 1
    assert outcome["ok"] is True
    assert outcome["failedGames"] == []
    assert outcome["created"] == 1
    assert "已同步 2 个游戏" in outcome["message"]

    kept, empty_outcome = asyncio.run(ac.sync_activities("", activities, now, fetch=fake_fetch))
    assert len(kept) == 1
    assert empty_outcome["ok"] is False
    assert "还没有选择" in empty_outcome["message"]
    assert empty_outcome["total"] == 1


def test_sync_activities_marks_partial_payload_invalid(activity_calendar):
    ac = activity_calendar
    now = _now()

    async def fake_fetch(source: str):
        return {"error": "bad"}

    activities, outcome = asyncio.run(ac.sync_activities(["ys"], [], now, fetch=fake_fetch))
    assert activities == []
    assert outcome["ok"] is False
    assert outcome["failedGames"] == ["ys"]
    assert "格式无法识别" in outcome["message"]


# ==================== 台账与时间线 ====================


def test_build_view_status_summary_ledger_and_timeline(activity_calendar):
    ac = activity_calendar
    now = _now()  # 2026-12-20 17:00 UTC+8
    activities = [
        _entry(ac, key="ys:ended", game="ys", name="已结束", start=now - timedelta(days=10), end=now - timedelta(hours=1)),
        _entry(ac, key="ys:ending", game="ys", name="明天结束", start=now - timedelta(days=3), end=now + timedelta(hours=20)),
        _entry(ac, key="ys:ongoing", game="ys", name="长久活动", start=now - timedelta(days=1), end=now + timedelta(days=10)),
        _entry(ac, key="ys:upcoming", game="ys", name="后天开始", start=now + timedelta(days=2), end=now + timedelta(days=5)),
        _entry(ac, key="ys:far", game="ys", name="下月结束", start=now - timedelta(days=1), end=now + timedelta(days=20)),
        _entry(ac, key="sr:other", game="sr", name="未选游戏", start=now - timedelta(days=1), end=now + timedelta(days=2)),
    ]
    store = {
        "lastSyncAt": ac.iso(now - timedelta(hours=2)),
        "sync": {
            "lastAt": ac.iso(now - timedelta(hours=2)),
            "ok": True,
            "message": "已同步",
            "created": 2,
            "updated": 1,
            "removed": 0,
            "total": 5,
            "failedGames": [],
        },
        "activities": activities,
    }
    view = ac.build_view(store, enabled=True, games="ys", interval_hours=6, now=now)
    assert view["enabled"] is True
    assert view["games"] == ["ys"]
    assert view["gamesText"] == "ys"
    assert view["sync"]["lastAt"] == ac.iso(now - timedelta(hours=2))
    assert view["sync"]["ok"] is True
    assert view["summary"] == {"total": 5, "ongoing": 2, "ending": 1, "upcoming": 1, "ended": 1}

    names = [row["name"] for row in view["activities"]]
    assert "未选游戏" not in names
    # 进行中/即将结束（按结束时间）→ 未开始 → 已结束
    assert names == ["明天结束", "长久活动", "下月结束", "后天开始", "已结束"]
    rows = {row["name"]: row for row in view["activities"]}
    assert rows["明天结束"]["status"] == "ending"
    assert rows["明天结束"]["daysLeft"] == 1
    assert rows["长久活动"]["status"] == "ongoing"
    assert rows["长久活动"]["daysLeft"] == 10
    assert rows["后天开始"]["status"] == "upcoming"
    assert rows["后天开始"]["daysLeft"] == 5
    assert rows["后天开始"]["daysToStart"] == 2
    assert rows["后天开始"]["elapsedRatio"] == 0.0
    assert rows["长久活动"]["daysToStart"] is None
    assert 0.0 < rows["长久活动"]["elapsedRatio"] < 0.5
    assert 0.5 < rows["明天结束"]["elapsedRatio"] <= 1.0
    assert rows["已结束"]["daysLeft"] == 0
    assert rows["已结束"]["daysToStart"] is None
    assert rows["已结束"]["elapsedRatio"] == 1.0
    assert rows["明天结束"]["gameLabel"] == "原神"

    timeline = view["timeline"]
    assert timeline["start"] == "2026-12-20"
    assert timeline["end"] == "2026-12-26"
    assert len(timeline["days"]) == 7
    assert timeline["days"][0]["isToday"] is True
    assert timeline["days"][1]["isTomorrow"] is True
    events = {
        (event["title"], event["kind"], event["time"], day["date"])
        for day in timeline["days"]
        for event in day["events"]
    }
    # 明天结束 → 12-21 13:00（明天 13:00），后天开始 → 12-22 17:00 开始，结束 → 12-25 17:00
    assert ("明天结束", "end", "13:00", "2026-12-21") in events
    assert ("后天开始", "start", "17:00", "2026-12-22") in events
    assert ("后天开始", "end", "17:00", "2026-12-25") in events
    assert ("长久活动", "end", "17:00", "2026-12-30") not in events  # 超出 7 天
    assert all(event["title"] != "已结束" for day in timeline["days"] for event in day["events"])
    assert timeline["total"] == 3


def test_build_view_without_store_or_selected_games(activity_calendar):
    ac = activity_calendar
    view = ac.build_view(ac.new_store(), enabled=False, games="", interval_hours=6, now=_now())
    assert view["activities"] == []
    assert view["summary"] == {"total": 0, "ongoing": 0, "ending": 0, "upcoming": 0, "ended": 0}
    assert view["timeline"]["total"] == 0
    assert view["sync"]["lastAt"] is None
    assert view["sync"]["ok"] is False
    assert view["gameOptions"][0] == {"value": "ys", "label": "原神"}


# ==================== 自动同步判定 ====================


def test_should_auto_sync(activity_calendar):
    ac = activity_calendar
    now = _now()
    fresh = {
        "sync": {
            "lastAt": ac.iso(now - timedelta(minutes=10)),
            "ok": True,
            "failedGames": [],
            "games": ["ys"],
        },
        "activities": [],
    }
    stale = {
        "sync": {
            "lastAt": ac.iso(now - timedelta(hours=5)),
            "ok": True,
            "failedGames": [],
            "games": ["ys"],
        },
        "activities": [],
    }
    failed = {
        "sync": {
            "lastAt": ac.iso(now - timedelta(minutes=10)),
            "ok": False,
            "failedGames": ["星穹铁道：连接超时"],
            "games": ["ys", "sr"],
        },
        "activities": [],
    }
    # 只看「启动后自动同步」开关与已选游戏，不再受旧 interval_hours 调度影响
    assert ac.should_auto_sync(stale, enabled=False, games="ys", interval_hours=6, now=now) is False
    assert ac.should_auto_sync(stale, auto_sync=False, games="ys", now=now) is False
    assert ac.should_auto_sync(stale, enabled=True, games="", interval_hours=6, now=now) is False
    # 30 分钟缓存内沿用成功缓存，超过缓存且开关开启则同步
    assert ac.should_auto_sync(fresh, auto_sync=True, games="ys", now=now) is False
    assert ac.should_auto_sync(fresh, auto_sync=True, games="ys", cooldown_minutes=5, now=now) is True
    assert ac.should_auto_sync(stale, enabled=True, games="ys", interval_hours=6, now=now) is True
    assert ac.should_auto_sync(stale, auto_sync=True, games="ys", interval_hours=48, now=now) is True
    assert ac.should_auto_sync(ac.new_store(), enabled=True, games="ys", interval_hours=6, now=now) is True
    # 失败同步不能当缓存；先同步 ys 后新增 sr 也不能命中缓存
    assert ac.is_sync_fresh(failed, now, games="ys") is False
    assert ac.should_auto_sync(failed, auto_sync=True, games="ys", now=now) is True
    assert ac.is_sync_fresh(fresh, now, games="ys,sr") is False
    assert ac.should_auto_sync(fresh, auto_sync=True, games="ys,sr", now=now) is True


def test_plan_startup_sync_freezes_initial_choice(activity_calendar):
    ac = activity_calendar
    now = _now()
    store = ac.new_store()
    # 首次巡检即使关闭自动同步 / 未选游戏也要结束本次启动判定
    assert ac.plan_startup_sync(
        False, store, auto_sync=True, games="", now=now
    ) == (True, "disabled")
    assert ac.plan_startup_sync(
        False, store, auto_sync=False, games="ys", now=now
    ) == (True, "disabled")
    # 启动后第一次选择游戏：判定已完成，不再自动同步
    assert ac.plan_startup_sync(
        True, store, auto_sync=True, games="ys", now=now
    ) == (True, "already_done")
    # 启动时已开启且已选游戏、无缓存 → 同步一次
    assert ac.plan_startup_sync(
        False, store, auto_sync=True, games="ys", now=now
    ) == (True, "sync")
    fresh = {
        "sync": {
            "lastAt": ac.iso(now - timedelta(minutes=10)),
            "ok": True,
            "failedGames": [],
            "games": ["ys"],
        },
        "activities": [],
    }
    assert ac.plan_startup_sync(
        False, fresh, auto_sync=True, games="ys", now=now
    ) == (True, "cached")


def test_build_view_sync_cached_only_for_successful_selected_games(activity_calendar):
    ac = activity_calendar
    now = _now()
    store = {
        "sync": {
            "lastAt": ac.iso(now - timedelta(minutes=10)),
            "ok": True,
            "failedGames": [],
            "games": ["ys"],
        },
        "activities": [],
    }
    assert ac.build_view(store, enabled=True, auto_sync=True, games="ys", now=now)["syncCached"] is True
    added = ac.build_view(store, enabled=True, auto_sync=True, games="ys,sr", now=now)
    assert added["syncCached"] is False
    failed = {
        "sync": {
            "lastAt": ac.iso(now - timedelta(minutes=10)),
            "ok": False,
            "failedGames": ["ys：超时"],
            "games": ["ys"],
        },
        "activities": [],
    }
    view = ac.build_view(failed, enabled=True, auto_sync=True, games="ys", now=now)
    assert view["syncCached"] is False
    assert view["sync"]["ok"] is False


def test_ww_taptap_unknown_version_start_is_skipped(activity_calendar):
    ac = activity_calendar
    now = _now()

    def page(version: str) -> str:
        return (
            '<a class="moment-article__link" href="/moment/1">'
            '<span itemprop="name">《测试活动》活动预告</span> '
            f"活动时间：2027年1月10日 11:00 {version}版本更新后</a>"
        )

    # 未知版本不能再用 now 猜开始时间，直接跳过并记录日志
    assert ac._parse_ww_taptap_page(page("5.0"), now) == []
    known = ac._parse_ww_taptap_page(page("4.0"), now)
    assert len(known) == 1
    assert known[0]["name"] == "测试活动"
    assert known[0]["startTime"] == ac.iso(datetime(2026, 12, 22, 11, 0, tzinfo=UTC8))
    assert known[0]["endTime"] == ac.iso(datetime(2027, 1, 10, 11, 0, tzinfo=UTC8))


def test_ww_version_start_parsed_from_maintenance_announcement(activity_calendar):
    ac = activity_calendar
    now = _now()
    announcement = (
        '<a class="moment-article__link" href="/moment/2">'
        '<span itemprop="name">「测试版本」5.0版本内容说明</span> '
        "更新维护时间：2027年1月8日04:00 ~ 2027年1月8日11:00（UTC+8）</a>"
    )
    starts = ac._parse_ww_version_starts(announcement)
    assert starts == {"5.0": datetime(2027, 1, 8, 11, 0, tzinfo=UTC8)}
    activity_page = (
        '<a class="moment-article__link" href="/moment/3">'
        '<span itemprop="name">《测试活动》活动预告</span> '
        "活动时间：2027年1月10日 11:00 5.0版本更新后</a>"
    )
    parsed = ac._parse_ww_taptap_page(activity_page, now, starts)
    assert len(parsed) == 1
    assert parsed[0]["startTime"] == ac.iso(datetime(2027, 1, 8, 11, 0, tzinfo=UTC8))


def test_parse_xtlr_activities_locally(activity_calendar):
    ac = activity_calendar
    now = _now()
    rows = [
        {
            "id": 1,
            "title": "「雪愿节」活动一览",
            "description": "▌活动时间 2026/12/20 10:00 ~ 2027/01/05 03:59",
            "thumbnail": "https://example.com/a.jpg",
        },
        {
            "id": 2,
            "title": "「雪愿节」活动一览",
            "description": "▌活动时间 2026/12/20 10:00 ~ 2027/01/08 03:59",
            "thumbnail": "https://example.com/b.jpg",
        },
        {
            "id": 3,
            "title": "「新人招募」招募一览",
            "description": "▌招募时间 2026/12/20 10:00 ~ 2027/01/01 03:59",
        },
        {
            "id": 4,
            "title": "「维护公告」",
            "description": "▌活动时间 2026/12/20 10:00 ~ 2027/01/01 03:59",
        },
    ]
    parsed = ac._parse_xtlr_activities(rows, now)
    assert len(parsed) == 2
    assert {item["name"] for item in parsed} == {"新人招募", "雪愿节"}
    by_name = {item["name"]: item for item in parsed}
    assert by_name["雪愿节"]["kind"] == "版本活动"
    assert by_name["雪愿节"]["endTime"] == ac.iso(datetime(2027, 1, 8, 3, 59, tzinfo=UTC8))
    assert by_name["雪愿节"]["cover"] == "https://example.com/b.jpg"
    assert by_name["雪愿节"]["_newsId"] == 2
    assert by_name["新人招募"]["kind"] == "招募"


def test_sync_activities_isolates_cover_cache_errors(activity_calendar, tmp_path, monkeypatch):
    ac = activity_calendar
    now = _now()

    async def fake_fetch(source: str):
        return {
            "activities": [
                {
                    "name": "坏封面",
                    "startTime": "2026-12-21T04:00:00",
                    "endTime": "2027-01-10T03:59:59",
                    "cover": "https://example.com/bad.jpg",
                },
                {
                    "name": "好封面",
                    "startTime": "2026-12-21T04:00:00",
                    "endTime": "2027-01-10T03:59:59",
                    "cover": "https://example.com/good.jpg",
                },
            ]
        }

    async def fake_cache_cover(url: object, cache_dir: object) -> str:
        if "bad" in str(url):
            raise RuntimeError("连接中断")
        return "0123456789abcdef01234567.jpg"

    monkeypatch.setattr(ac, "cache_cover", fake_cache_cover)
    activities, outcome = asyncio.run(
        ac.sync_activities(["ys"], [], now, fetch=fake_fetch, cache_dir=tmp_path)
    )
    by_name = {row["name"]: row for row in activities}
    assert outcome["ok"] is True
    assert len(activities) == 2
    # 外链封面下载失败时仍保留原始 cover，并补一张本地兜底图，保证 coverCache 不空。
    assert by_name["坏封面"]["cover"] == "https://example.com/bad.jpg"
    assert by_name["坏封面"]["coverFallback"] is True
    assert ac.normalize_cover_cache(by_name["坏封面"].get("coverCache", ""))
    assert by_name["好封面"]["coverCache"] == "0123456789abcdef01234567.jpg"
    assert by_name["好封面"]["coverFallback"] is False


# ==================== 存储读写 ====================


def test_store_roundtrip_and_corrupt_fallback(activity_calendar, tmp_path):
    ac = activity_calendar
    now = _now()
    store = {
        "version": 1,
        "lastSyncAt": ac.iso(now),
        "sync": {"lastAt": ac.iso(now), "ok": True, "message": "ok", "total": 1},
        "activities": [
            _entry(ac, key="ys:A", game="ys", name="A", start=now, end=now + timedelta(days=2)),
            {"externalKey": "", "game": "ys", "name": "脏数据", "endAt": "bad"},
        ],
    }
    ac.save_store(tmp_path, store)
    loaded = ac.load_store(tmp_path)
    assert loaded["lastSyncAt"] == ac.iso(now)
    assert loaded["sync"]["ok"] is True
    assert len(loaded["activities"]) == 1
    assert loaded["activities"][0]["externalKey"] == "ys:A"

    (tmp_path / ac.STORE_FILENAME).write_text("{not json", encoding="utf-8")
    fallback = ac.load_store(tmp_path)
    assert fallback["activities"] == []
    assert fallback["lastSyncAt"] is None

    missing = ac.load_store(tmp_path / "missing")
    assert missing == ac.new_store()


def test_save_store_is_valid_json_without_leftover_tmp(activity_calendar, tmp_path):
    ac = activity_calendar
    ac.save_store(tmp_path, ac.new_store())
    raw = json.loads((tmp_path / ac.STORE_FILENAME).read_text(encoding="utf-8"))
    assert raw["version"] == ac.STORE_VERSION
    assert raw["activities"] == []
    assert sorted(p.name for p in tmp_path.iterdir()) == [ac.STORE_FILENAME]


def test_parse_sra_payload_does_not_use_version_cover_as_activity_cover(activity_calendar):
    ac = activity_calendar
    payload = {
        "cover": "https://example.com/version.jpg",
        "activities": [
            {
                "name": "有独立配图",
                "startTime": "2026-12-01T04:00:00",
                "endTime": "2027-01-01T03:59:59",
                "cover": "https://example.com/own.jpg",
            },
            {
                "name": "缺配图",
                "startTime": "2026-12-02T04:00:00",
                "endTime": "2027-01-02T03:59:59",
            },
        ],
    }
    entries = ac.parse_sra_payload(payload, source="ys", now=_now())
    by_name = {row["name"]: row for row in entries}
    assert by_name["有独立配图"]["cover"] == "https://example.com/own.jpg"
    assert by_name["有独立配图"]["coverFallback"] is False
    assert by_name["缺配图"]["cover"] == ""
    assert by_name["缺配图"]["coverFallback"] is False


def test_sync_activities_cover_fallback_chain(activity_calendar, tmp_path, monkeypatch):
    ac = activity_calendar
    now = _now()
    shared = {
        "startTime": "2026-12-21T04:00:00",
        "endTime": "2027-01-10T03:59:59",
    }

    async def fake_fetch(code: str):
        if code == "ww":
            return {
                "versionCover": "https://example.com/ww-version.jpg",
                "activities": [{"name": "测试版本活动甲", **shared}],
            }
        if code == "end":
            return {
                "activities": [
                    {
                        "name": "测试游戏池甲",
                        "cover": "https://example.com/end-own.jpg",
                        **shared,
                    },
                    {"name": "测试游戏池乙", **shared},
                ]
            }
        if code == "ba":
            return {"activities": [{"name": "测试通用兜底", **shared}]}
        if code == "azurlane":
            return {"activities": [{"name": "测试碧蓝兜底", **shared}]}
        return {"activities": []}

    async def fake_cache_cover(url: object, cache_dir: object) -> str:
        return "0123456789abcdef01234567.jpg"

    monkeypatch.setattr(ac, "cache_cover", fake_cache_cover)
    activities, outcome = asyncio.run(
        ac.sync_activities(
            ["ww", "end", "ba", "azurlane"], [], now, fetch=fake_fetch, cache_dir=tmp_path
        )
    )
    by_name = {row["name"]: row for row in activities}
    assert outcome["ok"] is True

    # 1) 当前游戏版本官方宣传图优先作为兜底。
    assert by_name["测试版本活动甲"]["cover"] == "https://example.com/ww-version.jpg"
    assert by_name["测试版本活动甲"]["coverFallback"] is True
    assert by_name["测试版本活动甲"]["coverCache"] == "0123456789abcdef01234567.jpg"

    # 2) 没有版本封面时，借用同游戏其它活动的真实配图。
    assert by_name["测试游戏池乙"]["cover"] == "https://example.com/end-own.jpg"
    assert by_name["测试游戏池乙"]["coverFallback"] is True
    assert by_name["测试游戏池乙"]["coverCache"] == "0123456789abcdef01234567.jpg"
    assert by_name["测试游戏池甲"]["coverFallback"] is False

    # 3) 版本封面和同游戏池都没有时，使用本地通用兜底图，存在游戏专属宣传图则优先用它。
    generic_cache = by_name["测试通用兜底"].get("coverCache", "")
    azurlane_cache = by_name["测试碧蓝兜底"].get("coverCache", "")
    assert ac.normalize_cover_cache(generic_cache)
    assert ac.normalize_cover_cache(azurlane_cache)
    assert by_name["测试通用兜底"]["coverFallback"] is True
    assert by_name["测试碧蓝兜底"]["coverFallback"] is True
    assert azurlane_cache == ac.cache_static_cover_sync(
        "azurlane-version-promo.jpg", tmp_path
    )
    assert azurlane_cache != generic_cache


def test_azurlane_cover_score_filters_icons_videos_and_unrelated_date_images(
    activity_calendar,
):
    ac = activity_calendar
    name = "「冬日赠礼」"
    page = "2026年12月18日维护公告"
    good = {
        "title": "「冬日赠礼」活动预告图",
        "url": "https://example.com/winter.jpg",
        "width": 1200,
        "height": 600,
        "mime": "image/jpeg",
        "source": "date",
    }
    assert ac._azurlane_cover_score(name, page, good) > 0
    bad_candidates = [
        {"title": "「冬日赠礼」头像", "width": 128, "height": 128, "source": "date"},
        {"title": "「冬日赠礼」表情包", "width": 800, "height": 450, "source": "date"},
        {"title": "「冬日赠礼」pv封面", "width": 1280, "height": 720, "source": "search"},
        {"title": "「其它活动」预告图", "width": 1200, "height": 600, "source": "date"},
        {"title": "「冬日赠礼」预告图", "width": 280, "height": 160, "source": "date"},
    ]
    for candidate in bad_candidates:
        assert ac._azurlane_cover_score(name, page, candidate) <= -9000


def test_azurlane_version_cover_prefers_large_promo_and_fallback_index(
    activity_calendar, monkeypatch
):
    ac = activity_calendar
    page = "2026年12月18日维护公告"
    promo = {
        "title": "版本更新主视觉",
        "url": "https://example.com/promo.jpg",
        "width": 1600,
        "height": 900,
        "mime": "image/jpeg",
        "source": "date",
    }
    date_files = {
        page: [
            {
                "title": "活动头像",
                "url": "https://example.com/icon.jpg",
                "width": 128,
                "height": 128,
                "mime": "image/jpeg",
                "source": "date",
            },
            {
                "title": "活动主视觉",
                "url": "https://example.com/vertical.jpg",
                "width": 800,
                "height": 1200,
                "mime": "image/jpeg",
                "source": "date",
            },
            promo,
        ]
    }
    assert ac._azurlane_version_cover(page, date_files, {page: []}) == promo["url"]

    monkeypatch.setattr(ac, "_azurlane_page_images", lambda base_page, cache: [])
    monkeypatch.setattr(ac, "_azurlane_date_files", lambda prefix, cache: date_files[page])
    monkeypatch.setattr(ac, "_azurlane_search_files", lambda query, cache: [])
    fallback_indices: set[int] = set()
    covers = ac._azurlane_resolve_covers(
        [{"name": "神秘新活动", "page": page}], fallback_indices
    )
    assert covers == [promo["url"]]
    assert fallback_indices == {0}


def test_match_title_cover_and_static_cover_fallback(activity_calendar, tmp_path):
    ac = activity_calendar
    covers = {
        ac._title_key("「晶石如林生长之地」时限内完成探索任务，可额外获得原石*400奖励"): "https://example.com/a.jpg",
        ac._title_key("「留馈纪行」活动说明"): "https://example.com/b.jpg",
        ac._title_key("「七圣召唤」铸境研炼：奕思巧战"): "https://example.com/c.jpg",
    }
    assert (
        ac._match_title_cover(
            {"name": "「晶石如林生长之地」区域探索限时奖励"}, covers
        )
        == "https://example.com/a.jpg"
    )
    assert (
        ac._match_title_cover({"name": "「留馈纪行」"}, covers)
        == "https://example.com/b.jpg"
    )
    assert (
        ac._match_title_cover(
            {"name": "「七圣召唤」铸境研炼：奕思巧战"}, covers
        )
        == "https://example.com/c.jpg"
    )
    assert ac._match_title_cover({"name": "幻想真境剧诗•火水岩"}, covers) == ""
    assert ac._match_static_cover({"game": "ys", "name": "幻想真境剧诗•火水岩"}) == "ys-theater.jpg"
    assert ac._match_static_cover({"game": "sr", "name": "混沌回忆•漆黑残响"}) == "sr-moc.jpg"

    cached = ac.cache_static_cover_sync("ys-theater.jpg", tmp_path)
    assert ac.normalize_cover_cache(cached) == cached
    assert (tmp_path / cached).is_file()


def test_trim_biligame_activity_frame_removes_window_border(activity_calendar):
    pytest = __import__("pytest")
    Image = pytest.importorskip("PIL.Image")
    from io import BytesIO

    ac = activity_calendar
    image = Image.new("RGB", (690, 320), (59, 59, 59))
    from PIL import ImageDraw

    draw = ImageDraw.Draw(image)
    draw.rectangle((4, 14, 685, 315), fill=(230, 230, 230))
    draw.rectangle((7, 17, 682, 312), fill=(120, 150, 180))
    buffer = BytesIO()
    image.save(buffer, "PNG")
    trimmed = ac._trim_biligame_activity_frame(buffer.getvalue())
    result = Image.open(BytesIO(trimmed)).convert("RGB")
    assert result.size == (676, 296)
    assert result.getpixel((0, 0)) == (120, 150, 180)
    assert result.getpixel((result.width - 1, result.height - 1)) == (120, 150, 180)


def test_cover_cache_names_and_prune(activity_calendar, tmp_path):
    ac = activity_calendar
    now = _now()
    assert ac.normalize_cover_cache("0123456789abcdef01234567.jpg") == "0123456789abcdef01234567.jpg"
    assert ac.normalize_cover_cache("../evil.jpg") == ""
    assert ac.normalize_cover_cache("not-a-hash.png") == ""
    assert ac.cover_media_type("0123456789abcdef01234567.webp") == "image/webp"
    assert ac.cover_file_path(tmp_path, "../evil.jpg") is None

    cover_dir = ac.cover_cache_dir(tmp_path)
    cover_dir.mkdir(parents=True)
    keep = cover_dir / "0123456789abcdef01234567.jpg"
    stale = cover_dir / "111111111111111111111111.png"
    keep.write_bytes(b"x")
    stale.write_bytes(b"y")
    entry = _entry(ac, key="ys:A", game="ys", name="A", start=now, end=now + timedelta(days=2))
    entry["coverCache"] = keep.name
    ac.save_store(tmp_path, {"activities": [entry]})
    assert keep.exists()
    assert not stale.exists()
    loaded = ac.load_store(tmp_path)
    assert loaded["activities"][0]["coverCache"] == keep.name


def test_activity_notification_sends_one_caption_plus_image_payload(
    activity_calendar, monkeypatch
):
    ac = activity_calendar
    now = _now()
    view = {
        "now": ac.iso(now),
        "games": ["ys"],
        "activities": [
            {
                "externalKey": "ys:test",
                "game": "ys",
                "gameLabel": "原神",
                "name": "测试活动",
                "startAt": ac.iso(now - timedelta(days=1)),
                "endAt": ac.iso(now + timedelta(days=2)),
                "coverCache": "",
            }
        ],
        "sync": {},
    }
    image_module = importlib.import_module(f"{ac.__package__}.activity_notify_image")
    monkeypatch.setattr(
        image_module,
        "render_activity_notification_image",
        lambda summary, cover_dir=None: b"\x89PNG\r\n\x1a\n",
    )

    captured = []

    class FakePayload:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class FakeImage:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class FakeDispatch:
        succeeded = ("qq",)
        attempted = 1
        failed = ()

    class FakeNotify:
        @staticmethod
        async def send_global(payload, **kwargs):
            captured.append((payload, kwargs))
            return FakeDispatch()

    host = types.ModuleType("auto_mas_core")
    notify_module = types.ModuleType("auto_mas_core.notify")
    notify_module.NotifyPayload = FakePayload
    notify_module.NotificationImage = FakeImage
    notify_module.Notify = FakeNotify
    host.notify = notify_module
    monkeypatch.setitem(sys.modules, "auto_mas_core", host)
    monkeypatch.setitem(sys.modules, "auto_mas_core.notify", notify_module)

    result = asyncio.run(ac.send_activity_notification(view))

    assert result["ok"] is True
    assert result["image"] is True
    assert len(captured) == 1
    payload, kwargs = captured[0]
    assert kwargs["include_system"] is False
    assert kwargs["empty_policy"] == "skip"
    assert "完整日程见图片" in payload.text
    assert "测试活动" not in payload.text
    assert "完整日程见图片" in payload.html
    assert '<img src="notify-image://bettermas-activity-summary"' in payload.html
    assert len(payload.images) == 1
    assert payload.images[0].data.startswith(b"\x89PNG")