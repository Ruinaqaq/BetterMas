"""分辨率快照时机、宿主显示事务让位与重叠账号会话合并的回归测试。"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas"
GAME_KEY = r"Software\Hypergryph\Endfield"


@pytest.fixture(scope="module")
def rt_env():
    pkg_name = "_bettermas_runtime_resolution_testpkg"
    package = types.ModuleType(pkg_name)
    package.__path__ = [str(SRC_DIR)]
    sys.modules[pkg_name] = package
    sys.modules[f"{pkg_name}.winapi"] = types.ModuleType(f"{pkg_name}.winapi")
    try:
        resolution = importlib.import_module(f"{pkg_name}.resolution")
        runtime = importlib.import_module(f"{pkg_name}.runtime")
        yield SimpleNamespace(resolution=resolution, runtime=runtime)
    finally:
        for name in [
            key
            for key in list(sys.modules)
            if key == pkg_name or key.startswith(pkg_name + ".")
        ]:
            sys.modules.pop(name, None)


class _FakeKey:
    def __init__(self, registry, path: str) -> None:
        self.registry = registry
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self) -> None:
        return None


class _FakeRegistry:
    HKEY_CURRENT_USER = "HKCU"
    KEY_QUERY_VALUE = 1
    KEY_SET_VALUE = 2
    REG_DWORD = 4
    REG_SZ = 1

    def __init__(self, keys: dict[str, dict[str, tuple[object, int]]] | None = None) -> None:
        self.keys = {path: dict(values) for path, values in (keys or {}).items()}
        self.writes: list[tuple[str, str, int, object]] = []

    def OpenKey(self, root, path, reserved=0, access=0):
        if path not in self.keys:
            raise FileNotFoundError(path)
        return _FakeKey(self, path)

    def CreateKeyEx(self, root, path, reserved=0, access=0):
        self.keys.setdefault(path, {})
        return _FakeKey(self, path)

    def QueryValueEx(self, key, name):
        values = self.keys.get(key.path, {})
        if name not in values:
            raise FileNotFoundError(name)
        return values[name]

    def SetValueEx(self, key, name, reserved, value_type, value):
        self.writes.append((key.path, name, int(value_type), value))
        self.keys.setdefault(key.path, {})[name] = (value, int(value_type))

    def DeleteValue(self, key, name):
        values = self.keys.get(key.path, {})
        if name not in values:
            raise FileNotFoundError(name)
        del values[name]

    def get(self, path: str, name: str):
        return self.keys.get(path, {}).get(name, (None, None))[0]

    def set(self, path: str, name: str, value, value_type: int = 4) -> None:
        self.keys.setdefault(path, {})[name] = (value, value_type)


def _make_game_exe(tmp_path: Path) -> Path:
    root = tmp_path / "game"
    root.mkdir(parents=True, exist_ok=True)
    exe = root / "Endfield.exe"
    exe.write_bytes(b"")
    data_dir = root / "Endfield_Data"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "app.info").write_text("Hypergryph\nEndfield\n", encoding="utf-8")
    return exe


def _initial_values(resolution, width: int = 2560, height: int = 1440):
    return {
        resolution._WIDTH_VALUE: (width, 4),
        resolution._HEIGHT_VALUE: (height, 4),
        resolution._WINDOW_WIDTH_VALUE: (width, 4),
        resolution._WINDOW_HEIGHT_VALUE: (height, 4),
        resolution._USE_NATIVE_VALUE: (0, 4),
        resolution._FULLSCREEN_MODE_VALUE: (3, 4),
        resolution._LEGACY_IS_FULLSCREEN_VALUE: (0, 4),
    }


class _FakeHostDisplay:
    FIELDS = {
        "Screenmanager Resolution Width_h182942802": "width",
        "Screenmanager Resolution Height_h2627697771": "height",
        "Screenmanager Fullscreen mode_h3630240806": 3,
    }

    def __init__(self, registry: _FakeRegistry, record: Path, exe: Path) -> None:
        self.registry = registry
        self.record = record
        self.exe = exe

    def apply(self, width: int, height: int) -> None:
        changes = []
        for name, source in self.FIELDS.items():
            new_value = (
                width
                if source == "width"
                else height
                if source == "height"
                else source
            )
            old_value = self.registry.get(GAME_KEY, name)
            if old_value != new_value:
                changes.append([GAME_KEY, name, old_value, new_value])
        if not changes:
            return
        self.record.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.record.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"path": str(self.exe), "changes": changes}),
            encoding="utf-8",
        )
        temporary.replace(self.record)
        for key, name, _old, new_value in changes:
            self.registry.set(key, name, new_value)

    def restore(self) -> None:
        if not self.record.exists():
            return
        backup = json.loads(self.record.read_text(encoding="utf-8"))
        conflict = False
        for key, name, old_value, new_value in reversed(backup["changes"]):
            current = self.registry.get(key, name)
            if current == old_value:
                continue
            if current != new_value:
                conflict = True
                continue
            self.registry.set(key, name, old_value)
        if conflict:
            raise RuntimeError("检测到外部改动，已保留冲突项和原始显示设置备份")
        self.record.unlink()


def _apply_maafw_override(registry, resolution, exe: Path, tmp_path: Path):
    registry_path = resolution.resolve_unity_registry_path(exe)
    values = {}
    for name in resolution.UNITY_MANAGED_VALUES:
        value, value_type = registry.keys[registry_path].get(name, (None, None))
        if value is None:
            values[name] = {"exists": False}
        else:
            values[name] = {"exists": True, "type": value_type, "value": value}
    digest = hashlib.sha256(registry_path.casefold().encode("utf-8")).hexdigest()[:16]
    journal = tmp_path / "data" / "maafw_resolution_journal" / f"{digest}.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(
        json.dumps({"registryPath": registry_path, "values": values}),
        encoding="utf-8",
    )
    for name, value in (
        (resolution._WIDTH_VALUE, 1920),
        (resolution._HEIGHT_VALUE, 1080),
        (resolution._WINDOW_WIDTH_VALUE, 1920),
        (resolution._WINDOW_HEIGHT_VALUE, 1080),
        (resolution._USE_NATIVE_VALUE, 0),
        (resolution._FULLSCREEN_MODE_VALUE, 3),
        (resolution._LEGACY_IS_FULLSCREEN_VALUE, 0),
    ):
        registry.set(registry_path, name, value)
    return journal


def _restore_maafw_override(registry, resolution, journal: Path) -> None:
    data = json.loads(journal.read_text(encoding="utf-8"))
    for name, item in data["values"].items():
        if item.get("exists"):
            registry.set(data["registryPath"], name, item["value"], int(item["type"]))
        else:
            registry.keys.get(data["registryPath"], {}).pop(name, None)
    journal.unlink()


class _FakeWinapi:
    def is_process_running(self, name: str) -> bool:
        return False

    def restore_window_state(self, state):
        return {"ok": True, "message": "已还原游戏窗口"}

    def process_exe_path(self, pid: int):
        return None

    def find_process_windows(self, name: str):
        return []

    def client_size(self, hwnd: int):
        return (0, 0)

    def apply_window_resolution(self, hwnd: int, width: int, height: int, mode: str):
        return {"ok": True, "hwnd": hwnd, "client": [width, height]}


class UserExpander:
    pass


class AutoProxyTask:
    pass


class MaaEndExpander(UserExpander):
    pass


def _make_task(cls, exe: Path):
    task = cls()
    game = SimpleNamespace(Type="Client", Path=str(exe), ProcessName="Endfield.exe")
    script = SimpleNamespace(ScriptPath="", ScriptPathRaw="")
    info = SimpleNamespace(Name="MaaEnd")
    task.script_config = SimpleNamespace(Game=game, Script=script, Info=info)
    task.game_path = str(exe)
    task.game_manager = None
    return task


def _make_controller(rt_env, tmp_path: Path, monkeypatch):
    resolution = rt_env.resolution
    runtime = rt_env.runtime
    settings = runtime.RuntimeSettings(
        fixed_resolution_enabled=True,
        game_resolutions="MaaEnd = 1920x1080 窗口",
        restore_resolution_after_task=True,
        ime_enabled=False,
        log_summary_enabled=False,
        activity_enabled=False,
    )
    controller = runtime.RuntimeController(lambda: settings, tmp_path / "bettermas-data")
    started: list[dict] = []
    monkeypatch.setattr(controller, "_start_window_fit", lambda session: started.append(session))
    monkeypatch.setattr(controller, "_start_launch_fallback", lambda session: None)
    monkeypatch.setattr(runtime, "winapi", _FakeWinapi())
    monkeypatch.setattr(resolution, "_winreg", _FakeRegistry())
    return controller, started


def _setup_registry(resolution, exe: Path):
    registry_path = resolution.resolve_unity_registry_path(exe)
    return _FakeRegistry({registry_path: _initial_values(resolution)})


def test_nested_expander_and_autoproxy_share_account_session(rt_env, tmp_path, monkeypatch):
    resolution = rt_env.resolution
    runtime = rt_env.runtime
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    controller, started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)

    outer = _make_task(MaaEndExpander, exe)
    inner = _make_task(AutoProxyTask, exe)
    assert runtime.RuntimeController._classify_task_run(outer) == ("account", outer)
    assert runtime.RuntimeController._classify_task_run(inner) == ("account", inner)

    outer_session = controller._begin_account_session(outer)
    inner_session = controller._begin_account_session(inner)
    assert outer_session is not None
    assert inner_session is outer_session
    assert len(controller._account_sessions) == 1
    assert started == [outer_session]
    assert int(outer_session["_refs"]) == 2

    snap_id = resolution.journal_key(str(exe))
    before = controller.journal.read()["pendingResolution"][snap_id]
    assert before["resolution"] == "2560×1440"

    controller._end_account_session(inner_session)
    assert not outer_session.get("_finalized")
    assert int(outer_session["_refs"]) == 1
    after_inner = controller.journal.read()["pendingResolution"][snap_id]
    assert after_inner == before
    assert not controller._account_history

    controller._end_account_session(outer_session)
    assert outer_session.get("_finalized")
    assert snap_id not in controller.journal.read()["pendingResolution"]
    assert len(controller._account_history) == 1
    assert not controller._account_sessions


def test_endfield_host_display_transaction_restore_lifecycle(rt_env, tmp_path, monkeypatch):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    local_app_data = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.chdir(tmp_path)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)
    record = local_app_data / "AUTO-MAS" / "hypergryph_launcher" / "display.json"
    host = _FakeHostDisplay(registry, record, exe)

    session = controller._begin_account_session(_make_task(MaaEndExpander, exe))
    assert session["snapshot"]["resolution"] == "2560×1440"

    host.apply(1280, 720)
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 1280
    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 2881)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1620)

    controller._end_account_session(session)
    host.restore()

    assert not record.exists()
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1440
    assert resolution.journal_key(str(exe)) not in controller.journal.read()["pendingResolution"]


def test_session_started_during_host_transaction_uses_host_old_baseline(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    local_app_data = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.chdir(tmp_path)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)
    record = local_app_data / "AUTO-MAS" / "hypergryph_launcher" / "display.json"
    host = _FakeHostDisplay(registry, record, exe)

    host.apply(1280, 720)
    session = controller._begin_account_session(_make_task(MaaEndExpander, exe))
    assert session["snapshot"]["resolution"] == "2560×1440"
    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 2881)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1620)

    controller._end_account_session(session)
    host.restore()

    assert not record.exists()
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1440


def test_maafw_override_restored_before_bettermas_finalize(rt_env, tmp_path, monkeypatch):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.chdir(tmp_path)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)

    journal = _apply_maafw_override(registry, resolution, exe, tmp_path)
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 1920
    session = controller._begin_account_session(_make_task(MaaEndExpander, exe))
    assert session["snapshot"]["resolution"] == "2560×1440"

    _restore_maafw_override(registry, resolution, journal)
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    controller._end_account_session(session)

    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1440
    assert resolution.journal_key(str(exe)) not in controller.journal.read()["pendingResolution"]


def test_maafw_override_restored_after_bettermas_finalize(rt_env, tmp_path, monkeypatch):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.chdir(tmp_path)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)

    journal = _apply_maafw_override(registry, resolution, exe, tmp_path)
    session = controller._begin_account_session(_make_task(MaaEndExpander, exe))
    controller._end_account_session(session)
    _restore_maafw_override(registry, resolution, journal)

    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1440
    assert resolution.journal_key(str(exe)) not in controller.journal.read()["pendingResolution"]


def test_direct_snapshot_and_restore_use_host_display_backup_baseline(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    local_app_data = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.chdir(tmp_path)
    record = local_app_data / "AUTO-MAS" / "hypergryph_launcher" / "display.json"
    host = _FakeHostDisplay(registry, record, exe)

    host.apply(1280, 720)
    snapshot = resolution.capture_unity_snapshot(exe, registry_module=registry)
    assert snapshot["resolution"] == "2560×1440"

    wrong = dict(snapshot)
    values = dict(snapshot["values"])
    values[resolution._WIDTH_VALUE] = {"exists": True, "type": 4, "value": 2881}
    values[resolution._HEIGHT_VALUE] = {"exists": True, "type": 4, "value": 1620}
    wrong["values"] = values
    wrong["resolution"] = "2881×1620"
    result = resolution.restore_unity_snapshot(wrong, registry_module=registry)
    assert result["ok"]
    host.restore()
    assert not record.exists()
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1440


def test_restore_unity_snapshot_writes_only_changed_values(rt_env, tmp_path):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    snapshot = resolution.capture_unity_snapshot(exe, registry_module=registry)
    assert snapshot["resolution"] == "2560×1440"

    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 2881)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1620)
    registry.writes.clear()
    result = resolution.restore_unity_snapshot(snapshot, registry_module=registry)
    assert result["ok"] and result["changed"]
    written = {name for _path, name, _type, _value in registry.writes}
    assert written == {resolution._WIDTH_VALUE, resolution._HEIGHT_VALUE}
    assert registry.get(GAME_KEY, resolution._WINDOW_WIDTH_VALUE) == 2560

    registry.writes.clear()
    again = resolution.restore_unity_snapshot(snapshot, registry_module=registry)
    assert again["ok"] and not again["changed"]
    assert not registry.writes


def test_residual_foreign_snapshot_is_adopted_and_cleared(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)

    snap_id = resolution.journal_key(str(exe))
    residual = resolution.capture_unity_snapshot(exe, registry_module=registry)
    residual["ownerToken"] = "previous-process:1"
    def _seed(data):
        data["pendingResolution"][snap_id] = residual
    controller.journal.update(_seed)

    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 1920)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1080)
    session = controller._begin_account_session(_make_task(MaaEndExpander, exe))
    assert session is not None
    assert session["snapshot"]["resolution"] == "2560×1440"
    pending = controller.journal.read()["pendingResolution"][snap_id]
    assert pending["ownerToken"] == session["ownerToken"]
    assert pending["resolution"] == "2560×1440"

    controller._end_account_session(session)
    assert snap_id not in controller.journal.read()["pendingResolution"]
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1440


def test_residual_snapshot_without_restore_needed_is_cleared(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)
    snap_id = resolution.journal_key(str(exe))
    residual = resolution.capture_unity_snapshot(exe, registry_module=registry)
    residual["ownerToken"] = "old-owner"
    def _seed(data):
        data["pendingResolution"][snap_id] = residual
    controller.journal.update(_seed)

    session = controller._begin_account_session(_make_task(MaaEndExpander, exe))
    controller._end_account_session(session)
    assert snap_id not in controller.journal.read()["pendingResolution"]


def test_same_controller_deferred_snapshot_keeps_earlier_baseline(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)

    snap_id = resolution.journal_key(str(exe))
    earlier = resolution.capture_unity_snapshot(exe, registry_module=registry)
    earlier["ownerToken"] = f"{controller._instance_token}:99"
    def _seed(data):
        data["pendingResolution"][snap_id] = earlier
    controller.journal.update(_seed)

    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 1920)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1080)
    session = controller._begin_account_session(_make_task(MaaEndExpander, exe))
    assert session is not None
    assert session["snapshot"]["resolution"] == "2560×1440"
    pending = controller.journal.read()["pendingResolution"][snap_id]
    assert pending["ownerToken"] == session["ownerToken"]
    assert pending["resolution"] == "2560×1440"
    controller._end_account_session(session)
    assert snap_id not in controller.journal.read()["pendingResolution"]
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1440


def test_hypergryph_hdr_only_backup_is_not_a_resolution_baseline(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    local_app_data = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.chdir(tmp_path)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)
    record = local_app_data / "AUTO-MAS" / "hypergryph_launcher" / "display.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(
            {
                "path": str(exe),
                "changes": [["HKLM\\Graphics", "AutoHDR", 0, 1]],
            }
        ),
        encoding="utf-8",
    )
    assert resolution.host_display_transaction(exe) is None

    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 2881)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1620)
    session = {
        "restoreEnabled": True,
        "snapshot": None,
        "snapshotId": None,
        "ownerToken": "session-1",
        "gameExe": str(exe),
    }
    controller._ensure_baseline_snapshot(
        session, str(exe), stage="window_pre_apply"
    )
    assert session["snapshot"] is None


def test_window_pre_apply_keeps_baseline_detected_during_capture(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    rt_env.runtime
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)
    original_capture = resolution.capture_unity_snapshot

    def _capture_with_host_baseline(*args, **kwargs):
        snap = original_capture(*args, **kwargs)
        snap["baselineSource"] = "hypergryph"
        return snap

    monkeypatch.setattr(resolution, "capture_unity_snapshot", _capture_with_host_baseline)
    monkeypatch.setattr(resolution, "host_display_transaction", lambda *a, **k: None)
    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 2881)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1620)
    session = {
        "restoreEnabled": True,
        "snapshot": None,
        "snapshotId": None,
        "ownerToken": "session-2",
        "gameExe": str(exe),
    }
    controller._ensure_baseline_snapshot(session, str(exe), stage="window_pre_apply")
    assert session["snapshot"] is not None
    assert session["snapshot"]["baselineSource"] == "hypergryph"


def test_deferred_restore_keeps_newer_owner_pending_entry(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    runtime = rt_env.runtime
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)

    snap_id = resolution.journal_key(str(exe))
    old_snap = resolution.capture_unity_snapshot(exe, registry_module=registry)
    old_snap["ownerToken"] = "old-owner"
    newer = dict(old_snap)
    newer["ownerToken"] = "new-owner"

    def _seed(data):
        data["pendingResolution"][snap_id] = newer

    controller.journal.update(_seed)
    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 1920)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1080)
    registry.writes.clear()

    class _InlineThread:
        def __init__(self, target=None, args=(), kwargs=None, **extra):
            self.target = target
            self.args = args
            self.kwargs = kwargs or {}

        def start(self):
            self.target(*self.args, **self.kwargs)

    class _Stop:
        def is_set(self):
            return False

        def wait(self, _timeout):
            return False

    monkeypatch.setattr(runtime.threading, "Thread", _InlineThread)
    controller._stop = _Stop()
    controller._start_deferred_restore(snap_id, old_snap)
    pending = controller.journal.read()["pendingResolution"]
    assert pending[snap_id]["ownerToken"] == "new-owner"
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 1920
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1080
    assert not registry.writes


def test_deferred_restore_restores_when_owner_matches(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    runtime = rt_env.runtime
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)

    snap_id = resolution.journal_key(str(exe))
    snap = resolution.capture_unity_snapshot(exe, registry_module=registry)
    snap["ownerToken"] = "owner-1"

    def _seed(data):
        data["pendingResolution"][snap_id] = snap

    controller.journal.update(_seed)
    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 1920)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1080)

    class _InlineThread:
        def __init__(self, target=None, args=(), kwargs=None, **extra):
            self.target = target
            self.args = args
            self.kwargs = kwargs or {}

        def start(self):
            self.target(*self.args, **self.kwargs)

    class _Stop:
        def is_set(self):
            return False

        def wait(self, _timeout):
            return False

    monkeypatch.setattr(runtime.threading, "Thread", _InlineThread)
    controller._stop = _Stop()
    controller._start_deferred_restore(snap_id, snap)
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1440
    assert snap_id not in controller.journal.read()["pendingResolution"]


def test_deferred_restore_retries_after_transient_journal_read_failure(
    rt_env, tmp_path, monkeypatch, caplog
):
    resolution = rt_env.resolution
    runtime = rt_env.runtime
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    controller, _started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)

    snap_id = resolution.journal_key(str(exe))
    snap = resolution.capture_unity_snapshot(exe, registry_module=registry)
    snap["ownerToken"] = "owner-1"

    def _seed(data):
        data["pendingResolution"][snap_id] = snap

    controller.journal.update(_seed)
    registry.set(GAME_KEY, resolution._WIDTH_VALUE, 1920)
    registry.set(GAME_KEY, resolution._HEIGHT_VALUE, 1080)

    real_read_checked = controller.journal.read_checked
    calls = {"count": 0}

    def _flaky_read_checked():
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return real_read_checked()

    monkeypatch.setattr(controller.journal, "read_checked", _flaky_read_checked)

    class _InlineThread:
        def __init__(self, target=None, args=(), kwargs=None, **extra):
            self.target = target
            self.args = args
            self.kwargs = kwargs or {}

        def start(self):
            self.target(*self.args, **self.kwargs)

    class _Stop:
        def is_set(self):
            return False

        def wait(self, _timeout):
            return False

    monkeypatch.setattr(runtime.threading, "Thread", _InlineThread)
    controller._stop = _Stop()
    with caplog.at_level(logging.WARNING, logger="bettermas"):
        controller._start_deferred_restore(snap_id, snap)
    assert calls["count"] >= 2
    assert registry.get(GAME_KEY, resolution._WIDTH_VALUE) == 2560
    assert registry.get(GAME_KEY, resolution._HEIGHT_VALUE) == 1440
    assert snap_id not in controller.journal.read()["pendingResolution"]
    assert any("读取 journal 失败" in record.message for record in caplog.records)


def test_finished_window_fit_loop_restarts_for_next_nested_account(
    rt_env, tmp_path, monkeypatch
):
    resolution = rt_env.resolution
    exe = _make_game_exe(tmp_path)
    registry = _setup_registry(resolution, exe)
    controller, started = _make_controller(rt_env, tmp_path, monkeypatch)
    monkeypatch.setattr(resolution, "_winreg", registry)

    threads: list[dict] = []

    class _FitThread:
        def __init__(self):
            self.alive = True

        def is_alive(self):
            return self.alive

        def join(self, timeout=None):
            return None

    class _FitStop:
        def set(self):
            return None

    def _start(session):
        started.append(session)
        thread = _FitThread()
        threads.append({"thread": thread})
        session["_fitThread"] = thread
        session["_fitStop"] = _FitStop()

    monkeypatch.setattr(controller, "_start_window_fit", _start)
    outer = _make_task(MaaEndExpander, exe)
    inner1 = _make_task(AutoProxyTask, exe)
    outer_session = controller._begin_account_session(outer)
    inner_session = controller._begin_account_session(inner1)
    assert inner_session is outer_session
    assert len(started) == 1
    controller._end_account_session(inner_session)
    assert int(outer_session["_refs"]) == 1

    threads[0]["thread"].alive = False
    inner2 = _make_task(AutoProxyTask, exe)
    resumed = controller._begin_account_session(inner2)
    assert resumed is outer_session
    assert len(started) == 2
    assert int(outer_session["_refs"]) == 2
    controller._end_account_session(resumed)
    controller._end_account_session(outer_session)
    assert len(controller._account_history) == 1
