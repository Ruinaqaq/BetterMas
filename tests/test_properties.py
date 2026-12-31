"""由历史工作任务中遇到的 Bug 归纳出的属性测试（Hypothesis）。

每条属性对应一类曾经复发过的缺陷：
- 签到周期/退避/账本归一化（换日、重试耗尽、中断不算成功）
- 限流 Retry-After 与鉴权错误分类（402/10004、msg/message 双字段、UA 风控页）
- 活动日历去重合并、封面打分过滤图标/视频、源间匹配对称性
- 录屏配置归一化与自动清理（时间/容量模式、受保护文件）
- QQ 指令别名解析、长文本切分、敏感 ID 脱敏
- 日志汇总天数边界、拾取名称清洗、材料聚合
- 分辨率规则解析与注册表值编解码、插件服务让位、宿主模拟器进程选择
- 配置迁移幂等性
"""

from __future__ import annotations

import copy
import importlib
import json
import logging
import math
import os
import re
import sys
import tempfile
import types
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas"
UTC8 = timezone(timedelta(hours=8))


@pytest.fixture(scope="module")
def pm():
    fake = types.ModuleType("auto_mas_core")
    fake.__path__ = []
    fake.PLUGIN_API_VERSION = "6"
    host_mod = types.ModuleType("auto_mas_core.host")
    host_mod.__path__ = []
    utils_mod = types.ModuleType("auto_mas_core.host.utils")

    class ProcessRunner:
        pass

    utils_mod.ProcessRunner = ProcessRunner
    utils_mod.get_logger = lambda name: logging.getLogger(name)
    utils_mod.is_remote_request = lambda: False
    utils_mod.process_platform = types.SimpleNamespace(
        platform_process=types.SimpleNamespace(open_protocol=lambda *_a, **_k: None)
    )
    host_mod.utils = utils_mod
    exec_mod = types.ModuleType("auto_mas_core.execution_session")
    exec_mod.is_worker = lambda: False
    fake.host = host_mod
    fake.execution_session = exec_mod

    pkg_name = "_bettermas_properties_testpkg"
    stubs = {
        "auto_mas_core": fake,
        "auto_mas_core.host": host_mod,
        "auto_mas_core.host.utils": utils_mod,
        "auto_mas_core.execution_session": exec_mod,
    }
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    package = types.ModuleType(pkg_name)
    package.__path__ = [str(SRC_DIR)]
    sys.modules[pkg_name] = package

    modules = types.SimpleNamespace()
    mapping = {
        "state": "signflow.state",
        "store": "signflow.store",
        "common": "signflow.providers._common",
        "taygedo": "signflow.providers.taygedo",
        "activity": "activity_calendar",
        "recorder": "recorder",
        "qq": "qq_control",
        "log": "log_summary",
        "resolution": "resolution",
        "compat": "service_compat",
        "host_env": "host_env",
    }
    for attr, name in mapping.items():
        setattr(modules, attr, importlib.import_module(f"{pkg_name}.{name}"))
    try:
        import httpx

        modules.httpx = httpx
        yield modules
    finally:
        for name in [n for n in list(sys.modules) if n == pkg_name or n.startswith(pkg_name + ".")]:
            sys.modules.pop(name, None)
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old


# ==================== 签到周期 / 退避 / 账本 ====================


@given(st.one_of(st.none(), st.text(max_size=12), st.integers(-100, 100)))
def test_property_normalize_hhmm_always_valid_and_idempotent(pm, value):
    out = pm.state.normalize_hhmm(value)
    assert re.fullmatch(r"\d{2}:\d{2}", out)
    hour, minute = (int(part) for part in out.split(":"))
    assert 0 <= hour <= 23 and 0 <= minute <= 59
    assert pm.state.normalize_hhmm(out) == out


@given(st.dates(min_value=date(2015, 1, 1), max_value=date(2035, 12, 31)), st.integers(0, 23))
def test_property_period_window_is_24h_and_period_key_roundtrip(pm, day, reset_hour):
    period = day.isoformat()
    start = pm.state.period_start(period, reset_hour)
    end = pm.state.period_end(period, reset_hour)
    assert end - start == timedelta(days=1)
    assert pm.state.period_key(start + timedelta(seconds=1), reset_hour) == period
    assert pm.state.period_key(end - timedelta(seconds=1), reset_hour) == period


@given(
    st.integers(-5, 60),
    st.lists(st.integers(0, 100000), min_size=1, max_size=6).map(lambda t: tuple(sorted(set(t)))),
)
def test_property_backoff_seconds_is_indexed_and_non_decreasing(pm, attempt, table):
    value = pm.state.backoff_seconds(attempt, table)
    expected = table[min(max(attempt - 1, 0), len(table) - 1)]
    assert value == expected
    assert value >= 0
    assert pm.state.backoff_seconds(attempt + 1, table) >= value


_json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-1000000, 1000000) | st.text(max_size=12),
    lambda children: st.lists(children, max_size=3)
    | st.dictionaries(st.text(max_size=8), children, max_size=3),
    max_leaves=12,
)


@given(_json_values)
def test_property_normalize_store_is_idempotent_and_safe(pm, raw):
    once = pm.store.normalize_store(raw)
    assert once["version"] == pm.store.STORE_VERSION
    assert all(key.strip() for key in once["targets"])
    twice = pm.store.normalize_store(copy.deepcopy(once))
    assert twice == once


@given(_json_values, st.integers(1, 10))
def test_property_normalize_record_bounds_and_state_membership(pm, raw, max_attempts):
    record = pm.store.normalize_record(raw, max_attempts=max_attempts)
    if record is None:
        return
    assert record["state"] in pm.store.STATES
    assert 1 <= record["maxAttempts"] <= 10
    assert record["attempt"] >= 0
    assert len(record["error"]) <= pm.store.MAX_ERROR_LENGTH


# ==================== 限流 / 鉴权分类 ====================


@given(st.one_of(st.none(), st.text(max_size=20), st.integers(0, 86400).map(str)))
def test_property_parse_retry_after_never_negative(pm, value):
    parsed = pm.common.parse_retry_after(value)
    assert parsed is None or parsed >= 0


@given(st.integers(0, 86400), st.integers(0, 10))
def test_property_rate_limit_delay_uses_retry_after(pm, seconds, attempt):
    response = pm.httpx.Response(429, headers={"Retry-After": str(seconds)})
    assert pm.common.rate_limit_delay(response, attempt) == float(seconds)


@given(
    st.sampled_from(
        [
            ("risk", "100", "风控"),
            ("risk", "1", "安全验证"),
            ("risk", "1", "CAPTCHA"),
            ("rate", "429", "ok"),
            ("rate", "-429", "ok"),
            ("rate", "1", "请求过于频繁"),
            ("rate", "1", "rate limit exceeded"),
            ("auth", "401", "未授权"),
            ("auth", "402", "失败"),
            ("auth", "403", "失败"),
            ("auth", "10004", "失败"),
            ("auth", "22", "失败"),
            ("auth", "1", "请先登录"),
            ("auth", "1", "账号已失效"),
            ("other", "500", "server error"),
            ("other", "0", "bad request"),
        ]
    ),
    st.sampled_from(["msg", "message"]),
    st.text(alphabet="abcXYZ0123：: _-", max_size=8),
)
def test_property_taygedo_api_error_classification(pm, case, field, noise):
    category, code, text = case
    data = {"code": code, field: f"{text}{noise}"}
    response = pm.httpx.Response(400)
    error = pm.taygedo._api_error("步骤", response, data)
    expected = {
        "risk": pm.taygedo._RiskError,
        "rate": pm.taygedo._RateLimitError,
        "auth": pm.taygedo._AuthError,
        "other": pm.taygedo._ApiError,
    }[category]
    assert isinstance(error, expected)


@given(
    st.dictionaries(st.text(min_size=1, max_size=6), _json_values, max_size=3),
    st.integers(200, 299),
)
def test_property_ua_block_check_never_flags_valid_json_2xx(pm, payload, status):
    response = pm.httpx.Response(status, text=json.dumps(payload))
    assert pm.common.looks_like_ua_block(response) is False


def test_property_ua_block_check_flags_html_and_server_errors(pm):
    assert pm.common.looks_like_ua_block(pm.httpx.Response(403, text="<html>blocked</html>"))
    assert pm.common.looks_like_ua_block(pm.httpx.Response(502, text=""))
    assert pm.common.looks_like_ua_block(pm.httpx.Response(429, text="slow down")) is False


# ==================== 活动日历 ====================


@st.composite
def _activity(draw, keys=("k1", "k2", "k3")):
    key = draw(st.sampled_from(keys))
    game = draw(st.sampled_from(["ys", "sr", "zzz"]))
    name = draw(st.sampled_from(["活动A", "活动B", "版本更新", "夏日活动"]))
    base = datetime(2026, 1, 1, tzinfo=UTC8)
    end = base + timedelta(days=draw(st.integers(-10, 60)))
    start = end - timedelta(days=draw(st.integers(-5, 20)))
    raw = {
        "externalKey": key,
        "game": game,
        "name": name,
        "endAt": end.isoformat(),
        "startAt": start.isoformat() if draw(st.booleans()) else None,
    }
    if draw(st.booleans()):
        raw["cover"] = draw(st.sampled_from(["", "https://example.com/c.jpg"]))
    return raw


@given(st.lists(_activity(), max_size=8))
def test_property_normalize_activities_dedupes_sorts_and_is_idempotent(pm, raw):
    once = pm.activity.normalize_activities(raw)
    keys = [item["externalKey"] for item in once]
    assert len(keys) == len(set(keys))
    assert once == sorted(once, key=lambda row: (row["endAt"], row["name"], row["game"]))
    assert pm.activity.normalize_activities(copy.deepcopy(once)) == once


@given(st.one_of(st.text(max_size=30), st.lists(st.text(max_size=10), max_size=5)))
def test_property_parse_games_is_canonical_subset_without_duplicates(pm, value):
    result = pm.activity.parse_games(value)
    canonical = [code for code, _ in pm.activity.SRA_GAMES]
    assert len(result) == len(set(result))
    assert all(code in canonical for code in result)
    assert result == [code for code in canonical if code in result]


@given(st.one_of(st.integers(-1000, 1000), st.text(max_size=8), st.none()))
def test_property_clamp_interval_hours_bounded(pm, value):
    result = pm.activity.clamp_interval_hours(value)
    assert pm.activity.MIN_INTERVAL_HOURS <= result <= pm.activity.MAX_INTERVAL_HOURS


@given(
    st.sampled_from(("头像", "表情", "小图标", "剧情图标", "视频", "pv封面", "实况")),
    st.integers(0, 2000),
    st.integers(0, 1200),
)
def test_property_azurlane_cover_score_rejects_icon_and_video_titles(pm, word, width, height):
    candidate = {
        "title": f"{word}示例",
        "url": "https://example.com/a.jpg",
        "width": width,
        "height": height,
        "mime": "image/jpeg",
        "source": "page",
    }
    assert pm.activity._azurlane_cover_score("活动", "活动专题", candidate) == -9999.0


@given(st.integers(0, 400), st.integers(0, 400), st.sampled_from(["image/jpeg", "image/svg+xml", "image/gif"]))
def test_property_azurlane_cover_score_rejects_tiny_or_svg(pm, width, height, mime):
    candidate = {
        "title": "海报",
        "url": "https://example.com/a.jpg",
        "width": width,
        "height": height,
        "mime": mime,
        "source": "page",
    }
    score = pm.activity._azurlane_cover_score("活动", "活动", candidate)
    if mime == "image/svg+xml" or width < 300 or height < 150:
        assert score == -9999.0


@st.composite
def _two_activities(draw):
    def one():
        base = datetime(2026, 1, 1, tzinfo=UTC8)
        end = base + timedelta(days=draw(st.integers(-5, 30)))
        start = end - timedelta(days=draw(st.integers(0, 10)))
        return {
            "name": draw(st.sampled_from(["夏日活动", "夏日活动纪念", "版本更新", "其他", "a b", "AB"])),
            "startTime": start.isoformat(),
            "endTime": end.isoformat(),
        }

    return one(), one()


@given(_two_activities())
def test_property_activity_match_and_overlap_are_symmetric(pm, pair):
    first, second = pair
    assert pm.activity._activities_overlap(first, second) == pm.activity._activities_overlap(second, first)
    assert (pm.activity._find_same_activity([first], second) == 0) == (
        pm.activity._find_same_activity([second], first) == 0
    )


# ==================== 录屏 ====================


@given(
    st.one_of(
        st.integers(-10000, 10000),
        st.floats(allow_nan=True, allow_infinity=True),
        st.text(max_size=10),
        st.booleans(),
        st.none(),
    )
)
def test_property_recorder_normalizers_return_allowed_options(pm, value):
    fps = pm.recorder.normalize_fps(value)
    buffer = pm.recorder.normalize_buffer_seconds(value)
    mode = pm.recorder.normalize_capture_mode(value)
    assert fps in pm.recorder.FPS_OPTIONS
    assert buffer in pm.recorder.BUFFER_SECONDS_OPTIONS
    assert mode in pm.recorder.CAPTURE_MODES
    assert pm.recorder.normalize_fps(fps) == fps
    assert pm.recorder.normalize_buffer_seconds(buffer) == buffer
    assert pm.recorder.normalize_capture_mode(mode) == mode


@given(st.floats(allow_nan=False, allow_infinity=False, width=32))
def test_property_buffer_seconds_picks_nearest_tie_to_larger(pm, value):
    chosen = pm.recorder.normalize_buffer_seconds(value)
    options = pm.recorder.BUFFER_SECONDS_OPTIONS
    expected = min(options, key=lambda option: (abs(option - value), -option))
    assert chosen == expected


@given(st.text(max_size=80))
def test_property_safe_recording_reason_is_filename_safe(pm, text):
    reason = pm.recorder._safe_recording_reason(text)
    assert len(reason) <= 24
    assert re.fullmatch(r"[0-9A-Za-z\u4e00-\u9fff_-]*", reason)
    assert pm.recorder._safe_recording_reason(reason) == reason


@settings(max_examples=30, deadline=None)
@given(
    st.lists(
        st.tuples(st.integers(0, 1000), st.integers(0, 9), st.booleans()),
        min_size=1,
        max_size=4,
    ),
    st.integers(1, 5),
)
def test_property_prune_recordings_time_mode_only_deletes_expired_unprotected(pm, specs, retention_days):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        now = 1_000_000.0
        cutoff = now - retention_days * 86400
        files = []
        for index, (age_days, size_tag, protected) in enumerate(specs):
            path = folder / f"replay_{index}.mp4"
            path.write_bytes(b"x" * (size_tag + 1))
            mtime = now - age_days * 86400
            os.utime(path, (mtime, mtime))
            files.append((path, mtime, protected))
        unrelated = folder / "notes.txt"
        unrelated.write_bytes(b"keep")
        os.utime(unrelated, (now - 1000 * 86400, now - 1000 * 86400))
        protected_paths = tuple(path for path, _mtime, protected in files if protected)
        deleted = pm.recorder.prune_recordings(
            folder, mode="time", retention_days=retention_days, now=now, protected=protected_paths
        )
        expected_deleted = {
            path for path, mtime, protected in files
            if mtime < cutoff and not protected and path not in protected_paths
        }
        assert set(deleted) == expected_deleted
        assert unrelated.exists()
        for path, _mtime, _protected in files:
            if path in expected_deleted:
                assert not path.exists()
            else:
                assert path.exists()


@settings(max_examples=30, deadline=None)
@given(
    st.lists(
        st.tuples(st.integers(1, 500), st.integers(0, 20), st.booleans()),
        min_size=1,
        max_size=5,
    ),
    st.integers(1, 1200),
)
def test_property_prune_recordings_size_mode_deletes_oldest_until_within_limit(pm, specs, max_bytes):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        base_time = 2_000_000.0
        entries = []
        for index, (size, order, protected) in enumerate(specs):
            path = folder / f"replay_{index}.mp4"
            path.write_bytes(b"x" * size)
            mtime = base_time + order * 10 + index
            os.utime(path, (mtime, mtime))
            entries.append((path, size, mtime, protected))
        unrelated = folder / "keep.txt"
        unrelated.write_bytes(b"z" * 5000)
        protected_paths = tuple(path for path, _size, _mtime, protected in entries if protected)
        deleted = pm.recorder.prune_recordings(
            folder, mode="size", max_bytes=max_bytes, protected=protected_paths
        )
        ordered = sorted(entries, key=lambda item: (item[2], item[0].name.lower()))
        total = sum(size for _path, size, _mtime, _protected in entries)
        expected_deleted = set()
        for path, size, _mtime, _protected in ordered:
            if total <= max_bytes:
                break
            if path in protected_paths:
                continue
            expected_deleted.add(path)
            total -= size
        assert set(deleted) == expected_deleted
        assert unrelated.exists()
        remaining = sum(path.stat().st_size for path in folder.iterdir() if path.name.startswith("replay_"))
        assert remaining == total


# ==================== QQ 指令 ====================


@given(st.text(max_size=80), st.integers(3, 60))
def test_property_split_qq_text_respects_limit_and_keeps_non_whitespace_chars(pm, text, limit):
    chunks = pm.qq.split_qq_text(text, limit)
    stripped = text.strip()
    if not stripped:
        assert chunks == []
        return
    assert chunks
    assert all(chunk and len(chunk) <= limit for chunk in chunks)
    joined = "".join(chunks)
    expected = "".join(stripped.splitlines())
    assert Counter(ch for ch in joined if ch not in "\r\n") == Counter(
        ch for ch in expected if ch not in "\r\n"
    )


@given(
    st.sampled_from(["状态", "任务", "队列", "脚本", "插件", "日志", "帮助", "status", "tasks", "plugins", "log", "help"]),
    st.integers(0, 3),
    st.booleans(),
    st.text(alphabet=" \t", max_size=3),
)
def test_property_qq_query_command_tolerates_slashes_case_and_whitespace(pm, command, slashes, upper, space):
    base = pm.qq.parse_qq_query_command(command)
    assume(base is not None)
    variant = "/" * slashes + (command.upper() if upper else command) + space
    assert pm.qq.parse_qq_query_command(variant) == base


@given(st.text(min_size=1, max_size=30))
def test_property_mask_id_never_exposes_middle_and_is_deterministic(pm, value):
    trimmed = value.strip()
    masked = pm.qq._mask_id(value)
    assert pm.qq._mask_id(value) == masked
    if not trimmed:
        assert masked == ""
    elif len(trimmed) <= 8:
        assert masked == "*" * len(trimmed)
    else:
        assert masked == f"{trimmed[:4]}…{trimmed[-4:]}"
        assert masked != trimmed


# ==================== 日志汇总 ====================


@given(st.one_of(st.integers(-1000, 1000), st.text(max_size=8), st.none(), st.floats(allow_nan=False, allow_infinity=False)))
def test_property_log_clamp_days_bounded(pm, value):
    days = pm.log._clamp_days(value)
    assert 1 <= days <= pm.log.MAX_DAYS


@given(
    st.sampled_from([("\"", "\""), ("'", "'"), ("“", "”"), ("「", "」"), ("『", "』"), ("【", "】"), ("《", "》")]),
    st.text(alphabet="abcXYZ0123 _-中文", max_size=12),
)
def test_property_clean_pickup_name_strips_wrapping_quotes(pm, pair, inner):
    open_q, close_q = pair
    assume(open_q not in inner and close_q not in inner)
    wrapped = open_q + inner + close_q
    assert pm.log._clean_pickup_name(wrapped) == inner.strip()
    cleaned = pm.log._clean_pickup_name(inner)
    assert pm.log._clean_pickup_name(cleaned) == cleaned


@given(st.text(max_size=40))
def test_property_log_format_to_regex_always_compiles(pm, fmt):
    re.compile(pm.log._format_to_regex(fmt))


@given(
    st.lists(
        st.lists(
            st.tuples(
                st.sampled_from(["材料A", "材料B", "兑换码", " 材料A ", ""]),
                st.integers(-3, 5),
            ),
            max_size=4,
        ),
        max_size=5,
    )
)
def test_property_aggregate_materials_sums_only_positive_collectable(pm, item_groups):
    entries = [
        {"script": "s1", "software": "maa", "date": "2026-01-01", "items": [{"name": n, "qty": q} for n, q in group]}
        for group in item_groups
    ]
    result = pm.log._aggregate_materials(entries)
    expected: dict[str, int] = {}
    for group in item_groups:
        for name, qty in group:
            clean = name.strip()
            if not clean or qty <= 0 or clean in pm.log._NON_COLLECT_NAMES:
                continue
            expected[clean] = expected.get(clean, 0) + qty
    assert {item["name"]: item["qty"] for item in result} == expected
    assert [item["qty"] for item in result] == sorted((item["qty"] for item in result), reverse=True)


# ==================== 分辨率 / 宿主环境 / 服务让位 ====================


@given(st.one_of(st.binary(max_size=16), st.text(max_size=16), st.integers(-1000, 1000)))
def test_property_resolution_value_encode_decode_roundtrip(pm, value):
    encoded = pm.resolution._encode_value(value, None)
    assert pm.resolution._decode_value(encoded) == value


@given(st.text(max_size=120))
def test_property_parse_resolution_rules_never_raises_and_is_normalized(pm, text):
    rules, errors = pm.resolution.parse_resolution_rules(text)
    assert isinstance(errors, list)
    folded = [(rule.key.casefold(), rule.process_key.casefold()) for rule in rules]
    assert len(folded) == len(set(folded))
    for rule in rules:
        assert rule.key
        assert pm.resolution._MIN_SIDE <= rule.width <= pm.resolution._MAX_SIDE
        assert pm.resolution._MIN_SIDE <= rule.height <= pm.resolution._MAX_SIDE
        assert rule.mode in {pm.resolution.MODE_WINDOWED, pm.resolution.MODE_FULLSCREEN, pm.resolution.MODE_BORDERLESS}


@given(st.text(min_size=1, max_size=20))
def test_property_journal_key_is_stable_16_hex(pm, path):
    key = pm.resolution.journal_key(path)
    assert re.fullmatch(r"[0-9a-f]{16}", key)
    assert pm.resolution.journal_key(path) == key


@given(st.lists(st.sampled_from(["a.exe", "b.exe", "Lemur.exe", "mumu.exe"]), max_size=4))
def test_property_pick_emulator_process_returns_one_of_candidates(pm, candidates):
    picked = pm.host_env.pick_emulator_process(list(candidates))
    assert (picked == "") if not candidates else (picked in candidates)


def _plugin_record(name: str, *, state=None, enabled=None, provides=()):
    info = types.SimpleNamespace(plugin_name=name, state=state, enabled=enabled)
    plugin_cls = types.SimpleNamespace(provides_services=set(provides))
    return types.SimpleNamespace(info=info, _plugin_cls=plugin_cls)


_DECLARED = {
    "signflow.skland.roles": "skland_roles",
    "signflow.skland.progression": "skland_progression",
    "obs.save_replay": "save_replay",
}


@given(
    st.sampled_from([None, "enabled", "disabled", "enabling", "reloading", "disabling"]),
    st.booleans(),
)
def test_property_signflow_services_always_yield_to_official_plugin(pm, state, in_worker):
    record = _plugin_record("signflow", state=state, enabled=state == "enabled")
    kept = pm.compat.initial_provided_services(
        _DECLARED,
        [record],
        official_installed=in_worker,
        obs_replay_installed=False,
    )
    assert not any(name.startswith("signflow.") for name in kept)
    assert "obs.save_replay" in kept
    resolved = pm.compat.resolve_provided_services(_DECLARED, services=None, plugin_registry=[record])
    assert not any(name.startswith("signflow.") for name in resolved)


@given(st.sampled_from(["enabled", "enabling", "reloading", "disabling", "disabled"]))
def test_property_obs_replay_ownership_follows_official_plugin_state(pm, state):
    record = _plugin_record("obs_replay", state=state)
    resolved = pm.compat.resolve_provided_services(_DECLARED, services=None, plugin_registry=[record])
    if state in pm.compat.OBS_REPLAY_ACTIVE_STATES:
        assert "obs.save_replay" not in resolved
    else:
        assert "obs.save_replay" in resolved


@given(st.booleans())
def test_property_legacy_recorder_only_blocks_obs_when_enabled(pm, enabled):
    record = _plugin_record("light_recorder", enabled=enabled)
    resolved = pm.compat.resolve_provided_services(_DECLARED, services=None, plugin_registry=[record])
    if enabled:
        assert "obs.save_replay" not in resolved
    else:
        assert "obs.save_replay" in resolved
        assert "signflow.skland.roles" in resolved


# ==================== 配置迁移幂等 ====================

_migration_values = st.one_of(
    st.integers(-50, 1000),
    st.floats(allow_nan=False, allow_infinity=False, width=32),
    st.text(max_size=8),
    st.booleans(),
    st.none(),
)


@settings(max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    st.dictionaries(
        st.sampled_from(["Fps", "BufferSeconds", "AutoOnStartup", "AutoOnScriptRun", "Unknown"]),
        _migration_values,
        max_size=4,
    )
)
def test_property_plugin_config_migrations_are_idempotent_and_exclusive(plugin_module, raw):
    data = dict(raw)
    recorder_migrated = plugin_module.RecorderFields._migrate_legacy_options(dict(data))
    assert plugin_module.RecorderFields._migrate_legacy_options(dict(recorder_migrated)) == recorder_migrated
    if "Fps" in recorder_migrated:
        assert recorder_migrated["Fps"] in (30, 60, 90, 120)
    if "BufferSeconds" in recorder_migrated:
        assert recorder_migrated["BufferSeconds"] in (60, 180, 300, 600)
    signflow_migrated = plugin_module.SignFlowFields._exclusive_auto_triggers(dict(data))
    assert plugin_module.SignFlowFields._exclusive_auto_triggers(dict(signflow_migrated)) == signflow_migrated
    assert not (
        bool(signflow_migrated.get("AutoOnStartup", True))
        and bool(signflow_migrated.get("AutoOnScriptRun", False))
    )
