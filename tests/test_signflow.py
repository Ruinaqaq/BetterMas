"""signflow 模块单元测试：纯标准库 + pytest，不依赖 auto_mas_core / pydantic。

覆盖：周期换算、账本读写与换日、状态机（成功 / 重试退避 / 等待登录 / 验证码 /
blocked / optional 失败）、崩溃恢复、并发与忙锁、手动重置、账号库加解密、
迁移优先级与幂等、服务层装配。
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import sys
import threading
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas" / "signflow"


@pytest.fixture(scope="module")
def sf():
    """以独立包名加载 signflow 包，避免执行 bettermas/__init__.py 时依赖宿主。"""

    package_name = "_bettermas_signflow_testpkg"
    spec = importlib.util.spec_from_file_location(
        package_name,
        SRC_DIR / "__init__.py",
        submodule_search_locations=[str(SRC_DIR)],
    )
    assert spec is not None and spec.loader is not None
    package = importlib.util.module_from_spec(spec)
    sys.modules[package_name] = package
    spec.loader.exec_module(package)

    modules = types.SimpleNamespace()
    modules.package = package
    modules.state = importlib.import_module(f"{package_name}.state")
    modules.store = importlib.import_module(f"{package_name}.store")
    modules.engine = importlib.import_module(f"{package_name}.engine")
    modules.accounts = importlib.import_module(f"{package_name}.accounts")
    modules.migrate = importlib.import_module(f"{package_name}.migrate")
    modules.providers = importlib.import_module(f"{package_name}.providers")
    modules.service = importlib.import_module(f"{package_name}.service")
    yield modules
    for name in [n for n in list(sys.modules) if n.startswith(package_name)]:
        sys.modules.pop(name, None)


def _utc(year, month, day, hour=0, minute=0, second=0, *, tz):
    return datetime(year, month, day, hour, minute, second, tzinfo=tz)


class Clock:
    """可手动拨动的测试时钟。"""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)


def _settings(sf, *, enabled=True, daily="08:00", reset_hour=4, max_attempts=3):
    return lambda: sf.engine.SignFlowSettings(
        enabled=enabled,
        daily_time=daily,
        reset_hour=reset_hour,
        max_attempts=max_attempts,
    )


# ── state：周期 / 退避 / 结果分类 ────────────────────────────────────────────


def test_period_due_and_backoff(sf):
    state = sf.state
    tz = state.UTC8

    # 重置小时为 4：凌晨 03:30 仍属于前一天周期
    early = _utc(2026, 12, 22, 3, 30, tz=tz)
    assert state.period_key(early, 4) == "2026-12-21"
    assert state.period_key(_utc(2026, 12, 22, 4, 0, tz=tz), 4) == "2026-12-22"

    assert state.due_at("2026-12-21", "08:00", 4) == _utc(2026, 12, 21, 8, 0, tz=tz)
    # 早于重置小时的签到时刻属于次日
    assert state.due_at("2026-12-21", "03:00", 4) == _utc(2026, 12, 22, 3, 0, tz=tz)
    assert state.due_at("2026-12-21", "04:00", 4) == _utc(2026, 12, 21, 4, 0, tz=tz)
    assert state.period_end("2026-12-21", 4) == _utc(2026, 12, 22, 4, 0, tz=tz)

    assert state.normalize_hhmm("7:5") == "07:05"
    assert state.normalize_hhmm("25:99") == "08:00"
    assert state.normalize_hhmm("") == "08:00"
    assert state.clamp_reset_hour(99) == 4
    assert state.clamp_attempts(0) == 1
    assert state.clamp_attempts("x") == 3

    assert state.backoff_seconds(1) == 60
    assert state.backoff_seconds(2) == 300
    assert state.backoff_seconds(3) == 300

    rows = [
        {"key": "a", "status": "success", "optional": False},
        {"key": "b", "status": "failed", "optional": True},
    ]
    assert state.required_failed(rows) == []
    rows[1]["optional"] = False
    assert len(state.required_failed(rows)) == 1
    assert state.count_results(rows) == (1, 2)


# ── store：读写 / 归一化 / 换日 ─────────────────────────────────────────────


def test_store_roundtrip_normalize_and_roll(sf, tmp_path):
    state = sf.state
    store_mod = sf.store
    tz = state.UTC8

    assert store_mod.load_store(tmp_path)["targets"] == {}

    store = store_mod.new_store()
    record = store_mod.new_record("2026-12-21", 3)
    record["state"] = "done"
    record["attempt"] = 1
    record["results"] = [{"key": "sign", "name": "签到", "status": "success"}]
    store["targets"]["u1:demo"] = record
    store_mod.save_store(tmp_path, store)

    loaded = store_mod.load_store(tmp_path)
    saved = loaded["targets"]["u1:demo"]
    assert saved["state"] == "done"
    assert saved["results"][0]["status"] == "success"
    assert saved["maxAttempts"] == 3

    # 损坏文件回退为空账本；脏记录被丢弃
    (tmp_path / store_mod.STORE_FILE).write_text("{broken", encoding="utf-8")
    assert store_mod.load_store(tmp_path)["targets"] == {}
    (tmp_path / store_mod.STORE_FILE).write_text(
        json.dumps(
            {
                "targets": {
                    "good": {"period": "2026-12-21", "state": "weird", "attempt": "x"},
                    "bad": {"state": "done"},
                    "empty": "nope",
                }
            }
        ),
        encoding="utf-8",
    )
    loaded = store_mod.load_store(tmp_path)
    assert list(loaded["targets"]) == ["good"]
    assert loaded["targets"]["good"]["state"] == "pending"
    assert loaded["targets"]["good"]["attempt"] == 0

    # 换日：旧周期压入 history，新周期从 pending 开始
    now = _utc(2026, 12, 22, 0, 10, tz=tz)
    rolled = store_mod.roll_record(saved, "2026-12-22", 3, now)
    assert rolled["period"] == "2026-12-22"
    assert rolled["state"] == "pending"
    assert rolled["attempt"] == 0
    assert rolled["lastSuccessAt"] == saved["lastSuccessAt"]
    assert rolled["history"][-1]["period"] == "2026-12-21"
    assert rolled["history"][-1]["state"] == "done"

    # 同一周期不滚动、不重复记 history
    same = store_mod.roll_record(rolled, "2026-12-22", 3, now)
    assert same["history"] == rolled["history"]
    # 未尝试过的 pending 记录换日不写 history
    fresh = store_mod.roll_record(
        store_mod.new_record("2026-12-21", 3), "2026-12-22", 3, now
    )
    assert fresh["history"] == []


# ── engine：状态机全路径 ────────────────────────────────────────────────────


def _make_engine(sf, tmp_path, clock, targets, runners=None, settings=None):
    return sf.engine.SignFlowEngine(
        tmp_path,
        targets_provider=lambda: list(targets),
        runners=runners or {},
        settings_provider=settings or _settings(sf),
        clock=clock,
    )


def test_engine_due_success_and_force_rerun(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 7, 59, tz=tz))
    calls: list[str] = []

    async def runner(target):
        calls.append(target.id)
        return sf.state.Outcome(
            results=[
                sf.state.GameResult(
                    key="sign", name="签到", status=state.RESULT_SUCCESS, reward="摩拉x100"
                )
            ]
        )

    target = sf.state.Target(
        id="u1:demo",
        name="演示账号",
        provider="demo",
        account_uid="u1",
        account_name="演示账号",
    )
    engine = _make_engine(
        sf, tmp_path, clock, [target], runners={"demo": runner}
    )

    async def scenario():
        assert await engine.run_due() == 0
        snap = await engine.snapshot()
        assert snap["targets"][0]["state"] == state.STATE_PENDING
        # 未显式指定 time 的内置目标不再按每日时刻自动执行
        assert snap["targets"][0]["dueAt"] is None
        assert snap["nextDueIn"] is None

        clock.advance(seconds=60)
        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        snap = await engine.snapshot()
        view = snap["targets"][0]
        assert view["state"] == state.STATE_DONE
        assert view["attempt"] == 1
        assert view["results"][0]["status"] == "success"
        assert view["lastSuccessAt"] == "2026-12-22T08:00:00+08:00"
        assert snap["summary"]["done"] == 1
        assert snap["summary"]["total"] == 1
        assert snap["nextDueIn"] is None
        assert (tmp_path / "state.json").is_file()

        # 已完成：run_due 不再触发；run_target 不 force 也不触发
        assert await engine.run_due() == 0
        record = await engine.run_target("u1:demo")
        assert record["state"] == state.STATE_DONE
        assert len(calls) == 1

        # force 重跑
        record = await engine.run_target("u1:demo", force=True)
        assert record["state"] == state.STATE_DONE
        assert record["attempt"] == 2
        assert len(calls) == 2

        with pytest.raises(KeyError):
            await engine.run_target("missing")

    asyncio.run(scenario())


def test_engine_retry_backoff_and_exhaustion(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    calls: list[int] = []

    async def runner(target):
        calls.append(1)
        raise sf.state.SignError("网络波动", code=state.ERR_NETWORK, retryable=True)

    target = sf.state.Target(id="u1:demo", provider="demo", account_uid="u1")
    engine = _make_engine(sf, tmp_path, clock, [target], runners={"demo": runner})

    async def scenario():
        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        record = (await engine.snapshot())["targets"][0]
        assert record["state"] == state.STATE_FAILED
        assert record["attempt"] == 1
        assert record["errorCode"] == "network"
        assert record["nextRetryAt"] == "2026-12-22T08:01:00+08:00"
        assert engine.seconds_to_next_due() == pytest.approx(60.0)

        # 退避未到：不触发
        clock.advance(seconds=30)
        assert await engine.run_due() == 0

        # 第 2 次失败：退避 300 秒
        clock.advance(seconds=30)
        assert await engine.run_due() == 1
        await engine.wait_idle()
        record = (await engine.snapshot())["targets"][0]
        assert record["attempt"] == 2
        assert record["nextRetryAt"] == "2026-12-22T08:06:00+08:00"

        # 第 3 次失败：次数耗尽，不再自动重试
        clock.advance(seconds=300)
        assert await engine.run_due() == 1
        await engine.wait_idle()
        record = (await engine.snapshot())["targets"][0]
        assert record["state"] == state.STATE_FAILED
        assert record["attempt"] == 3
        assert record["nextRetryAt"] is None
        assert engine.seconds_to_next_due() is None

        clock.advance(seconds=600)
        assert await engine.run_due() == 0
        assert len(calls) == 3

    asyncio.run(scenario())


def test_engine_waiting_login_captcha_and_reset(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    mode = {"value": "auth"}

    async def runner(target):
        if mode["value"] == "auth":
            raise sf.state.SignError("登录已过期", code=state.ERR_AUTH)
        if mode["value"] == "risk":
            return sf.state.Outcome(
                results=[
                    sf.state.GameResult(
                        key="sign",
                        name="米游社签到",
                        status=state.RESULT_RISK,
                        reason="触发人机验证",
                    )
                ]
            )
        return sf.state.Outcome(
            results=[sf.state.GameResult(key="sign", status=state.RESULT_SUCCESS)]
        )

    target = sf.state.Target(id="u1:demo", provider="demo", account_uid="u1")
    engine = _make_engine(sf, tmp_path, clock, [target], runners={"demo": runner})

    async def scenario():
        # 登录失效 → waiting(login)，自动触发受 maxAttempts 限制
        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        view = (await engine.snapshot())["targets"][0]
        assert view["state"] == state.STATE_WAITING
        assert view["waitKind"] == state.WAIT_LOGIN
        assert view["waitUntil"] is None
        assert view["attempt"] == 1
        assert engine.seconds_to_next_due() is None
        assert await engine.run_due() == 0

        # 手动重置 → pending，可以再次触发
        reset = await engine.reset_target("u1:demo")
        assert reset["state"] == state.STATE_PENDING
        assert reset["attempt"] == 0
        assert reset["errorCode"] == ""
        assert engine.seconds_to_next_due() is None
        assert await engine.run_due() == 0

        # 风控 → waiting(captcha, waitUntil=周期结束)
        mode["value"] = "risk"
        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        view = (await engine.snapshot())["targets"][0]
        assert view["state"] == state.STATE_WAITING
        assert view["waitKind"] == state.WAIT_CAPTCHA
        assert view["waitUntil"] == "2026-12-23T04:00:00+08:00"
        assert view["errorCode"] == "captcha"
        assert view["attempt"] == 1
        assert await engine.run_due() == 0
        # 风控等待期间 trigger_all 也跳过
        assert await engine.trigger_all() == []

        # 到达周期结束：滚动到新周期 pending，旧周期进 history
        clock.now = _utc(2026, 12, 23, 4, 0, tz=tz)
        mode["value"] = "ok"
        view = (await engine.snapshot())["targets"][0]
        assert view["period"] == "2026-12-23"
        assert view["state"] == state.STATE_PENDING
        assert view["attempt"] == 0
        assert view["history"][-1]["period"] == "2026-12-22"
        assert view["history"][-1]["state"] == state.STATE_WAITING

        # 新周期触发执行成功
        clock.advance(hours=4)
        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        view = (await engine.snapshot())["targets"][0]
        assert view["state"] == state.STATE_DONE

    asyncio.run(scenario())


def test_engine_waiting_login_retry_cap_and_token_update_reset(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    calls: list[str] = []

    async def runner(target):
        calls.append(target.id)
        raise sf.state.SignError("登录已过期", code=state.ERR_AUTH)

    target = sf.state.Target(id="u1:demo", provider="demo", account_uid="u1")
    engine = _make_engine(
        sf,
        tmp_path,
        clock,
        [target],
        runners={"demo": runner},
        settings=_settings(sf, enabled=True, max_attempts=3),
    )

    async def scenario():
        # 连续 trigger_all：每次消耗一次尝试，达到上限转 blocked，不再重复请求平台
        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        first = (await engine.snapshot())["targets"][0]
        assert first["state"] == state.STATE_WAITING
        assert first["waitKind"] == state.WAIT_LOGIN
        assert first["attempt"] == 1

        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        second = (await engine.snapshot())["targets"][0]
        assert second["state"] == state.STATE_WAITING
        assert second["attempt"] == 2

        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        blocked = (await engine.snapshot())["targets"][0]
        assert blocked["state"] == state.STATE_BLOCKED
        assert blocked["errorCode"] == state.ERR_AUTH
        assert blocked["attempt"] == 3
        assert len(calls) == 3

        # 达到上限后再次触发不会请求平台
        assert await engine.trigger_all() == []
        assert await engine.run_due() == 0
        assert len(calls) == 3

        # 更新 Token 后重置该账号的登录失效状态 → 可再次触发
        reset_ids = await engine.reset_account_targets("u1")
        assert reset_ids == ["u1:demo"]
        view = (await engine.snapshot())["targets"][0]
        assert view["state"] == state.STATE_PENDING
        assert view["attempt"] == 0
        assert view["errorCode"] == ""
        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        assert len(calls) == 4

        # 其他账号不受影响
        assert await engine.reset_account_targets("other") == []

    asyncio.run(scenario())


def test_engine_manual_force_false_enabled_and_captcha_guard(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    mode = {"value": "ok"}
    calls: list[str] = []

    async def runner(target):
        calls.append(target.id)
        if mode["value"] == "risk":
            return sf.state.Outcome(
                results=[
                    sf.state.GameResult(
                        key="sign",
                        name="米游社签到",
                        status=state.RESULT_RISK,
                        reason="触发人机验证",
                    )
                ]
            )
        return sf.state.Outcome(
            results=[sf.state.GameResult(key="sign", status=state.RESULT_SUCCESS)]
        )

    target = sf.state.Target(id="u1:demo", provider="demo", account_uid="u1")
    engine = _make_engine(sf, tmp_path, clock, [target], runners={"demo": runner})

    async def scenario():
        # pending 目标：普通手动执行（force=False）可以立即执行
        record = await engine.run_target("u1:demo", force=False)
        assert record["state"] == state.STATE_DONE
        assert len(calls) == 1

        # 已完成：普通手动执行不重跑
        record = await engine.run_target("u1:demo", force=False)
        assert record["state"] == state.STATE_DONE
        assert len(calls) == 1

        # 显式 force 才重跑
        record = await engine.run_target("u1:demo", force=True)
        assert record["state"] == state.STATE_DONE
        assert record["attempt"] == 2
        assert len(calls) == 2

        # 风控等待：force 也不能绕过，需等待周期结束或手动重置
        mode["value"] = "risk"
        await engine.reset_target("u1:demo")
        record = await engine.run_target("u1:demo", force=False)
        view = (await engine.snapshot())["targets"][0]
        assert view["state"] == state.STATE_WAITING
        assert view["waitKind"] == state.WAIT_CAPTCHA
        with pytest.raises(sf.engine.SignFlowBusyError):
            await engine.run_target("u1:demo", force=True)
        assert len(calls) == 3

    asyncio.run(scenario())

    # 总开关关闭：手动触发 / 强制重跑均拒绝，后台 trigger_all 仍为空
    disabled = _make_engine(
        sf,
        tmp_path / "disabled-manual",
        clock,
        [target],
        runners={"demo": runner},
        settings=_settings(sf, enabled=False),
    )

    async def scenario_disabled():
        with pytest.raises(ValueError):
            await disabled.run_target("u1:demo", force=False)
        with pytest.raises(ValueError):
            await disabled.run_target("u1:demo", force=True)
        with pytest.raises(ValueError):
            await disabled.run_all(force=False)
        with pytest.raises(ValueError):
            await disabled.start_target("u1:demo", force=False)
        with pytest.raises(ValueError):
            await disabled.start_all(force=False)
        assert await disabled.trigger_all() == []
        assert len(calls) == 3

    asyncio.run(scenario_disabled())


def test_engine_blocked_optional_and_result_failures(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    target = sf.state.Target(id="u1:demo", provider="demo", account_uid="u1")

    # 1) 未注册 Provider → no_provider，不可重试 → blocked
    engine = _make_engine(sf, tmp_path / "missing", clock, [target], runners={})

    async def scenario_missing():
        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        view = (await engine.snapshot())["targets"][0]
        assert view["state"] == state.STATE_BLOCKED
        assert view["errorCode"] == "no_provider"
        assert view["attempt"] == 1
        assert view["nextRetryAt"] is None
        assert await engine.run_due() == 0

    asyncio.run(scenario_missing())

    # 2) optional 失败不阻塞完成；必需项失败进入重试
    mode = {"value": "optional"}

    async def runner(target):
        if mode["value"] == "optional":
            return sf.state.Outcome(
                results=[
                    sf.state.GameResult(key="sign", status=state.RESULT_SUCCESS),
                    sf.state.GameResult(
                        key="coin",
                        name="米游币任务",
                        status=state.RESULT_FAILED,
                        reason="米游币任务异常",
                        optional=True,
                    ),
                ]
            )
        return sf.state.Outcome(
            results=[
                sf.state.GameResult(key="sign", status=state.RESULT_ALREADY),
                sf.state.GameResult(
                    key="bbs", name="米游社签到", status=state.RESULT_FAILED, reason="超时"
                ),
            ]
        )

    engine2 = _make_engine(
        sf, tmp_path / "mixed", clock, [target], runners={"demo": runner}
    )

    async def scenario_mixed():
        assert await engine2.trigger_all() == ["u1:demo"]
        await engine2.wait_idle()
        view = (await engine2.snapshot())["targets"][0]
        assert view["state"] == state.STATE_DONE
        assert len(view["results"]) == 2
        assert view["results"][1]["optional"] is True
        assert view["results"][1]["status"] == "failed"
        assert view["lastSuccessAt"] is not None

        mode["value"] = "required"
        record = await engine2.run_target(target.id, force=True)
        assert record["state"] == state.STATE_FAILED
        assert record["errorCode"] == "platform"
        assert record["error"] == "超时"
        assert record["nextRetryAt"] is not None

    asyncio.run(scenario_mixed())


def test_engine_interrupted_flag_never_counts_as_success(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    target = sf.state.Target(id="u1:demo", provider="demo", account_uid="u1")

    async def runner(target):
        return sf.state.Outcome(
            results=[
                sf.state.GameResult(
                    key="bbs",
                    name="米游社签到",
                    status=state.RESULT_SKIPPED,
                    reason="账号未绑定",
                    optional=False,
                ),
            ]
        )

    engine = _make_engine(
        sf, tmp_path, clock, [target], runners={"demo": runner}
    )

    async def scenario():
        assert await engine.trigger_all() == ["u1:demo"]
        await engine.wait_idle()
        view = (await engine.snapshot())["targets"][0]
        assert view["state"] == state.STATE_DONE
        # skipped 不算 lastSuccessAt 的“成功”，但整体仍算完成
        assert view["lastSuccessAt"] is None

    asyncio.run(scenario())


def test_engine_recover_running_and_stop_interrupts(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    target = sf.state.Target(id="u1:demo", provider="demo", account_uid="u1")

    # 预置一条「上次运行中崩溃」留下的记录
    store_dir = tmp_path / "recover"
    store_dir.mkdir()
    raw = sf.store.new_store()
    record = sf.store.new_record("2026-12-22", 3)
    record.update(
        {
            "state": "running",
            "attempt": 1,
            "runId": "deadbeef",
            "startedAt": "2026-12-22T07:59:00+08:00",
        }
    )
    raw["targets"]["u1:demo"] = record
    sf.store.save_store(store_dir, raw)

    async def runner(target):
        return sf.state.Outcome(
            results=[sf.state.GameResult(key="sign", status=state.RESULT_SUCCESS)]
        )

    engine = _make_engine(
        sf, store_dir, clock, [target], runners={"demo": runner}
    )
    assert engine.recover() == 1
    loaded = sf.store.load_store(store_dir)["targets"]["u1:demo"]
    assert loaded["state"] == "failed"
    assert loaded["errorCode"] == state.ERR_INTERRUPTED
    assert loaded["nextRetryAt"] == "2026-12-22T08:00:00+08:00"

    async def scenario_recover():
        # 恢复出的 interrupted 记录立即重试（attempt 2）并成功
        assert await engine.run_due() == 1
        await engine.wait_idle()
        view = (await engine.snapshot())["targets"][0]
        assert view["state"] == state.STATE_DONE
        assert view["attempt"] == 2

    asyncio.run(scenario_recover())

    # 停机时取消在途执行并记为 interrupted
    gate = asyncio.Event()
    stop_dir = tmp_path / "stop"
    started = asyncio.Event()

    async def slow_runner(target):
        started.set()
        await gate.wait()
        return sf.state.Outcome(
            results=[sf.state.GameResult(key="sign", status=state.RESULT_SUCCESS)]
        )

    engine2 = _make_engine(
        sf, stop_dir, clock, [target], runners={"demo": slow_runner}
    )

    async def scenario_stop():
        assert await engine2.trigger_all() == ["u1:demo"]
        await asyncio.wait_for(started.wait(), timeout=2)
        await engine2.stop()
        view = (await engine2.snapshot())["targets"][0]
        assert view["state"] == state.STATE_FAILED
        assert view["errorCode"] == state.ERR_INTERRUPTED
        assert view["nextRetryAt"] is not None

    asyncio.run(scenario_stop())
    loaded = sf.store.load_store(stop_dir)["targets"]["u1:demo"]
    assert loaded["state"] == "failed"
    assert loaded["errorCode"] == "interrupted"


def test_engine_concurrency_busy_and_disabled(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    gate = asyncio.Event()
    calls: dict[str, int] = {}

    async def runner(target):
        calls[target.id] = calls.get(target.id, 0) + 1
        await gate.wait()
        return sf.state.Outcome(
            results=[sf.state.GameResult(key="sign", status=state.RESULT_SUCCESS)]
        )

    targets = [
        sf.state.Target(id="u1:demo", provider="demo", account_uid="u1"),
        sf.state.Target(id="u2:demo", provider="demo", account_uid="u2"),
    ]
    engine = _make_engine(
        sf, tmp_path / "busy", clock, targets, runners={"demo": runner}
    )

    async def scenario():
        assert await engine.trigger_all() == ["u1:demo", "u2:demo"]
        await asyncio.sleep(0)
        assert set(engine._inflight) == {"u1:demo", "u2:demo"}

        # 运行中：重复触发被拒绝
        with pytest.raises(sf.engine.SignFlowBusyError):
            await engine.run_target("u1:demo", force=True)
        with pytest.raises(sf.engine.SignFlowBusyError):
            await engine.reset_target("u1:demo")
        assert await engine.run_all(force=True) == []

        gate.set()
        await engine.wait_idle()
        snap = await engine.snapshot()
        assert snap["summary"]["done"] == 2
        assert all(view["attempt"] == 1 for view in snap["targets"])
        assert calls == {"u1:demo": 1, "u2:demo": 1}

    asyncio.run(scenario())

    # 总开关关闭：不巡检、不算 nextDue
    disabled = _make_engine(
        sf,
        tmp_path / "disabled",
        clock,
        targets,
        runners={"demo": runner},
        settings=_settings(sf, enabled=False),
    )

    async def scenario_disabled():
        assert await disabled.trigger_all() == []
        assert await disabled.run_due() == 0
        snap = await disabled.snapshot()
        assert snap["enabled"] is False
        assert snap["nextDueIn"] is None

    asyncio.run(scenario_disabled())


# ── accounts：账号库与凭据编解码 ─────────────────────────────────────────────


class FakeCodec:
    """测试用编解码器：``enc:`` 前缀代表密文。"""

    def protect(self, value: str) -> str:
        text = str(value or "")
        if not text or text.startswith("enc:") or text.startswith("DPAPI:"):
            return text
        return "enc:" + text

    def reveal(self, value: str) -> str:
        text = str(value or "")
        if text.startswith("enc:"):
            return text[len("enc:") :]
        return text


def test_accounts_store_roundtrip_and_public_view(sf, tmp_path):
    accounts = sf.accounts
    codec = FakeCodec()
    store = accounts.AccountsStore(tmp_path, codec=codec)

    record = accounts.AccountRecord(
        uid="u1",
        name="测试账号",
        miyoushe_device_id="device-1",
        game_switches={"miyoushe:zzz": False},
    )
    record.set_token("MiyousheToken", "mi-token")
    store.upsert(record)

    raw_text = store.file_path.read_text(encoding="utf-8")
    raw = json.loads(raw_text)
    assert raw["version"] == accounts.ACCOUNTS_VERSION
    assert raw["accounts"][0]["MiyousheToken"] == "enc:mi-token"
    assert raw["accounts"][0]["MiyousheToken"] != "mi-token"
    assert raw["accounts"][0]["SklandToken"] == ""
    # 米游社设备字段同样加密落盘，不再明文写入 accounts.json
    assert raw["accounts"][0]["miyoushe_device_id"] == "enc:device-1"
    assert '"miyoushe_device_id": "device-1"' not in raw_text

    # 重新加载：Token 还原为明文；公开视图不泄露明文 / 密文
    reloaded = accounts.AccountsStore(tmp_path, codec=codec)
    loaded = reloaded.get("u1")
    assert loaded is not None
    assert loaded.name == "测试账号"
    assert loaded.miyoushe_device_id == "device-1"
    assert loaded.token("MiyousheToken") == "mi-token"
    assert loaded.token("miyoushe_token") == "mi-token"
    assert loaded.token_available()["MiyousheToken"] is True
    assert loaded.token_available()["SklandToken"] is False
    assert loaded.switch("miyoushe:zzz") is False
    assert loaded.switch("miyoushe:other") is True  # 缺失开关默认开启
    public = reloaded.public_list()
    assert public[0]["tokens"] == {
        "SklandToken": False,
        "MiyousheToken": True,
        "CloudGenshinToken": False,
        "KuroToken": False,
        "TaygedoToken": False,
    }
    assert "mi-token" not in json.dumps(public, ensure_ascii=False)
    assert "enc:" not in json.dumps(public, ensure_ascii=False)
    assert "hasDeviceId" in public[0]

    reloaded.set_token("u1", "SklandToken", "sk-token")
    reloaded.set_enabled("u1", False)
    assert reloaded.enabled() == []
    assert reloaded.get("u1").token("SklandToken") == "sk-token"
    assert reloaded.remove("u1") is True
    assert reloaded.count() == 0
    assert reloaded.get("u1") is None

    # 未知凭据字段拒绝；不透明旧密文解密失败时清空并标记，绝不把密文当凭据
    with pytest.raises(ValueError):
        record.token("NotAToken")
    dirty = accounts.AccountRecord.from_storage(
        {"uid": "u2", "MiyousheToken": "DPAPI:opaque"}, codec
    )
    assert dirty is not None
    assert dirty.MiyousheToken == ""
    assert "MiyousheToken" in dirty.credential_errors
    assert "DPAPI:opaque" not in json.dumps(dirty.to_public(), ensure_ascii=False)
    storage = dirty.to_storage(codec)
    # 解密失败的字段在用户重新填写前保留原密文，不能因保存其他字段被擦除
    assert storage["MiyousheToken"] == "DPAPI:opaque"
    assert dirty.token_available()["MiyousheToken"] is False
    dirty.set_token("SklandToken", "sk-new")
    assert dirty.to_storage(codec)["MiyousheToken"] == "DPAPI:opaque"
    dirty.set_token("MiyousheToken", "mi-new")
    assert "MiyousheToken" not in dirty.credential_errors
    assert dirty.to_storage(codec)["MiyousheToken"] == "enc:mi-new"

    # 宿主持久化后触发任意保存（如切换开关 / 改名）仍保留原密文
    base = tmp_path / "preserve_raw"
    raw_store = accounts.AccountsStore(base, codec=codec)
    keep_dirty = accounts.AccountRecord.from_storage(
        {"uid": "u3", "name": "保留密文", "MiyousheToken": "DPAPI:opaque-keep"}, codec
    )
    raw_store.upsert(keep_dirty)
    reloaded_dirty = accounts.AccountsStore(base, codec=codec)
    assert reloaded_dirty.get("u3").credential_errors == {"MiyousheToken"}
    reloaded_dirty.set_enabled("u3", False)
    assert reloaded_dirty.update_name_if_exists("u3", "改名") is True
    persisted = json.loads(raw_store.file_path.read_text(encoding="utf-8"))
    kept = next(row for row in persisted["accounts"] if row["uid"] == "u3")
    assert kept["MiyousheToken"] == "DPAPI:opaque-keep"
    assert kept["name"] == "改名"

    # 宿主加密不可用时失败关闭，绝不静默降级为明文
    def _unavailable():
        raise RuntimeError("host crypto missing")

    original_host_codec = accounts.HostSecretCodec
    accounts.HostSecretCodec = _unavailable
    try:
        with pytest.raises(accounts.CredentialError):
            accounts.default_codec()
    finally:
        accounts.HostSecretCodec = original_host_codec

    # HostSecretCodec 对密文解密失败必须抛 CredentialError，而不是返回密文
    host_codec = accounts.HostSecretCodec.__new__(accounts.HostSecretCodec)
    host_codec._decrypt = lambda value: value  # 模拟 DPAPI 失败时原样返回
    host_codec._looks_like = None
    with pytest.raises(accounts.CredentialError):
        host_codec.reveal("DPAPI:opaque")
    host_codec._decrypt = lambda value: (_ for _ in ()).throw(RuntimeError("boom"))
    with pytest.raises(accounts.CredentialError):
        host_codec.reveal("DPAPI:opaque")

    # macOS 密文前缀同样视为受保护；明文直接返回，即使宿主 decrypt 对明文抛 ValueError
    assert accounts.is_protected("MACOS-KEYCHAIN-V1:abc") is True
    assert accounts.is_protected("DPAPI:abc") is True
    assert accounts.is_protected("plain-token") is False

    def _mac_decrypt(value: str) -> str:
        if value.startswith("MACOS-KEYCHAIN-V1:"):
            return "mac-token"
        raise ValueError("not a macOS secret")

    host_codec._decrypt = _mac_decrypt
    assert host_codec.reveal("mac-plaintext") == "mac-plaintext"
    assert host_codec.reveal("MACOS-KEYCHAIN-V1:abc") == "mac-token"
    host_codec._decrypt = lambda value: (_ for _ in ()).throw(ValueError("bad"))
    with pytest.raises(accounts.CredentialError):
        host_codec.reveal("MACOS-KEYCHAIN-V1:abc")

    # 损坏账号文件先备份为 .corrupt，再从空库重建
    corrupt_path = tmp_path / accounts.ACCOUNTS_FILE
    corrupt_path.write_text("{oops", encoding="utf-8")
    assert accounts.AccountsStore(tmp_path, codec=codec).count() == 0
    backup = tmp_path / (accounts.ACCOUNTS_FILE + ".corrupt")
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == "{oops"
    assert not corrupt_path.exists()


# ── migrate：来源优先级 / 幂等 / 各种来源格式 ────────────────────────────────


def _write_signflow_accounts(path: Path, accounts: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": 1, "accounts": accounts}, ensure_ascii=False),
        encoding="utf-8",
    )


def test_migrate_priority_marker_and_force(sf, tmp_path):
    migrate = sf.migrate
    accounts = sf.accounts
    codec = FakeCodec()

    old_file = tmp_path / "old_data" / "signflow" / "accounts.json"
    _write_signflow_accounts(
        old_file,
        [
            {
                "uid": "35f0df9c50d24b458b7210d30ded5518",
                "name": "米游社号",
                "enabled": True,
                "last_signed_on": "2026-12-21",
                "miyoushe_device_id": "dev-1",
                "miyoushe_device_fp": "fp-1",
                "coin_blocked_on": "",
                "game_switches": {"miyoushe:zzz": False},
                "SklandToken": "",
                "MiyousheToken": "enc:mi",
                "CloudGenshinToken": "",
                "KuroToken": "enc:kuro",
                "TaygedoToken": "",
            }
        ],
    )

    # 同时提供宿主配置来源：signflow 来源优先，不应混入
    class _Group:
        def model_dump(self):
            return {"Name": "宿主号", "Enabled": True, "SklandToken": "enc:sk"}

    class _Entry:
        GameSignAccount = _Group()

    class _Tools:
        GameSign_Accounts = {"host-uid": _Entry()}

    class _HostConfig:
        ToolsConfig = _Tools()

    base = tmp_path / "new" / "signflow"
    store = accounts.AccountsStore(base, codec=codec)

    report = migrate.migrate_accounts(
        base,
        store,
        signflow_accounts_file=old_file,
        host_config=_HostConfig(),
    )
    # 所有来源合并导入：signflow + host-config 都进账号库
    assert report.source == "signflow+host-config"
    assert report.sources == ["signflow", "host-config"]
    assert report.total == 2
    assert report.imported == 2
    assert report.marker_written is True
    assert [row["source"] for row in report.tried] == ["signflow", "host-config"]
    assert migrate.marker_path(base).is_file()

    imported = store.get("35f0df9c50d24b458b7210d30ded5518")
    assert imported is not None
    assert imported.name == "米游社号"
    assert imported.MiyousheToken == "mi"
    assert imported.KuroToken == "kuro"
    assert imported.switch("miyoushe:zzz") is False
    assert store.get("host-uid") is not None
    assert store.count() == 2

    # 幂等：已完成当前版本迁移后，后续启动直接跳过，不再扫描旧来源
    again = migrate.migrate_accounts(
        base, store, signflow_accounts_file=old_file, host_config=_HostConfig()
    )
    assert again.already_done is True
    assert again.source == "signflow+host-config"
    assert again.marker_written is False
    assert again.imported == 0
    assert again.tried == []
    assert store.count() == 2

    # force 重新合并：来源里改过的 Token 覆盖账号库
    _write_signflow_accounts(
        old_file,
        [
            {
                "uid": "35f0df9c50d24b458b7210d30ded5518",
                "name": "米游社号-改名",
                "enabled": False,
                "MiyousheToken": "enc:mi-new",
            }
        ],
    )
    forced = migrate.migrate_accounts(
        base, store, signflow_accounts_file=old_file, force=True
    )
    assert forced.already_done is True
    assert forced.imported == 1
    reloaded = store.get("35f0df9c50d24b458b7210d30ded5518")
    assert reloaded.name == "米游社号-改名"
    assert reloaded.enabled is False
    assert reloaded.MiyousheToken == "mi-new"
    assert reloaded.KuroToken == "kuro"  # 新来源为空时不擦除已有凭据


def test_migrate_does_not_resurrect_deleted_accounts(sf, tmp_path):
    migrate = sf.migrate
    accounts = sf.accounts
    codec = FakeCodec()

    old_file = tmp_path / "old_removed" / "signflow" / "accounts.json"
    _write_signflow_accounts(
        old_file,
        [
            {"uid": "u-keep", "name": "保留号", "MiyousheToken": "enc:mi"},
            {"uid": "u-deleted", "name": "待删除号", "MiyousheToken": "enc:mi2"},
        ],
    )
    base = tmp_path / "new_removed" / "signflow"
    store = accounts.AccountsStore(base, codec=codec)

    first = migrate.migrate_accounts(base, store, signflow_accounts_file=old_file)
    assert first.imported == 2
    assert store.remove("u-deleted") is True
    assert store.get("u-deleted") is None

    # 已完成迁移后默认启动不再扫描，删除的账号当然不会被复活
    again = migrate.migrate_accounts(base, store, signflow_accounts_file=old_file)
    assert again.imported == 0
    assert again.tried == []
    assert store.get("u-deleted") is None
    assert store.get("u-keep") is not None

    # 手动重新扫描（force=True）时，旧来源新增账号仍可接管，但已删除账号不复活
    _write_signflow_accounts(
        old_file,
        [
            {"uid": "u-keep", "name": "保留号", "MiyousheToken": "enc:mi"},
            {"uid": "u-deleted", "name": "待删除号", "MiyousheToken": "enc:mi2"},
            {"uid": "u-new", "name": "新接管号", "SklandToken": "enc:sk"},
        ],
    )
    third = migrate.migrate_accounts(
        base, store, signflow_accounts_file=old_file, force=True
    )
    assert store.get("u-deleted") is None
    assert store.get("u-new") is not None
    assert store.get("u-new").SklandToken == "sk"

    # 再次 force 同样不会把已删除账号带回来
    forced = migrate.migrate_accounts(
        base, store, signflow_accounts_file=old_file, force=True
    )
    assert store.get("u-deleted") is None
    assert store.get("u-keep") is not None
    assert store.get("u-new") is not None


def test_migrate_falls_back_to_host_config_and_legacy(sf, tmp_path):
    migrate = sf.migrate
    accounts = sf.accounts
    codec = FakeCodec()

    class _Group:
        def model_dump(self):
            return {
                "Name": "宿主账号",
                "Enabled": True,
                "SklandToken": "enc:sk",
                "MiyousheDeviceId": "dev-2",
                "MiyousheDeviceFp": "fp-2",
                "LastSignDate": datetime(2026, 12, 20, 8, 0),
            }

    class _Entry:
        GameSignAccount = _Group()

    class _Tools:
        GameSign_Accounts = {"host-uid": _Entry()}

    class _HostConfig:
        ToolsConfig = _Tools()

    base = tmp_path / "host_fallback"
    store = accounts.AccountsStore(base, codec=codec)
    report = migrate.migrate_accounts(
        base,
        store,
        signflow_accounts_file=tmp_path / "missing" / "accounts.json",
        host_config=_HostConfig(),
    )
    assert report.source == "host-config"
    assert report.imported == 1
    record = store.get("host-uid")
    assert record is not None
    assert record.name == "宿主账号"
    assert record.SklandToken == "sk"
    assert record.miyoushe_device_fp == "fp-2"

    # 旧快照 JSON（data -> uid -> GameSignAccount）
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    (legacy_dir / "GameSignAccounts.json").write_text(
        json.dumps(
            {
                "data": {
                    "legacy-uid": {
                        "GameSignAccount": {
                            "Name": "旧快照账号",
                            "Enabled": False,
                            "SklandToken": "enc:old-sk",
                            "CloudGenshinToken": "plain",
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    loaded = migrate.load_from_legacy_file(
        legacy_dir / "GameSignAccounts.json", codec
    )
    assert len(loaded) == 1
    assert loaded[0].uid == "legacy-uid"
    assert loaded[0].name == "旧快照账号"
    assert loaded[0].enabled is False
    assert loaded[0].SklandToken == "old-sk"
    assert loaded[0].CloudGenshinToken == "plain"

    # 无任何来源：不写标记
    base_empty = tmp_path / "nothing"
    store_empty = accounts.AccountsStore(base_empty, codec=codec)
    empty = migrate.migrate_accounts(base_empty, store_empty)
    assert empty.source == ""
    assert empty.marker_written is False
    assert not migrate.marker_path(base_empty).exists()


def test_migrate_host_device_fields_decrypt_before_clamp_and_encrypt_on_disk(
    sf, tmp_path
):
    """宿主旧账号的设备字段是加密字段：迁移先解密再截断，落盘仍保持加密。"""

    migrate = sf.migrate
    accounts = sf.accounts
    plain_device = "device-" + "x" * 180
    plain_fp = "fp-" + "y" * 320
    cipher_device = "DPAPI:" + "A" * 240
    cipher_fp = "DPAPI:" + "B" * 320
    assert len(cipher_device) > 128 and len(cipher_fp) > 256

    class _DeviceCodec:
        def protect(self, value: str) -> str:
            text = str(value or "")
            return f"enc:{text}" if text else ""

        def reveal(self, value: str) -> str:
            text = str(value or "")
            if text == cipher_device:
                return plain_device
            if text == cipher_fp:
                return plain_fp
            if text.startswith("enc:"):
                return text[4:]
            if text.startswith("DPAPI:"):
                raise accounts.CredentialError("无法解密")
            return text

    class _Group:
        def model_dump(self):
            return {
                "Name": "宿主设备号",
                "Enabled": True,
                "MiyousheToken": "DPAPI:token-cipher",
                "MiyousheDeviceId": cipher_device,
                "MiyousheDeviceFp": cipher_fp,
            }

    class _Entry:
        GameSignAccount = _Group()

    class _Tools:
        GameSign_Accounts = {"host-dev-uid": _Entry()}

    class _HostConfig:
        ToolsConfig = _Tools()

    base = tmp_path / "host_device"
    store = accounts.AccountsStore(base, codec=_DeviceCodec())
    report = migrate.migrate_accounts(
        base,
        store,
        signflow_accounts_file=tmp_path / "missing.json",
        host_config=_HostConfig(),
    )
    assert report.imported == 1
    record = store.get("host-dev-uid")
    assert record is not None
    assert record.miyoushe_device_id == plain_device[:128]
    assert record.miyoushe_device_fp == plain_fp[:256]
    # Token 解密失败：清空并标记，不保留密文
    assert record.MiyousheToken == ""
    assert "MiyousheToken" in record.credential_errors
    # 落盘仍是密文，不是截断后的明文或“DPAPI:密文”
    raw = json.loads(store.file_path.read_text(encoding="utf-8"))
    stored = raw["accounts"][0]
    assert stored["miyoushe_device_id"].startswith("enc:")
    assert stored["miyoushe_device_fp"].startswith("enc:")
    assert stored["miyoushe_device_id"] != plain_device[:128]
    assert stored["miyoushe_device_fp"] != plain_fp[:256]
    assert stored["miyoushe_device_id"] != cipher_device
    assert stored["miyoushe_device_fp"] != cipher_fp
    assert "DPAPI:" not in stored["miyoushe_device_id"]
    assert "DPAPI:" not in stored["miyoushe_device_fp"]
    # Token 解密失败：UI 看到空值并标记，磁盘保留原密文不擦除
    assert stored["MiyousheToken"] == "DPAPI:token-cipher"
    assert "DPAPI:" not in json.dumps(
        store.public_list()[0], ensure_ascii=False
    )


# ── service：装配层 + 假 Provider 全链路 ─────────────────────────────────────


def test_service_assembly_with_fake_provider(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    codec = FakeCodec()
    sf.providers.clear_providers()

    old_file = tmp_path / "old" / "signflow" / "accounts.json"
    _write_signflow_accounts(
        old_file,
        [
            {
                "uid": "u1",
                "name": "演示号",
                "enabled": True,
                "MiyousheToken": "enc:mi",
                "SklandToken": "enc:sk",
            }
        ],
    )

    class FakeProvider:
        name = "demo"
        label = "演示平台"

        def build_targets(self, account):
            if not account.MiyousheToken:
                return []
            return [
                state.Target(
                    id=f"{account.uid}:{self.name}",
                    name=account.name,
                    provider=self.name,
                    account_uid=account.uid,
                    account_name=account.name,
                )
            ]

        async def sign(self, ctx):
            return state.Outcome(
                results=[
                    state.GameResult(
                        key="sign",
                        name="演示签到",
                        status=state.RESULT_SUCCESS,
                        reward="x1",
                    )
                ]
            )

    settings = sf.engine.SignFlowSettings(
        enabled=True, daily_time="08:00", reset_hour=4, max_attempts=3
    )
    service = sf.service.SignFlowService(
        tmp_path / "data" / "bettermas" / "signflow",
        codec=codec,
        settings_provider=lambda: settings,
        host_config_provider=lambda: None,
        signflow_accounts_file=old_file,
        legacy_config_dir=None,
    )

    # 引擎注入测试时钟：直接替换内部时钟（仅测试用）
    service.engine._clock = clock
    service.register_provider(FakeProvider())

    async def scenario():
        # 迁移前：没有账号 → 没有 target
        snap = await service.snapshot()
        assert snap["targets"] == []
        assert snap["providers"] == ["demo"]

        # 启动同步：自动迁移 + 恢复
        startup = await asyncio.to_thread(service.startup_sync)
        assert startup["source"] == "signflow"
        assert startup["imported"] == 1
        assert startup["recovered"] == 0

        snap = await service.snapshot()
        assert len(snap["accounts"]) == 1
        assert snap["accounts"][0]["name"] == "演示号"
        public_text = json.dumps(snap["accounts"], ensure_ascii=False)
        assert "enc:" not in public_text
        assert '"mi"' not in public_text
        assert '"sk"' not in public_text
        assert len(snap["targets"]) == 1
        assert snap["targets"][0]["id"] == "u1:demo"
        assert snap["targets"][0]["state"] == state.STATE_PENDING

        # 触发一次：执行成功
        assert await service.engine.trigger_all() == ["u1:demo"]
        await service.engine.wait_idle()
        snap = await service.snapshot()
        assert snap["summary"]["done"] == 1
        assert snap["targets"][0]["results"][0]["reward"] == "x1"
        assert snap["migration"]["source"] == "signflow"

        # 手动执行全部（force）：直接完成
        triggered = await service.run_all(force=True)
        assert triggered == ["u1:demo"]
        snap = await service.snapshot()
        assert snap["targets"][0]["attempt"] == 2
        assert snap["targets"][0]["state"] == state.STATE_DONE

        # 重置 → pending
        reset = await service.reset_target("u1:demo")
        assert reset["state"] == state.STATE_PENDING
        assert reset["attempt"] == 0

        await service.stop()

    try:
        asyncio.run(scenario())
    finally:
        sf.providers.clear_providers()


def test_service_account_admin_and_start_helpers(sf, tmp_path):
    """设置页支撑接口：账号新增 / 更新 / 停止、立即返回的 start_* 与非等待执行。"""

    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 7, 0, tz=tz))
    sf.providers.clear_providers()
    started: list[str] = []

    class SlowProvider:
        name = "slow"
        label = "慢平台"

        def build_targets(self, account):
            if not account.enabled or not account.MiyousheToken:
                return []
            return [
                state.Target(
                    id=f"{account.uid}:{self.name}",
                    name=account.name,
                    provider=self.name,
                    account_uid=account.uid,
                    account_name=account.name,
                )
            ]

        async def sign(self, ctx):
            started.append(ctx.target.id)
            await asyncio.sleep(0.01)
            return state.Outcome(
                results=[
                    state.GameResult(
                        key="sign", name="演示签到", status=state.RESULT_SUCCESS
                    )
                ]
            )

    settings = sf.engine.SignFlowSettings(
        enabled=True,
        daily_time="08:00",
        reset_hour=4,
        max_attempts=3,
        notify=False,
    )
    service = sf.service.SignFlowService(
        tmp_path / "data" / "bettermas" / "signflow",
        codec=FakeCodec(),
        settings_provider=lambda: settings,
        host_config_provider=lambda: None,
        signflow_accounts_file=tmp_path / "missing.json",
        legacy_config_dir=None,
    )
    service.engine._clock = clock
    service.register_provider(SlowProvider())

    async def scenario():
        snap = await service.snapshot()
        assert snap["notify"] is False

        # 校验：空 UID / 含冒号 / 含空白都拒绝
        for bad in ("", "   ", "a:b", "a b", "a\tb"):
            with pytest.raises(ValueError):
                service.save_account({"uid": bad})

        # 新增：默认启用，只回显 Token 是否已配置
        account = service.save_account(
            {
                "uid": "u-new",
                "name": "新号",
                "enabled": True,
                "tokens": {"MiyousheToken": "mi-token", "SklandToken": ""},
            }
        )
        assert account["uid"] == "u-new"
        assert account["name"] == "新号"
        assert account["enabled"] is True
        assert account["tokens"]["MiyousheToken"] is True
        assert account["tokens"]["SklandToken"] is False
        assert "mi-token" not in json.dumps(account, ensure_ascii=False)
        snap = await service.snapshot()
        assert [t["id"] for t in snap["targets"]] == ["u-new:slow"]

        # 更新：留空的 Token 保持原值，新填的写入
        updated = service.save_account(
            {
                "uid": "u-new",
                "name": "改名",
                "tokens": {"MiyousheToken": "", "SklandToken": "sk-token"},
            }
        )
        assert updated["name"] == "改名"
        assert updated["enabled"] is True
        assert updated["tokens"]["MiyousheToken"] is True
        assert updated["tokens"]["SklandToken"] is True
        stored = service._accounts.get("u-new")
        assert stored is not None
        assert stored.MiyousheToken == "mi-token"
        assert stored.SklandToken == "sk-token"

        # 编辑页详情：只返回「是否已配置」，绝不回传 Token 明文或密文
        detail = service.account_detail("u-new")
        assert detail["tokens"]["MiyousheToken"] is True
        assert detail["tokens"]["SklandToken"] is True
        assert "mi-token" not in json.dumps(detail, ensure_ascii=False)
        assert "sk-token" not in json.dumps(detail, ensure_ascii=False)
        assert "mi-token" not in json.dumps(await service.snapshot(), ensure_ascii=False)
        with pytest.raises(KeyError):
            service.account_detail("missing")

        # 新账号扫码/短信登录：Token 只换回一次性 credentialId，保存时解析
        credential_id = service.stash_login_token("KuroToken", "kuro-from-login")
        assert isinstance(credential_id, str) and credential_id
        assert "kuro-from-login" not in credential_id
        with_pending = service.save_account(
            {
                "uid": "u-new",
                "pendingTokens": {"KuroToken": credential_id},
            }
        )
        assert with_pending["tokens"]["KuroToken"] is True
        stored_now = service._accounts.get("u-new")
        assert stored_now is not None
        assert stored_now.KuroToken == "kuro-from-login"
        # 一次性凭据用后即失效
        with pytest.raises(ValueError):
            service.save_account(
                {"uid": "u-new", "pendingTokens": {"KuroToken": credential_id}}
            )

        # 已存在账号登录：Token 直接写入账号，返回公开视图（不含明文）
        written = service.write_login_token("u-new", "TaygedoToken", "tay-from-login")
        assert written is not None
        assert written["tokens"]["TaygedoToken"] is True
        assert "tay-from-login" not in json.dumps(written, ensure_ascii=False)
        assert service._accounts.get("u-new").TaygedoToken == "tay-from-login"
        assert service.write_login_token("missing-uid", "TaygedoToken", "x") is None

        # 仅切换启用状态（开关调用方式）：不传 name 时不覆盖名称
        disabled = service.save_account({"uid": "u-new", "enabled": False})
        assert disabled["enabled"] is False
        assert disabled["name"] == "改名"
        snap = await service.snapshot()
        assert snap["targets"] == []
        service.save_account({"uid": "u-new", "enabled": True})

        # start_target：立即返回且不等待 runner 完成
        record = await service.start_target("u-new:slow", force=True)
        assert record["state"] in (state.STATE_RUNNING, state.STATE_DONE)
        await service.engine.wait_idle()
        snap = await service.snapshot()
        assert snap["targets"][0]["state"] == state.STATE_DONE
        assert started == ["u-new:slow"]

        # start_all：force 再次执行
        ids = await service.start_all(force=True)
        assert ids == ["u-new:slow"]
        await service.engine.wait_idle()
        assert started == ["u-new:slow", "u-new:slow"]

        # 删除：已存在返回 True，再次删除返回 False，目标随之消失
        assert service.delete_account("u-new") is True
        assert service.delete_account("u-new") is False
        snap = await service.snapshot()
        assert snap["accounts"] == []
        assert snap["targets"] == []

        await service.stop()

    try:
        asyncio.run(scenario())
    finally:
        sf.providers.clear_providers()
        sf.providers.base.PROVIDERS.clear()


def test_service_delete_cancels_inflight_and_does_not_resurrect(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    started = None
    cancelled = None

    class BlockingProvider:
        name = "block"
        label = "阻塞平台"

        def build_targets(self, account):
            if not account.enabled or not account.MiyousheToken:
                return []
            return [
                state.Target(
                    id=f"{account.uid}:{self.name}",
                    name=account.name,
                    provider=self.name,
                    account_uid=account.uid,
                    account_name=account.name,
                )
            ]

        async def sign(self, ctx):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    settings = sf.engine.SignFlowSettings(
        enabled=True, daily_time="08:00", reset_hour=4, max_attempts=3, notify=False
    )
    service = sf.service.SignFlowService(
        tmp_path / "data" / "delete_race",
        codec=FakeCodec(),
        settings_provider=lambda: settings,
        host_config_provider=lambda: None,
        signflow_accounts_file=tmp_path / "missing.json",
        legacy_config_dir=None,
    )
    service.engine._clock = clock
    service.register_provider(BlockingProvider())

    async def scenario():
        nonlocal started, cancelled
        started = asyncio.Event()
        cancelled = asyncio.Event()
        service.save_account(
            {"uid": "u-del", "name": "待删号", "tokens": {"MiyousheToken": "mi"}}
        )
        record = await service.start_target("u-del:block", force=False)
        assert record["state"] == state.STATE_RUNNING
        await asyncio.wait_for(started.wait(), timeout=2)

        # 删除接口：先取消并等待在途任务，再删账号
        removed = await service.delete_account_and_cancel("u-del")
        assert removed is True
        assert cancelled.is_set()
        assert "u-del:block" not in service.engine._inflight
        snap = await service.snapshot()
        assert snap["accounts"] == []
        assert snap["targets"] == []

        # 后台回调即使晚到，也只能更新已存在账号，不能把已删账号重新插回
        assert service._accounts.update_token_if_exists("u-del", "MiyousheToken", "x") is False
        assert service._accounts.update_name_if_exists("u-del", "幽灵") is False
        assert service._accounts.mark_coin_blocked_if_exists("u-del", "2026-12-22") is False
        assert service._accounts.get("u-del") is None
        assert "u-del" not in {
            item["uid"] for item in json.loads(
                (tmp_path / "data" / "delete_race" / "accounts.json").read_text(
                    encoding="utf-8"
                )
            )["accounts"]
        }

    try:
        asyncio.run(scenario())
    finally:
        sf.providers.clear_providers()
        sf.providers.base.PROVIDERS.clear()


def test_service_token_update_resets_login_blocked_targets(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))

    class AuthFailProvider:
        name = "authfail"
        label = "登录失效平台"

        def build_targets(self, account):
            if not account.enabled or not account.MiyousheToken:
                return []
            return [
                state.Target(
                    id=f"{account.uid}:{self.name}",
                    name=account.name,
                    provider=self.name,
                    account_uid=account.uid,
                    account_name=account.name,
                )
            ]

        async def sign(self, ctx):
            raise state.SignError("登录已过期", code=state.ERR_AUTH)

    settings = sf.engine.SignFlowSettings(
        enabled=True, daily_time="08:00", reset_hour=4, max_attempts=2, notify=False
    )
    service = sf.service.SignFlowService(
        tmp_path / "data" / "reset_auth",
        codec=FakeCodec(),
        settings_provider=lambda: settings,
        host_config_provider=lambda: None,
        signflow_accounts_file=tmp_path / "missing.json",
        legacy_config_dir=None,
    )
    service.engine._clock = clock
    service.register_provider(AuthFailProvider())

    async def scenario():
        service.save_account(
            {"uid": "u-auth", "name": "失效号", "tokens": {"MiyousheToken": "old"}}
        )
        for _ in range(2):
            assert await service.engine.trigger_all() == ["u-auth:authfail"]
            await service.engine.wait_idle()
        blocked = (await service.snapshot())["targets"][0]
        assert blocked["state"] == state.STATE_BLOCKED
        assert blocked["errorCode"] == state.ERR_AUTH

        # 保存新 Token（不传 enabled 等其他字段）→ 重置该账号登录失效目标
        account, changed = service.save_account_ex(
            {"uid": "u-auth", "tokens": {"MiyousheToken": "new-token"}}
        )
        assert changed == {"MiyousheToken"}
        assert account["tokens"]["MiyousheToken"] is True
        reset_ids = await service.reset_login_blocked_targets("u-auth")
        assert reset_ids == ["u-auth:authfail"]
        view = (await service.snapshot())["targets"][0]
        assert view["state"] == state.STATE_PENDING
        assert view["attempt"] == 0

        # 只改名字不传 Token：不触发重置逻辑
        _, changed_name = service.save_account_ex(
            {"uid": "u-auth", "name": "失效号-改名"}
        )
        assert changed_name == set()

    try:
        asyncio.run(scenario())
    finally:
        sf.providers.clear_providers()
        sf.providers.base.PROVIDERS.clear()


def test_service_pending_tokens_multifield_save_is_atomic(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    settings = sf.engine.SignFlowSettings(
        enabled=True, daily_time="08:00", reset_hour=4, max_attempts=2, notify=False
    )
    service = sf.service.SignFlowService(
        tmp_path / "data" / "pending_atomic",
        codec=FakeCodec(),
        settings_provider=lambda: settings,
        host_config_provider=lambda: None,
        signflow_accounts_file=tmp_path / "missing.json",
        legacy_config_dir=None,
    )
    service.engine._clock = clock
    service.save_account(
        {
            "uid": "u-atomic",
            "name": "原子保存",
            "tokens": {"MiyousheToken": "mi-old", "KuroToken": "kuro-old"},
        }
    )
    valid_mi = service.stash_login_token("MiyousheToken", "mi-pending")
    valid_sk = service.stash_login_token("SklandToken", "sk-pending")

    # 第三个凭据不存在：整次保存失败，不消费前两个凭据，也不半更新账号
    with pytest.raises(ValueError):
        service.save_account_ex(
            {
                "uid": "u-atomic",
                "pendingTokens": {
                    "MiyousheToken": valid_mi,
                    "SklandToken": valid_sk,
                    "KuroToken": "missing-id",
                },
            }
        )
    stored = service._accounts.get("u-atomic")
    assert stored.MiyousheToken == "mi-old"
    assert stored.SklandToken == ""
    assert stored.KuroToken == "kuro-old"
    assert service.pending_tokens.pop(valid_mi) == ("MiyousheToken", "mi-pending")
    assert service.pending_tokens.pop(valid_sk) == ("SklandToken", "sk-pending")

    # 字段与凭据不匹配同样整次失败，不消费有效凭据
    valid_kuro = service.stash_login_token("KuroToken", "kuro-pending")
    with pytest.raises(ValueError):
        service.save_account_ex(
            {
                "uid": "u-atomic",
                "pendingTokens": {
                    "TaygedoToken": valid_kuro,
                },
            }
        )
    assert service._accounts.get("u-atomic").TaygedoToken == ""
    assert service.pending_tokens.pop(valid_kuro) == ("KuroToken", "kuro-pending")


def test_apply_login_token_resets_only_matching_provider(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))

    class AuthFailProvider:
        TOKEN_FIELDS = ("MiyousheToken",)

        def __init__(self, name: str) -> None:
            self.name = name
            self.label = name

        def build_targets(self, account):
            if not account.enabled or not account.MiyousheToken:
                return []
            return [
                state.Target(
                    id=f"{account.uid}:{self.name}",
                    name=account.name,
                    provider=self.name,
                    account_uid=account.uid,
                    account_name=account.name,
                )
            ]

        async def sign(self, ctx):
            raise state.SignError("登录已过期", code=state.ERR_AUTH)

    class SklandAuthFailProvider(AuthFailProvider):
        TOKEN_FIELDS = ("SklandToken",)

        def build_targets(self, account):
            if not account.enabled or not account.SklandToken:
                return []
            return [
                state.Target(
                    id=f"{account.uid}:{self.name}",
                    name=account.name,
                    provider=self.name,
                    account_uid=account.uid,
                    account_name=account.name,
                )
            ]

    settings = sf.engine.SignFlowSettings(
        enabled=True, daily_time="08:00", reset_hour=4, max_attempts=2, notify=False
    )
    service = sf.service.SignFlowService(
        tmp_path / "data" / "apply_login_token",
        codec=FakeCodec(),
        settings_provider=lambda: settings,
        host_config_provider=lambda: None,
        signflow_accounts_file=tmp_path / "missing.json",
        legacy_config_dir=None,
    )
    service.engine._clock = clock
    service.register_provider(AuthFailProvider("miyoushe"))
    service.register_provider(SklandAuthFailProvider("skland"))

    async def scenario():
        service.save_account(
            {
                "uid": "u-login",
                "name": "直接登录",
                "tokens": {
                    "MiyousheToken": "mi-old",
                    "SklandToken": "sk-old",
                },
            }
        )
        for _ in range(2):
            await service.engine.trigger_all()
            await service.engine.wait_idle()
        targets = {t["provider"]: t for t in (await service.snapshot())["targets"]}
        assert targets["miyoushe"]["state"] == state.STATE_BLOCKED
        assert targets["skland"]["state"] == state.STATE_BLOCKED

        wake_calls: list[int] = []
        original_wake = service.engine.wake
        service.engine.wake = lambda: wake_calls.append(1)
        try:
            account = await service.apply_login_token(
                "u-login", "MiyousheToken", "mi-new"
            )
        finally:
            service.engine.wake = original_wake
        assert account["tokens"]["MiyousheToken"] is True
        assert "mi-new" not in json.dumps(account, ensure_ascii=False)
        stored = service._accounts.get("u-login")
        assert stored.MiyousheToken == "mi-new"
        assert stored.SklandToken == "sk-old"
        assert wake_calls == [1]
        targets = {t["provider"]: t for t in (await service.snapshot())["targets"]}
        assert targets["miyoushe"]["state"] == state.STATE_PENDING
        assert targets["miyoushe"]["attempt"] == 0
        # 另一平台没有更新 Token，仍保持登录失效阻塞，不拿旧 Token 重试
        assert targets["skland"]["state"] == state.STATE_BLOCKED

        # 不存在的账号直接返回 None
        assert await service.apply_login_token("missing", "MiyousheToken", "x") is None

    try:
        asyncio.run(scenario())
    finally:
        sf.providers.clear_providers()
        sf.providers.base.PROVIDERS.clear()


def test_reset_while_inflight_applies_after_auth_failure(sf, tmp_path):
    state = sf.state
    tz = state.UTC8
    clock = Clock(_utc(2026, 12, 22, 8, 0, tz=tz))
    started: list[Any] = []
    release: list[Any] = []

    class SlowAuthProvider:
        TOKEN_FIELDS = ("MiyousheToken",)

        def __init__(self) -> None:
            self.name = "slowauth"
            self.label = "慢速登录失效平台"

        def build_targets(self, account):
            if not account.enabled or not account.MiyousheToken:
                return []
            return [
                state.Target(
                    id=f"{account.uid}:{self.name}",
                    name=account.name,
                    provider=self.name,
                    account_uid=account.uid,
                    account_name=account.name,
                )
            ]

        async def sign(self, ctx):
            started[0].set()
            await release[0].wait()
            raise state.SignError("登录已过期", code=state.ERR_AUTH)

    settings = sf.engine.SignFlowSettings(
        enabled=True, daily_time="08:00", reset_hour=4, max_attempts=1, notify=False
    )
    service = sf.service.SignFlowService(
        tmp_path / "data" / "inflight_reset",
        codec=FakeCodec(),
        settings_provider=lambda: settings,
        host_config_provider=lambda: None,
        signflow_accounts_file=tmp_path / "missing.json",
        legacy_config_dir=None,
    )
    service.engine._clock = clock
    service.register_provider(SlowAuthProvider())

    async def scenario():
        started.append(asyncio.Event())
        release.append(asyncio.Event())
        service.save_account(
            {"uid": "u-inflight", "name": "在途号", "tokens": {"MiyousheToken": "old"}}
        )
        assert await service.engine.trigger_all() == ["u-inflight:slowauth"]
        await started[0].wait()

        # 旧任务仍在执行（拿旧 Token）：此时更新 Token 应登记延迟重置
        account = await service.apply_login_token(
            "u-inflight", "MiyousheToken", "new-token"
        )
        assert account["tokens"]["MiyousheToken"] is True
        view = (await service.snapshot())["targets"][0]
        assert view["state"] == state.STATE_RUNNING

        # 旧任务以登录失效收尾（maxAttempts=1 本应 blocked），延迟重置应把它转回 pending
        release[0].set()
        await service.engine.wait_idle()
        view = (await service.snapshot())["targets"][0]
        assert view["state"] == state.STATE_PENDING
        assert view["attempt"] == 0
        assert view["errorCode"] == ""
        assert not service.engine._reset_after_inflight

    try:
        asyncio.run(scenario())
    finally:
        sf.providers.clear_providers()
        sf.providers.base.PROVIDERS.clear()


def test_merge_records_keeps_failed_incoming_raw_when_current_missing(sf, tmp_path):
    accounts = sf.accounts
    codec = FakeCodec()
    store = accounts.AccountsStore(tmp_path, codec=codec)

    current = accounts.AccountRecord(uid="merge-1", name="当前账号", enabled=True)
    current.set_token("SklandToken", "sk-ok")
    store.upsert(current)

    incoming = accounts.AccountRecord.from_storage(
        {
            "uid": "merge-1",
            "name": "来源账号",
            "MiyousheToken": "DPAPI:broken",
            "KuroToken": "enc:kuro-good",
        },
        codec,
    )
    assert incoming.MiyousheToken == ""
    assert incoming._stored_raw["MiyousheToken"] == "DPAPI:broken"

    changed = store.merge_records([incoming], preserve_existing=True)
    assert changed == 1
    merged = store.get("merge-1")
    assert merged is not None
    assert merged.name == "当前账号"
    assert merged.SklandToken == "sk-ok"
    assert merged.KuroToken == "kuro-good"
    assert merged.MiyousheToken == ""
    assert "MiyousheToken" in merged.credential_errors
    assert merged._stored_raw["MiyousheToken"] == "DPAPI:broken"

    # 持久化后再读取仍保留可恢复的原密文与错误标记
    reloaded = accounts.AccountsStore(tmp_path, codec=codec).get("merge-1")
    assert reloaded is not None
    assert reloaded.MiyousheToken == ""
    assert "MiyousheToken" in reloaded.credential_errors
    raw = json.loads(store.file_path.read_text(encoding="utf-8"))
    stored = next(row for row in raw["accounts"] if row["uid"] == "merge-1")
    assert stored["MiyousheToken"] == "DPAPI:broken"

    # 当前账号已有有效 Token 时，来源里的失败密文不能覆盖
    current_valid = accounts.AccountRecord(uid="merge-2", name="已有凭据")
    current_valid.set_token("MiyousheToken", "mi-valid")
    store.upsert(current_valid)
    incoming_failed = accounts.AccountRecord.from_storage(
        {"uid": "merge-2", "MiyousheToken": "DPAPI:broken-2"}, codec
    )
    store.merge_records([incoming_failed], preserve_existing=True)
    kept = store.get("merge-2")
    assert kept.MiyousheToken == "mi-valid"
    assert "MiyousheToken" not in kept.credential_errors
    assert "MiyousheToken" not in kept._stored_raw


def test_save_account_does_not_overwrite_concurrent_token_refresh(sf, tmp_path):
    settings = sf.engine.SignFlowSettings(
        enabled=True, daily_time="08:00", reset_hour=4, max_attempts=2, notify=False
    )
    codec = FakeCodec()
    service = sf.service.SignFlowService(
        tmp_path / "data" / "save_race",
        codec=codec,
        settings_provider=lambda: settings,
        host_config_provider=lambda: None,
        signflow_accounts_file=tmp_path / "missing.json",
        legacy_config_dir=None,
    )
    service.save_account(
        {
            "uid": "u-race",
            "name": "旧名字",
            "tokens": {"MiyousheToken": "old-token"},
        }
    )
    store = service._accounts
    entered = threading.Event()
    release = threading.Event()
    original_update = store.update_account

    def slow_update(uid, mutator, *, create=None, persist=True):
        def slow_mutator(record, is_new):
            entered.set()
            assert release.wait(5)
            mutator(record, is_new)

        return original_update(uid, slow_mutator, create=create, persist=persist)

    store.update_account = slow_update

    save_results: list[Any] = []
    save_errors: list[BaseException] = []

    def saver() -> None:
        try:
            save_results.append(
                service.save_account_ex({"uid": "u-race", "name": "新名字"})
            )
        except BaseException as error:  # noqa: BLE001 - 断言线程异常
            save_errors.append(error)

    save_thread = threading.Thread(target=saver)
    save_thread.start()
    assert entered.wait(3)

    refresh_started = threading.Event()
    refresh_done = threading.Event()
    refresh_result: list[bool] = []

    def refresher() -> None:
        refresh_started.set()
        refresh_result.append(
            store.update_token_if_exists("u-race", "MiyousheToken", "new-token")
        )
        refresh_done.set()

    refresh_thread = threading.Thread(target=refresher)
    refresh_thread.start()
    assert refresh_started.wait(3)
    # 保存线程持锁修改期间，后台 Token 刷新不能先写回再被保存副本覆盖
    assert refresh_done.wait(0.2) is False
    release.set()
    save_thread.join(5)
    refresh_thread.join(5)

    assert not save_errors
    assert refresh_result == [True]
    stored = store.get("u-race")
    assert stored is not None
    assert stored.name == "新名字"
    assert stored.MiyousheToken == "new-token"
    reloaded = sf.accounts.AccountsStore(tmp_path / "data" / "save_race", codec=codec)
    persisted = reloaded.get("u-race")
    assert persisted is not None
    assert persisted.name == "新名字"
    assert persisted.MiyousheToken == "new-token"


def test_notify_uses_chinese_platform_names(sf):
    modules = types.SimpleNamespace()
    modules.notify = importlib.import_module(f"{sf.package.__name__}.notify")
    snapshot = {
        "providerLabels": {
            "miyoushe": "米游社",
            "cloud_genshin": "云原神",
            "cloud_starrail": "云·星穹铁道",
        },
        "targets": [
            {
                "id": "u1:miyoushe",
                "accountName": "墨巧云",
                "provider": "miyoushe",
                "results": [
                    {"key": "hk4e_cn", "name": "原神", "status": "success", "reward": "摩拉x8000"}
                ],
            },
            {
                "id": "u1:cloud_genshin",
                "accountName": "墨巧云",
                "provider": "cloud_genshin",
                "results": [
                    {"key": "cloud", "name": "原神·云游戏", "status": "already", "reward": "免费时长 +60 分钟"}
                ],
            },
            {
                "id": "u1:cloud_starrail",
                "accountName": "墨巧云",
                "provider": "cloud_starrail",
                "results": [
                    {
                        "key": "cloud_starrail",
                        "name": "崩坏：星穹铁道·云游戏",
                        "status": "success",
                        "reward": "新增 1 小时",
                    }
                ],
            },
        ],
    }
    summary = modules.notify.build_signflow_notification(snapshot)
    assert summary["title"].startswith("签到结果")
    assert "miyoushe" not in summary["text"]
    assert "cloud_genshin" not in summary["text"]
    assert "cloud_starrail" not in summary["text"]
    assert "米游社·原神" in summary["text"]
    assert "云原神·原神·云游戏" in summary["text"]
    assert "云·星穹铁道·崩坏：星穹铁道·云游戏" in summary["text"]
    assert "BetterMas" not in summary["text"]


def test_signflow_test_notification_image_is_png(sf):
    notify = importlib.import_module(f"{sf.package.__name__}.notify")
    notify_preview = importlib.import_module(f"{sf.package.__name__}.notify_preview")
    snapshot = notify_preview.build_signflow_test_snapshot()
    summary = notify.build_signflow_notification(snapshot)
    assert summary["success"] >= 3
    assert summary["failed"] >= 1
    png = notify_preview.render_signflow_test_image(
        summary["rows"],
        date_text=snapshot["today"],
        success=summary["success"],
        failed=summary["failed"],
    )
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png) > 2000