"""事件循环非阻塞回归：UAC 提权助手、任务结束收尾与插件停用。"""

from __future__ import annotations

import asyncio
import importlib
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def runtime_module():
    sys.path.insert(0, str(ROOT / "src"))
    existing = {
        name: module
        for name, module in sys.modules.items()
        if name == "bettermas" or name.startswith("bettermas.")
    }
    for name in list(existing):
        sys.modules.pop(name, None)
    package = types.ModuleType("bettermas")
    package.__path__ = [str(ROOT / "src" / "bettermas")]
    sys.modules["bettermas"] = package
    try:
        yield importlib.import_module("bettermas.runtime")
    finally:
        sys.path.remove(str(ROOT / "src"))
        for name in list(sys.modules):
            if name == "bettermas" or name.startswith("bettermas."):
                sys.modules.pop(name, None)
        sys.modules.update(existing)


async def _measure_loop_gap(func, *args):
    loop = asyncio.get_running_loop()
    gaps: list[float] = []
    stop = False

    async def ticker() -> None:
        last = loop.time()
        while not stop:
            await asyncio.sleep(0.01)
            now = loop.time()
            gaps.append(now - last)
            last = now

    tick_task = asyncio.create_task(ticker())
    started = loop.time()
    result = await func(*args)
    elapsed = loop.time() - started
    stop = True
    await tick_task
    return result, elapsed, max(gaps)


class _FakeRequest:
    def __init__(self, body: dict) -> None:
        self._body = body
        self.headers: dict[str, str] = {}

    async def json(self) -> dict:
        return self._body


def test_apply_and_verify_run_elevated_helper_off_event_loop(plugin_module, monkeypatch):
    plugin = plugin_module.BetterMasPlugin(config=None, record=None)
    monkeypatch.setattr(plugin_module, "_verify_settings_request", lambda request, p: True)
    monkeypatch.setattr(plugin_module, "_status_payload", lambda: {"enabled": True})

    loop_thread = threading.get_ident()
    helper_threads: list[int] = []

    def slow_helper(payload: dict) -> dict:
        helper_threads.append(threading.get_ident())
        time.sleep(0.3)
        if payload.get("action") == "verify":
            return {"ok": True, "data": {"source": "input", "credential": {"status": "ok"}}}
        return {"ok": True, "message": "设置已应用"}

    monkeypatch.setattr(plugin_module, "_run_elevated_helper", slow_helper)

    async def scenario():
        apply_result, apply_elapsed, apply_gap = await _measure_loop_gap(
            plugin.apply,
            _FakeRequest(
                {"enabled": True, "userName": "Player", "domain": "PC", "password": "pw"}
            ),
        )
        verify_result, verify_elapsed, verify_gap = await _measure_loop_gap(
            plugin.verify,
            _FakeRequest({"userName": "Player", "domain": "PC", "password": "pw"}),
        )
        return (
            apply_result,
            apply_elapsed,
            apply_gap,
            verify_result,
            verify_elapsed,
            verify_gap,
        )

    (
        apply_result,
        apply_elapsed,
        apply_gap,
        verify_result,
        verify_elapsed,
        verify_gap,
    ) = asyncio.run(scenario())

    assert apply_result["code"] == 200
    assert verify_result["code"] == 200
    assert apply_elapsed >= 0.25
    assert verify_elapsed >= 0.25
    assert apply_gap < 0.15
    assert verify_gap < 0.15
    assert len(helper_threads) == 2
    assert all(thread_id != loop_thread for thread_id in helper_threads)


def test_grant_temp_dir_access_ignores_subprocess_timeout(plugin_module, monkeypatch, tmp_path):
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 10))

    monkeypatch.setattr(plugin_module.subprocess, "run", fake_run)
    plugin_module._grant_temp_dir_access(tmp_path)
    assert calls
    assert calls[0][0] == "icacls"


def test_account_session_teardown_join_does_not_block_event_loop(runtime_module, tmp_path):
    controller = runtime_module.RuntimeController(
        lambda: runtime_module.RuntimeSettings(fixed_resolution_enabled=False), tmp_path
    )
    watcher = threading.Thread(target=lambda: time.sleep(0.35), daemon=True)
    watcher.start()
    session = {
        "task": None,
        "rule": types.SimpleNamespace(label=lambda: "1920x1080 窗口"),
        "scriptName": "test-script",
        "target": "game.exe",
        "path": "window",
        "restoreEnabled": False,
        "applied": True,
        "startedAt": "2027-01-01T00:00:00+08:00",
        "window": None,
        "snapshot": None,
        "snapshotId": None,
        "_fitStop": threading.Event(),
        "_fitThread": watcher,
    }

    _, elapsed, max_gap = asyncio.run(
        _measure_loop_gap(controller._end_account_session_async, session)
    )

    assert elapsed >= 0.3
    assert max_gap < 0.15
    assert not watcher.is_alive()
    assert controller._account_history[0]["script"] == "test-script"


def test_task_session_teardown_ime_join_does_not_block_event_loop(runtime_module, tmp_path):
    controller = runtime_module.RuntimeController(
        lambda: runtime_module.RuntimeSettings(), tmp_path
    )
    watcher = threading.Thread(target=lambda: time.sleep(0.35), daemon=True)
    watcher.start()
    session = controller._begin_task_session(None)
    session["ime"] = {
        "switched": False,
        "restoreEnabled": True,
        "_stop": threading.Event(),
        "_thread": watcher,
    }

    _, elapsed, max_gap = asyncio.run(
        _measure_loop_gap(controller._end_task_session_async, session)
    )

    assert elapsed >= 0.3
    assert max_gap < 0.15
    assert not watcher.is_alive()
    assert controller._task_session is None
    assert controller._task_depth == 0
    assert controller._last_input is not None


def test_elevated_helper_calls_are_serialized(plugin_module, monkeypatch):
    plugin = plugin_module.BetterMasPlugin(config=None, record=None)
    monkeypatch.setattr(plugin_module, "_verify_settings_request", lambda request, p: True)
    monkeypatch.setattr(plugin_module, "_status_payload", lambda: {"enabled": True})

    active = 0
    peak = 0
    counter_lock = threading.Lock()

    def slow_helper(payload: dict) -> dict:
        nonlocal active, peak
        with counter_lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.2)
        with counter_lock:
            active -= 1
        if payload.get("action") == "verify":
            return {"ok": True, "data": {"source": "input", "credential": {"status": "ok"}}}
        return {"ok": True, "message": "设置已应用"}

    monkeypatch.setattr(plugin_module, "_run_elevated_helper", slow_helper)

    async def both():
        return await asyncio.gather(
            plugin.apply(
                _FakeRequest(
                    {"enabled": True, "userName": "Player", "domain": "PC", "password": "pw"}
                )
            ),
            plugin.verify(
                _FakeRequest({"userName": "Player", "domain": "PC", "password": "pw"})
            ),
        )

    results, elapsed, max_gap = asyncio.run(_measure_loop_gap(both))

    assert [result["code"] for result in results] == [200, 200]
    assert peak == 1
    assert elapsed >= 0.35
    assert max_gap < 0.15


def test_cancelled_task_teardown_still_runs_completion_callback(runtime_module, tmp_path):
    loop_threads: list[int] = []
    callback_threads: list[int] = []
    ended = threading.Event()

    def on_task_ended() -> None:
        callback_threads.append(threading.get_ident())
        ended.set()

    controller = runtime_module.RuntimeController(
        lambda: runtime_module.RuntimeSettings(),
        tmp_path,
        task_ended_callback=on_task_ended,
    )
    watcher = threading.Thread(target=lambda: time.sleep(0.35), daemon=True)
    watcher.start()
    session = controller._begin_task_session(None)
    session["ime"] = {
        "switched": False,
        "restoreEnabled": True,
        "_stop": threading.Event(),
        "_thread": watcher,
    }
    controller._begin_task_session = lambda expander=None: session

    async def original(_self):
        await asyncio.Event().wait()

    async def scenario():
        loop_threads.append(threading.get_ident())
        wrapped = controller._make_run_task_wrapper(original)
        task = asyncio.create_task(wrapped(type("ScriptExpander", (), {})()))
        await asyncio.sleep(0.05)
        task.cancel()
        for _ in range(100):
            if controller._task_session is None:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return ended.is_set()

    finished = asyncio.run(scenario())

    assert finished is True
    assert controller._last_input is not None
    assert controller._task_depth == 0
    assert controller._task_session is None
    assert not watcher.is_alive()
    assert callback_threads == loop_threads


def test_cancelled_task_waits_for_teardown_before_next_task_starts(runtime_module, tmp_path):
    events: list[str] = []

    def on_task_ended() -> None:
        events.append("old-ended")

    controller = runtime_module.RuntimeController(
        lambda: runtime_module.RuntimeSettings(),
        tmp_path,
        task_ended_callback=on_task_ended,
    )
    watcher = threading.Thread(target=lambda: time.sleep(0.35), daemon=True)
    watcher.start()
    old_session = controller._begin_task_session(None)
    old_session["ime"] = {
        "switched": False,
        "restoreEnabled": True,
        "_stop": threading.Event(),
        "_thread": watcher,
    }
    controller._begin_task_session = lambda expander=None: old_session

    async def original(_self):
        await asyncio.Event().wait()

    async def scenario():
        wrapped = controller._make_run_task_wrapper(original)
        old_task = asyncio.create_task(wrapped(type("ScriptExpander", (), {})()))
        await asyncio.sleep(0.05)
        old_task.cancel()
        for _ in range(100):
            if controller._task_session is None:
                break
            await asyncio.sleep(0.01)
        old_task.cancel()
        cancel_started = time.perf_counter()
        with pytest.raises(asyncio.CancelledError):
            await old_task
        waited = time.perf_counter() - cancel_started
        ended_before_return = events == ["old-ended"]
        controller._begin_task_session = (
            lambda expander=None: controller.__class__._begin_task_session(controller, expander)
        )
        new_session = controller._begin_task_session(None)
        events.append("new-started")
        return waited, ended_before_return, new_session

    waited, ended_before_return, new_session = asyncio.run(scenario())

    assert waited >= 0.2
    assert ended_before_return is True
    assert events == ["old-ended", "new-started"]
    assert controller._task_session is new_session
    assert controller._task_depth == 1
    assert not watcher.is_alive()


def test_task_wrapper_awaits_async_teardown(runtime_module, tmp_path):
    controller = runtime_module.RuntimeController(
        lambda: runtime_module.RuntimeSettings(), tmp_path
    )
    session = {"ime": None}
    ended: list[dict] = []
    controller._begin_task_session = lambda expander=None: session

    async def fake_end_async(target):
        ended.append(target)

    def fail_sync(_session):
        raise AssertionError("任务包装器不应在事件循环线程同步收尾")

    controller._end_task_session_async = fake_end_async
    controller._end_task_session = fail_sync

    async def original(_self):
        return "ok"

    wrapped = controller._make_run_task_wrapper(original)
    task_obj = type("ScriptExpander", (), {})()
    assert asyncio.run(wrapped(task_obj)) == "ok"
    assert ended == [session]
