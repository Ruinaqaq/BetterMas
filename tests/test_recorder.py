"""内置失败录屏：自动清理策略与随通知附送回归测试。"""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def recorder_modules(monkeypatch):
    fake = types.ModuleType("auto_mas_core")
    fake.__path__ = []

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

    monkeypatch.setitem(sys.modules, "auto_mas_core", fake)
    monkeypatch.setitem(sys.modules, "auto_mas_core.host", host_mod)
    monkeypatch.setitem(sys.modules, "auto_mas_core.host.utils", utils_mod)
    monkeypatch.setitem(sys.modules, "auto_mas_core.execution_session", exec_mod)
    monkeypatch.syspath_prepend(str(ROOT / "src"))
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
        recorder = importlib.import_module("bettermas.recorder")
        control = importlib.import_module("bettermas.recorder_control")
        yield recorder, control
    finally:
        for name in list(sys.modules):
            if name == "bettermas" or name.startswith("bettermas."):
                sys.modules.pop(name, None)
        sys.modules.update(existing)


def _recording(path: Path, size: int, mtime: float) -> Path:
    path.write_bytes(b"x" * size)
    os.utime(path, (mtime, mtime))
    return path


def _plugin_config(tmp_path: Path, **overrides):
    replay_dir = tmp_path / "replays"
    recorder_values = {
        "Enabled": False,
        "CaptureMode": "fullscreen",
        "Resolution": "original",
        "Fps": 30,
        "BufferSeconds": 60,
        "SegmentSeconds": 8,
        "ShowCursor": True,
        "RecordSystemAudio": False,
        "HardwareEncoding": True,
        "AutoSnapshotOnLogError": True,
        "AttachToNotification": False,
        "SaveDir": str(replay_dir),
        "AutoCleanMode": "off",
        "AutoCleanDays": 0,
        "AutoCleanSizeGB": 5.0,
    }
    recorder_values.update(overrides)
    plugin = types.SimpleNamespace(
        config=types.SimpleNamespace(
            Recorder=types.SimpleNamespace(**recorder_values),
            LogSummary=types.SimpleNamespace(Days=7),
        )
    )
    return plugin, replay_dir


def test_capture_cli_args_normalize_and_include_window_processes(recorder_modules):
    recorder, _control = recorder_modules

    assert recorder.normalize_capture_mode("WINDOW") == "window"
    assert recorder.normalize_capture_mode("invalid") == "fullscreen"
    assert recorder._capture_args("window", ("YuanShen.exe", "BetterGI.exe")) == [
        "--capture-mode",
        "window",
        "--window-processes",
        "YuanShen.exe,BetterGI.exe",
    ]
    assert recorder._capture_args("fullscreen", ("YuanShen.exe",)) == [
        "--capture-mode",
        "fullscreen",
    ]


def test_buffer_seconds_options_and_normalization(recorder_modules, tmp_path):
    recorder, control = recorder_modules

    assert recorder.BUFFER_SECONDS_OPTIONS == (60, 180, 300, 600)
    assert [
        recorder.normalize_buffer_seconds(value)
        for value in (0, 15, 30, 45, 60, 90, 120, 150, 180, 225, 240, 300, 450, 600, 900)
    ] == [60, 60, 60, 60, 60, 60, 180, 180, 180, 180, 300, 300, 600, 600, 600]
    assert recorder.normalize_buffer_seconds("invalid") == 60
    assert recorder.normalize_buffer_seconds(None) == 60
    plugin, _replay_dir = _plugin_config(tmp_path, BufferSeconds=45)
    controller = control.RecorderController(plugin, tmp_path / "recorder")
    assert controller.options().buffer_seconds == 60
    assert controller.snapshot()["bufferSeconds"] == 60

    plugin.config.Recorder.BufferSeconds = 240
    assert controller.options().buffer_seconds == 300
    assert controller.snapshot()["bufferSeconds"] == 300

    plugin.config.Recorder.BufferSeconds = 600
    assert controller.options().buffer_seconds == 600
    assert controller.snapshot()["bufferSeconds"] == 600


def test_normalize_fps_options_and_legacy_fallback(
    recorder_modules, tmp_path
):
    recorder, control = recorder_modules

    assert recorder.FPS_OPTIONS == (30, 60, 90, 120)
    assert [
        recorder.normalize_fps(value)
        for value in (15, 24, 30, 45, 60, 90, 120, "invalid", None)
    ] == [30, 30, 30, 30, 60, 90, 120, 30, 30]

    plugin, _replay_dir = _plugin_config(tmp_path, Fps=120)
    controller = control.RecorderController(plugin, tmp_path / "recorder")
    assert controller.options().fps == 120
    assert controller.snapshot()["fps"] == 120

    plugin.config.Recorder.Fps = 24
    assert controller.options().fps == 30
    assert controller.snapshot()["fps"] == 30


def test_record_system_audio_option_and_cli_args(
    recorder_modules, monkeypatch, tmp_path
):
    recorder, control = recorder_modules
    plugin, _replay_dir = _plugin_config(tmp_path, RecordSystemAudio=True)
    controller = control.RecorderController(plugin, tmp_path / "recorder")
    assert controller.options().record_system_audio is True
    assert controller.snapshot()["recordSystemAudio"] is True

    captured: list[tuple] = []

    async def fake_run_process(*args, **_kwargs):
        captured.append(args)
        output = Path(args[args.index("--output") + 1])
        output.write_bytes(b"video")
        return types.SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(
        recorder.ProcessRunner,
        "run_process",
        staticmethod(fake_run_process),
        raising=False,
    )
    monkeypatch.setattr(recorder, "_video_probe", lambda _path: (1, 15.0, 640, 480))
    output = tmp_path / "test.mp4"
    asyncio.run(
        recorder.record_once(
            Path("recorder.exe"),
            output,
            seconds=1,
            fps=15,
            resolution="original",
            capture_mode="window",
            window_processes=("YuanShen.exe", "StarRail.exe"),
            show_cursor=True,
            record_system_audio=True,
            hardware_encoding=False,
        )
    )
    args = captured[0]
    assert args[args.index("--system-audio") + 1] == "1"
    assert args[args.index("--hw") + 1] == "0"
    assert args[args.index("--capture-mode") + 1] == "window"
    assert (
        args[args.index("--window-processes") + 1]
        == "YuanShen.exe,StarRail.exe"
    )


def test_open_location_without_replay_opens_save_directory(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    plugin, replay_dir = _plugin_config(tmp_path)
    controller = control.RecorderController(plugin, tmp_path / "recorder")
    opened: list[Path] = []

    async def fake_open_folder(folder: Path):
        opened.append(Path(folder))

    async def fake_reveal(_path: Path):
        raise AssertionError("没有最近录制文件时不应调用 _reveal")

    monkeypatch.setattr(control, "_open_folder", fake_open_folder)
    monkeypatch.setattr(control, "_reveal", fake_reveal)

    asyncio.run(controller.open_location())

    assert opened == [replay_dir]
    assert replay_dir.is_dir()


def test_open_location_with_replay_reveals_file(recorder_modules, monkeypatch, tmp_path):
    _recorder, control = recorder_modules
    plugin, replay_dir = _plugin_config(tmp_path)
    controller = control.RecorderController(plugin, tmp_path / "recorder")
    replay_dir.mkdir(parents=True, exist_ok=True)
    replay = replay_dir / "replay_test.mp4"
    replay.write_bytes(b"video")
    controller._last_path = replay
    revealed: list[Path] = []

    async def fake_reveal(path: Path):
        revealed.append(path)

    async def fake_open_folder(_folder: Path):
        raise AssertionError("已有最近录制文件时不应只打开目录")

    monkeypatch.setattr(control, "_reveal", fake_reveal)
    monkeypatch.setattr(control, "_open_folder", fake_open_folder)

    asyncio.run(controller.open_location())

    assert revealed == [replay.resolve()]


def test_open_location_stale_replay_falls_back_to_save_directory(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    plugin, replay_dir = _plugin_config(tmp_path)
    replay_dir.mkdir(parents=True, exist_ok=True)
    controller = control.RecorderController(plugin, tmp_path / "recorder")
    controller._last_path = replay_dir / "missing_replay.mp4"
    opened: list[Path] = []

    async def fake_open_folder(folder: Path):
        opened.append(Path(folder))

    async def fake_reveal(_path: Path):
        raise AssertionError("失效录制文件不应调用 _reveal")

    monkeypatch.setattr(control, "_open_folder", fake_open_folder)
    monkeypatch.setattr(control, "_reveal", fake_reveal)

    asyncio.run(controller.open_location())

    assert opened == [replay_dir]
    assert controller._last_path is None


def test_controller_window_capture_passes_process_names_to_daemon(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True, CaptureMode="window")
    process = control.RunningSupportedProcess("YuanShen.exe", 1234, 1)
    monkeypatch.setattr(control, "scan_running_supported_processes", lambda: [process])
    monkeypatch.setattr(control, "current_process_session_id", lambda: 1)
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._tick())

    assert controller.snapshot()["captureMode"] == "window"
    assert len(fake_daemon.instances) == 1
    options = fake_daemon.instances[0].options
    assert options.capture_mode == "window"
    assert "yuanshen.exe" in options.window_processes


def test_merge_video_segments_resizes_window_and_fullscreen_segments(
    recorder_modules, monkeypatch, tmp_path
):
    recorder, _control = recorder_modules

    class _Frame:
        def __init__(self, width: int, height: int):
            self.shape = (height, width, 3)
            self.size = width * height * 3

    class _Capture:
        def __init__(self, path: str):
            self.path = Path(path)
            self.frames = 1
            self.read_count = 0

        def isOpened(self) -> bool:
            return True

        def read(self):
            if self.read_count >= self.frames:
                return False, None
            self.read_count += 1
            if self.path.name == "fullscreen.mp4":
                return True, _Frame(1920, 1080)
            return True, _Frame(800, 600)

        def release(self) -> None:
            return None

    class _Writer:
        instances: list["_Writer"] = []

        def __init__(self, path: str, _fourcc, _fps, size):
            self.path = Path(path)
            self.size = size
            self.written = 0
            self.path.write_bytes(b"mp4")
            type(self).instances.append(self)

        def isOpened(self) -> bool:
            return True

        def write(self, _frame) -> None:
            self.written += 1

        def release(self) -> None:
            return None

    resized: list[tuple[int, int]] = []

    def fake_resize(frame, size, interpolation=None):
        resized.append(tuple(size))
        return _Frame(*size)

    fake_cv2 = types.SimpleNamespace(
        VideoCapture=_Capture,
        VideoWriter=_Writer,
        VideoWriter_fourcc=lambda *_args: 0,
        resize=fake_resize,
        INTER_AREA=1,
        INTER_LINEAR=2,
        CAP_PROP_FRAME_COUNT=7,
        CAP_PROP_FPS=5,
        CAP_PROP_FRAME_WIDTH=3,
        CAP_PROP_FRAME_HEIGHT=4,
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    probe_sizes = {
        "fullscreen.mp4": (1, 30.0, 1920, 1080),
        "window.mp4": (1, 30.0, 800, 600),
    }
    monkeypatch.setattr(
        recorder,
        "_video_probe",
        lambda path: probe_sizes.get(Path(path).name, (2, 30.0, 800, 600)),
    )
    first = tmp_path / "fullscreen.mp4"
    second = tmp_path / "window.mp4"
    first.write_bytes(b"seg")
    second.write_bytes(b"seg")
    output = tmp_path / "merged.mp4"

    recorder.merge_video_segments([first, second], output, 30)

    assert output.is_file()
    # 目标尺寸取最新窗口分段的 800x600，旧的全屏分段被缩放而不是丢弃。
    assert _Writer.instances[0].size == (800, 600)
    assert _Writer.instances[0].written == 2
    assert resized == [(800, 600)]


def test_merge_video_segments_uses_native_helper_and_preserves_audio(
    recorder_modules, monkeypatch, tmp_path
):
    recorder, _control = recorder_modules
    first = tmp_path / "seg_1.mp4"
    second = tmp_path / "seg_2.mp4"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    output = tmp_path / "replay.mp4"
    executable = tmp_path / "LightRecorderCli.exe"
    executable.write_bytes(b"exe")
    calls: list[tuple[list[str], dict]] = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[2]).write_bytes(b"native-mp4")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(recorder.subprocess, "run", fake_run)
    monkeypatch.setattr(recorder, "_video_probe", lambda _path: (2, 30.0, 800, 600))

    result = recorder.merge_video_segments(
        [first, second], output, 30, executable=executable
    )

    assert result == output
    assert output.read_bytes() == b"native-mp4"
    assert calls[0][0] == [
        str(executable),
        "--merge",
        str(tmp_path / "replay.tmp.mp4"),
        str(first),
        str(second),
    ]


def test_merge_video_segments_falls_back_to_opencv_when_native_fails(
    recorder_modules, monkeypatch, tmp_path
):
    recorder, _control = recorder_modules
    segment = tmp_path / "seg.mp4"
    segment.write_bytes(b"a")
    output = tmp_path / "replay.mp4"
    executable = tmp_path / "LightRecorderCli.exe"
    executable.write_bytes(b"exe")

    def fake_run(command, **_kwargs):
        Path(command[2]).write_bytes(b"broken")
        return types.SimpleNamespace(returncode=1, stdout="", stderr="native failed")

    class _Frame:
        shape = (480, 640, 3)
        size = 640 * 480 * 3

    class _Capture:
        def __init__(self, _path: str):
            self.done = False

        def isOpened(self) -> bool:
            return True

        def read(self):
            if self.done:
                return False, None
            self.done = True
            return True, _Frame()

        def release(self) -> None:
            return None

    class _Writer:
        def __init__(self, path: str, _fourcc, _fps, _size):
            self.path = Path(path)
            self.path.write_bytes(b"cv-mp4")

        def isOpened(self) -> bool:
            return True

        def write(self, _frame) -> None:
            return None

        def release(self) -> None:
            return None

    fake_cv2 = types.SimpleNamespace(
        VideoCapture=_Capture,
        VideoWriter=_Writer,
        VideoWriter_fourcc=lambda *_args: 0,
        resize=lambda frame, _size, interpolation=None: frame,
        INTER_AREA=1,
        INTER_LINEAR=2,
        CAP_PROP_FRAME_COUNT=7,
        CAP_PROP_FPS=5,
        CAP_PROP_FRAME_WIDTH=3,
        CAP_PROP_FRAME_HEIGHT=4,
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    monkeypatch.setattr(recorder.subprocess, "run", fake_run)
    monkeypatch.setattr(recorder, "_video_probe", lambda _path: (1, 30.0, 640, 480))

    result = recorder.merge_video_segments(
        [segment], output, 30, executable=executable
    )

    assert result == output
    assert output.read_bytes() == b"cv-mp4"


def test_merge_for_options_passes_native_executable(
    recorder_modules, monkeypatch, tmp_path
):
    recorder, _control = recorder_modules
    buffer_dir = tmp_path / "buffer"
    buffer_dir.mkdir()
    segment = buffer_dir / "seg_000001.mp4"
    segment.write_bytes(b"seg")
    executable = tmp_path / "LightRecorderCli.exe"
    executable.write_bytes(b"exe")
    output = tmp_path / "replay.mp4"
    seen: dict = {}

    monkeypatch.setattr(
        recorder, "collect_recent_segments", lambda *_args, **_kwargs: [segment]
    )

    def fake_merge(segments, target, fps, *, executable=None):
        seen.update(segments=segments, target=target, fps=fps, executable=executable)
        target.write_bytes(b"ok")
        return target

    monkeypatch.setattr(recorder, "merge_video_segments", fake_merge)

    result = recorder._merge_for_options(buffer_dir, output, 30, 30, executable)

    assert result == output
    assert seen["segments"] == [segment]
    assert seen["target"] == output
    assert seen["fps"] == 30
    assert seen["executable"] == executable


def test_video_probe_requires_opencv_lazily(recorder_modules, monkeypatch):
    recorder, _control = recorder_modules
    monkeypatch.setitem(sys.modules, "cv2", None)
    with pytest.raises(recorder.RecorderError, match="OpenCV"):
        recorder._video_probe(Path("missing.mp4"))
    with pytest.raises(recorder.RecorderError, match="OpenCV"):
        recorder.merge_video_segments([Path("segment.mp4")], Path("out.mp4"), 30)


def test_prune_recordings_time_mode_keeps_recent_and_unrelated_files(
    recorder_modules, tmp_path
):
    recorder, _control = recorder_modules
    now = 1_800_000_000.0
    old_ts = now - 10 * 86400
    new_ts = now - 2 * 86400
    replay_old = _recording(tmp_path / "replay_old.mp4", 20, old_ts)
    test_old = _recording(tmp_path / "test_old.mp4", 20, old_ts)
    replay_new = _recording(tmp_path / "replay_new.mp4", 20, new_ts)
    unrelated = _recording(tmp_path / "vacation.mp4", 20, old_ts)
    text = tmp_path / "notes.txt"
    text.write_text("keep", encoding="utf-8")
    os.utime(text, (old_ts, old_ts))

    deleted = recorder.prune_recordings(
        tmp_path,
        mode="time",
        retention_days=7,
        now=now,
    )

    assert {path.name for path in deleted} == {"replay_old.mp4", "test_old.mp4"}
    assert not replay_old.exists()
    assert not test_old.exists()
    assert replay_new.exists()
    assert unrelated.exists()
    assert text.exists()


def test_prune_recordings_size_mode_deletes_oldest_first_and_keeps_latest(
    recorder_modules, tmp_path
):
    recorder, _control = recorder_modules
    now = 1_800_000_000.0
    old = _recording(tmp_path / "replay_old.mp4", 60, now - 300)
    middle = _recording(tmp_path / "test_middle.mp4", 60, now - 200)
    newest = _recording(tmp_path / "replay_new.mp4", 60, now - 100)
    unrelated = _recording(tmp_path / "other.mp4", 500, now - 500)

    deleted = recorder.prune_recordings(
        tmp_path,
        mode="size",
        max_bytes=100,
        protected=(newest,),
    )

    assert [path.name for path in deleted] == ["replay_old.mp4", "test_middle.mp4"]
    assert not old.exists()
    assert not middle.exists()
    # 受保护的本次保存文件不会被删除，且不会误删外部视频。
    assert newest.exists()
    assert unrelated.exists()


def test_prune_recordings_size_mode_stops_once_below_limit(recorder_modules, tmp_path):
    recorder, _control = recorder_modules
    now = 1_800_000_000.0
    first = _recording(tmp_path / "replay_1.mp4", 60, now - 300)
    second = _recording(tmp_path / "replay_2.mp4", 60, now - 200)
    third = _recording(tmp_path / "replay_3.mp4", 60, now - 100)

    deleted = recorder.prune_recordings(tmp_path, mode="size", max_bytes=130, now=now)

    assert [path.name for path in deleted] == ["replay_1.mp4"]
    assert not first.exists()
    assert second.exists() and third.exists()


def test_controller_uses_log_summary_days_and_exposes_cleanup_snapshot(
    recorder_modules, tmp_path
):
    _recorder, control = recorder_modules
    plugin, replay_dir = _plugin_config(
        tmp_path,
        AttachToNotification=True,
        AutoCleanMode="time",
        AutoCleanSizeGB=2.5,
    )
    plugin.config.LogSummary.Days = 14
    controller = control.RecorderController(plugin, tmp_path / "recorder")
    snapshot = controller.snapshot()

    assert snapshot["attachToNotification"] is True
    assert snapshot["autoCleanMode"] == "time"
    assert snapshot["autoCleanDays"] == 0
    assert snapshot["autoCleanSizeGB"] == 2.5
    assert snapshot["cleanupDays"] == 14
    assert snapshot["effectiveSaveDir"] == str(replay_dir)


def test_controller_uses_configured_cleanup_days_over_log_summary(
    recorder_modules, tmp_path
):
    _recorder, control = recorder_modules
    plugin, replay_dir = _plugin_config(
        tmp_path,
        AutoCleanMode="time",
        AutoCleanDays=3,
    )
    plugin.config.LogSummary.Days = 14
    controller = control.RecorderController(plugin, tmp_path / "recorder")
    snapshot = controller.snapshot()

    assert snapshot["autoCleanDays"] == 3
    assert snapshot["cleanupDays"] == 3

    replay_dir.mkdir(parents=True)
    now = time.time()
    old = _recording(replay_dir / "replay_old.mp4", 32, now - 5 * 86400)
    fresh = _recording(replay_dir / "replay_fresh.mp4", 32, now - 1 * 86400)
    deleted = asyncio.run(controller.cleanup_cache(protected=(fresh,)))

    assert [path.name for path in deleted] == ["replay_old.mp4"]
    assert not old.exists()
    assert fresh.exists()


def test_controller_clamps_configured_cleanup_days(recorder_modules, tmp_path):
    _recorder, control = recorder_modules
    plugin, _replay_dir = _plugin_config(tmp_path, AutoCleanMode="time", AutoCleanDays=99)
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    assert controller.configured_clean_days() == 30
    assert controller.cleanup_settings()[1] == 30


def test_controller_cleanup_cache_deletes_expired_recordings(recorder_modules, tmp_path):
    _recorder, control = recorder_modules
    plugin, replay_dir = _plugin_config(tmp_path, AutoCleanMode="time")
    replay_dir.mkdir(parents=True)
    now = time.time()
    old = _recording(replay_dir / "replay_old.mp4", 32, now - 10 * 86400)
    fresh = _recording(replay_dir / "replay_fresh.mp4", 32, now)
    plugin.config.LogSummary.Days = 7
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    deleted = asyncio.run(controller.cleanup_cache(protected=(fresh,)))

    assert [path.name for path in deleted] == ["replay_old.mp4"]
    assert not old.exists()
    assert fresh.exists()


def test_controller_size_mode_cleanup_uses_gb_limit(recorder_modules, tmp_path):
    _recorder, control = recorder_modules
    plugin, replay_dir = _plugin_config(
        tmp_path, AutoCleanMode="size", AutoCleanSizeGB=0.1
    )
    replay_dir.mkdir(parents=True)
    # 0.1 GB 上限下，构造三个远小于上限的录像不会被误删。
    now = time.time()
    files = [
        _recording(replay_dir / f"replay_{index}.mp4", 64, now - (3 - index) * 10)
        for index in range(3)
    ]
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    assert asyncio.run(controller.cleanup_cache()) == []
    assert all(path.exists() for path in files)


def test_attach_to_notification_sends_replay_info(recorder_modules, monkeypatch, tmp_path):
    _recorder, control = recorder_modules
    plugin, replay_dir = _plugin_config(tmp_path, AttachToNotification=True)
    replay_dir.mkdir(parents=True)
    replay = _recording(replay_dir / "replay_demo.mp4", 2 * 1024 * 1024, time.time())
    calls = []

    class _NotifyPayload:
        def __init__(self, *, title, text, **kwargs):
            self.title = title
            self.text = text
            self.kwargs = kwargs

    class _Notify:
        @staticmethod
        async def send_global(payload, **options):
            calls.append((payload, options))
            return types.SimpleNamespace(succeeded=["test"], attempted=1, failed=[])

    notify_mod = types.ModuleType("auto_mas_core.notify")
    notify_mod.Notify = _Notify
    notify_mod.NotifyPayload = _NotifyPayload
    monkeypatch.setitem(sys.modules, "auto_mas_core.notify", notify_mod)
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._notify_replay_saved(replay))

    assert len(calls) == 1
    payload, options = calls[0]
    assert payload.title == "失败回放已保存 · BetterMas"
    assert "replay_demo.mp4" in payload.text
    assert "2.0 MB" in payload.text
    assert "失败历史记录" in payload.text
    assert "保存位置" not in payload.text
    assert str(replay) not in payload.text
    assert options["include_system"] is False
    assert options["attempts"] == 1


def test_attach_to_notification_disabled_skips_dispatch(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    plugin, replay_dir = _plugin_config(tmp_path, AttachToNotification=False)
    replay_dir.mkdir(parents=True)
    replay = _recording(replay_dir / "replay_demo.mp4", 10, time.time())
    calls = []

    class _Notify:
        @staticmethod
        async def send_global(payload, **options):
            calls.append(payload)

    notify_mod = types.ModuleType("auto_mas_core.notify")
    notify_mod.Notify = _Notify
    notify_mod.NotifyPayload = lambda **kwargs: kwargs
    monkeypatch.setitem(sys.modules, "auto_mas_core.notify", notify_mod)
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._notify_replay_saved(replay))

    assert calls == []


class _FakeDaemonRecorder:
    instances: list["_FakeDaemonRecorder"] = []

    def __init__(self, data_dir: Path, options, **kwargs):
        self.data_dir = Path(data_dir)
        self.options = options
        self.buffer_dir = kwargs.get("buffer_dir")
        self.started = False
        self.running = False
        self.stopped = False
        type(self).instances.append(self)

    async def start(self) -> None:
        self.started = True
        self.running = True

    def is_alive(self) -> bool:
        return self.started and not self.stopped

    def consume_error(self) -> str:
        return ""

    async def stop(self) -> None:
        self.stopped = True
        self.running = False

    async def save_replay(self, output_dir: Path) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / "replay_fake.mp4"
        path.write_bytes(b"fake")
        return path

    async def save_snapshot(self, output_dir: Path, *, reason: str = "") -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        suffix = f"_{reason}" if reason else ""
        path = output_dir / f"snapshot_fake{suffix}.mp4"
        path.write_bytes(b"fake")
        return path


def _install_fake_daemon(monkeypatch, control):
    control._FakeDaemonRecorder = None
    _FakeDaemonRecorder.instances = []
    monkeypatch.setattr(control, "DaemonRecorder", _FakeDaemonRecorder)
    return _FakeDaemonRecorder


def test_controller_stays_standby_without_game_or_task(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    monkeypatch.setattr(control, "scan_running_supported_processes", lambda: [])
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._tick())

    snapshot = controller.snapshot()
    assert snapshot["state"] == "standby"
    assert snapshot["messageKey"] == "standby"
    assert fake_daemon.instances == []
    assert controller._runtime is None


def test_controller_starts_when_supported_game_is_running(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    process = control.RunningSupportedProcess("BetterGI.exe", 1234, 1)
    monkeypatch.setattr(control, "scan_running_supported_processes", lambda: [process])
    monkeypatch.setattr(control, "current_process_session_id", lambda: 1)
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._tick())

    snapshot = controller.snapshot()
    assert snapshot["state"] == "running"
    assert snapshot["messageKey"] == "buffering"
    assert len(fake_daemon.instances) == 1
    assert fake_daemon.instances[0].started is True


def test_controller_does_not_record_main_desktop_for_child_session_game(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    process = control.RunningSupportedProcess("BetterGI.exe", 1234, 7)
    monkeypatch.setattr(control, "scan_running_supported_processes", lambda: [process])
    monkeypatch.setattr(control, "current_process_session_id", lambda: 1)
    monkeypatch.setattr(control.RecorderController, "_child_session_id", staticmethod(lambda: 7))
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._tick())

    snapshot = controller.snapshot()
    assert snapshot["state"] == "running"
    assert snapshot["messageKey"] == "sessionRecording"
    assert fake_daemon.instances == []
    assert controller._remote_active is True


def test_controller_uses_remote_mode_when_task_runs_in_desktop_session(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    plugin._runtime = types.SimpleNamespace(
        active_task_info=lambda: {"active": True, "executionSession": "child_session"}
    )
    monkeypatch.setattr(control, "scan_running_supported_processes", lambda: [])
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._tick())

    snapshot = controller.snapshot()
    assert snapshot["state"] == "running"
    assert snapshot["messageKey"] == "sessionRecording"
    assert fake_daemon.instances == []


def test_controller_stops_after_idle_grace_and_returns_to_standby(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    process = control.RunningSupportedProcess("BetterGI.exe", 1234, 1)
    running = {"processes": [process]}
    monkeypatch.setattr(
        control, "scan_running_supported_processes", lambda: list(running["processes"])
    )
    monkeypatch.setattr(control, "current_process_session_id", lambda: 1)
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._tick())
    runtime = fake_daemon.instances[0]
    assert controller.snapshot()["state"] == "running"

    # 进程刚退出：宽限期内保持缓冲，随后无触发源时卸载录屏进程并进入待命。
    running["processes"] = []
    controller._next_trigger_scan = 0.0
    controller._idle_since = time.monotonic()
    asyncio.run(controller._tick())
    assert runtime.stopped is False
    assert controller.snapshot()["state"] == "running"

    controller._next_trigger_scan = 0.0
    controller._idle_since = time.monotonic() - control.STANDBY_GRACE_SECONDS - 1.0
    asyncio.run(controller._tick())
    assert runtime.stopped is True
    snapshot = controller.snapshot()
    assert snapshot["state"] == "standby"
    assert snapshot["messageKey"] == "standby"
    assert controller._runtime is None


def test_worker_controller_starts_and_saves_replay_locally(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    monkeypatch.setattr(control.sys, "platform", "win32")
    plugin, replay_dir = _plugin_config(tmp_path, Enabled=True)
    controller = control.RecorderController(
        plugin, tmp_path / "recorder", worker=True
    )

    asyncio.run(controller._tick())
    assert controller.snapshot()["state"] == "running"
    assert len(fake_daemon.instances) == 1

    result = asyncio.run(controller.save_replay(notify=True))

    assert result is not None
    assert result.path == replay_dir / "replay_fake.mp4"
    assert result.archive_mode == "move"
    assert result.path.exists()


def test_controller_defers_to_legacy_recorder_when_service_yielded(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    plugin._owns_replay_service = False
    process = control.RunningSupportedProcess("BetterGI.exe", 1234, 1)
    monkeypatch.setattr(control, "scan_running_supported_processes", lambda: [process])
    monkeypatch.setattr(control, "current_process_session_id", lambda: 1)
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._tick())

    snapshot = controller.snapshot()
    assert snapshot["state"] == "standby"
    assert snapshot["messageKey"] == "legacyRecorder"
    assert fake_daemon.instances == []
    assert controller._runtime is None


def test_controller_defers_to_official_obs_replay_when_service_yielded(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    plugin._owns_replay_service = False
    plugin._replay_service_standby_key = "officialObsReplay"
    process = control.RunningSupportedProcess("BetterGI.exe", 1234, 1)
    monkeypatch.setattr(control, "scan_running_supported_processes", lambda: [process])
    monkeypatch.setattr(control, "current_process_session_id", lambda: 1)
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    asyncio.run(controller._tick())

    snapshot = controller.snapshot()
    assert snapshot["state"] == "standby"
    assert snapshot["messageKey"] == "officialObsReplay"
    assert fake_daemon.instances == []
    assert controller._runtime is None
    # 让出服务后即使被调用也不能保存本地回放。
    assert asyncio.run(controller.save_replay(notify=False)) is None

    # 官方 OBS 停用、BetterMas 重新接管后，下一次巡检应清除让位提示。
    plugin._owns_replay_service = True
    plugin._replay_service_standby_key = ""
    monkeypatch.setattr(control, "scan_running_supported_processes", lambda: [])
    asyncio.run(controller._tick())
    snapshot = controller.snapshot()
    assert snapshot["state"] == "standby"
    assert snapshot["messageKey"] == "standby"


def test_worker_controller_sends_notification_asynchronously(
    recorder_modules, monkeypatch, tmp_path
):
    _recorder, control = recorder_modules
    _install_fake_daemon(monkeypatch, control)
    monkeypatch.setattr(control.sys, "platform", "win32")
    plugin, replay_dir = _plugin_config(
        tmp_path, Enabled=True, AttachToNotification=True
    )
    replay_dir.mkdir(parents=True)
    calls = []

    class _NotifyPayload:
        def __init__(self, *, title, text, **kwargs):
            self.title = title
            self.text = text
            self.kwargs = kwargs

    class _Notify:
        @staticmethod
        async def send_global(payload, **options):
            calls.append((payload, options))
            return types.SimpleNamespace(succeeded=["test"], attempted=1, failed=[])

    notify_mod = types.ModuleType("auto_mas_core.notify")
    notify_mod.Notify = _Notify
    notify_mod.NotifyPayload = _NotifyPayload
    monkeypatch.setitem(sys.modules, "auto_mas_core.notify", notify_mod)
    controller = control.RecorderController(
        plugin, tmp_path / "recorder", worker=True
    )

    async def run():
        await controller._tick()
        result = await controller.save_replay(notify=True)
        # 通知异步发送，不阻塞 save_replay 返回。
        assert len(controller._notify_tasks) == 1
        await controller._drain_notifications(timeout=2.0)
        return result

    result = asyncio.run(run())

    assert result is not None
    assert len(calls) == 1
    payload, _options = calls[0]
    assert "replay_fake.mp4" in payload.text
    assert "失败历史记录" in payload.text
    assert str(result.path) not in payload.text


def test_restore_explorer_window_clears_topmost(recorder_modules, monkeypatch):
    _recorder, control = recorder_modules
    calls: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        control,
        "_set_explorer_window_topmost",
        lambda hwnd, topmost: calls.append((hwnd, topmost)) or True,
    )

    control._restore_explorer_window(4321)

    assert calls == [(4321, False)]


def test_daemon_save_replay_token_handshake_survives_consecutive_saves(
    recorder_modules, monkeypatch, tmp_path
):
    recorder, _control = recorder_modules
    daemon = recorder.DaemonRecorder(
        tmp_path / "data",
        recorder.RecorderOptions(buffer_seconds=4, segment_seconds=2, fps=30),
    )
    daemon.buffer_dir.mkdir(parents=True)
    daemon.ready_file.write_text("ok", encoding="utf-8")
    daemon._task = types.SimpleNamespace(done=lambda: False)
    tokens: list[str] = []

    async def fake_daemon():
        for _ in range(2):
            deadline = time.monotonic() + 3.0
            while not daemon.save_request.exists():
                assert time.monotonic() < deadline, "save.request timeout"
                await asyncio.sleep(0.01)
            token = daemon.save_request.read_text(encoding="utf-8").strip()
            tokens.append(token)
            daemon.save_ready.write_text(token, encoding="utf-8")
            deadline = time.monotonic() + 3.0
            while True:
                done_token = (
                    daemon.save_done.read_text(encoding="utf-8").strip()
                    if daemon.save_done.exists()
                    else ""
                )
                if done_token == token:
                    break
                assert time.monotonic() < deadline, "save.done timeout"
                await asyncio.sleep(0.01)
            for path in (daemon.save_request, daemon.save_ready, daemon.save_done):
                if path.exists():
                    path.unlink()
            daemon.save_ack.write_text(token, encoding="utf-8")

    def fake_merge(buffer_dir, output, buffer_seconds, fps, executable=None):
        output.write_bytes(b"mp4")
        return output

    monkeypatch.setattr(recorder, "_merge_for_options", fake_merge)

    async def run():
        sim = asyncio.create_task(fake_daemon())
        first = await daemon.save_replay(tmp_path / "out1")
        assert not daemon.save_ack.exists()
        second = await daemon.save_replay(tmp_path / "out2")
        await asyncio.wait_for(sim, 2.0)
        return first, second

    first, second = asyncio.run(run())

    assert first.is_file() and second.is_file()
    assert len(tokens) == 2 and tokens[0] != tokens[1]


def test_prune_recordings_cleans_snapshot_prefix(recorder_modules, tmp_path):
    recorder, _control = recorder_modules
    now = time.time()
    old = _recording(tmp_path / "snapshot_old.mp4", 10, now - 10 * 86400)
    fresh = _recording(tmp_path / "snapshot_new.mp4", 10, now)
    unrelated = _recording(tmp_path / "other_old.mp4", 10, now - 10 * 86400)

    removed = recorder.prune_recordings(
        tmp_path, mode="time", retention_days=2, now=now
    )

    assert old in removed
    assert fresh.exists()
    assert unrelated.exists()


def test_daemon_save_snapshot_names_with_prefix_and_reason(
    recorder_modules, monkeypatch, tmp_path
):
    recorder, _control = recorder_modules
    daemon = recorder.DaemonRecorder(
        tmp_path / "data",
        recorder.RecorderOptions(buffer_seconds=4, segment_seconds=2, fps=30),
    )
    daemon.buffer_dir.mkdir(parents=True)
    daemon.ready_file.write_text("ok", encoding="utf-8")
    daemon._task = types.SimpleNamespace(done=lambda: False)

    async def fake_daemon():
        deadline = time.monotonic() + 3.0
        while not daemon.save_request.exists():
            assert time.monotonic() < deadline, "save.request timeout"
            await asyncio.sleep(0.01)
        token = daemon.save_request.read_text(encoding="utf-8").strip()
        daemon.save_ready.write_text(token, encoding="utf-8")
        deadline = time.monotonic() + 3.0
        while True:
            done_token = (
                daemon.save_done.read_text(encoding="utf-8").strip()
                if daemon.save_done.exists()
                else ""
            )
            if done_token == token:
                break
            assert time.monotonic() < deadline, "save.done timeout"
            await asyncio.sleep(0.01)
        for path in (daemon.save_request, daemon.save_ready, daemon.save_done):
            if path.exists():
                path.unlink()
        daemon.save_ack.write_text(token, encoding="utf-8")

    def fake_merge(buffer_dir, output, buffer_seconds, fps, executable=None):
        output.write_bytes(b"mp4")
        return output

    monkeypatch.setattr(recorder, "_merge_for_options", fake_merge)

    async def run():
        sim = asyncio.create_task(fake_daemon())
        saved = await daemon.save_snapshot(
            tmp_path / "out", reason="../log error: 第 1 次"
        )
        await asyncio.wait_for(sim, 2.0)
        return saved

    saved = asyncio.run(run())

    assert saved.is_file()
    assert saved.name.startswith("snapshot_")
    assert saved.name.endswith(".mp4")
    assert "log-error" in saved.name
    assert "/" not in saved.name and "\\" not in saved.name and ":" not in saved.name


def test_controller_auto_snapshot_on_log_error(recorder_modules, monkeypatch, tmp_path):
    _recorder, control = recorder_modules
    _install_fake_daemon(monkeypatch, control)
    monkeypatch.setattr(control.sys, "platform", "win32")
    monkeypatch.setattr(control, "AUTO_SNAPSHOT_DELAY_SECONDS", 0.0)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    controller = control.RecorderController(plugin, tmp_path / "recorder", worker=True)

    async def run():
        await controller._tick()
        assert controller.snapshot()["state"] == "running"

        controller.on_log_error_line("[ERR] subtask failed")
        assert controller._auto_snapshot_task is not None
        await controller._auto_snapshot_task
        assert controller._auto_snapshot_count == 1
        assert controller.snapshot()["lastSnapshotPath"].endswith(
            "snapshot_fake_log-error.mp4"
        )
        assert controller.snapshot()["messageKey"] == "buffering"
        assert controller.snapshot()["lastPath"] == ""
        assert controller._last_failed is False

        # 冷却期内再次报错不触发。
        controller.on_log_error_line("[ERR] during cooldown")
        await asyncio.sleep(0.05)
        assert controller._auto_snapshot_count == 1

        # 跳过冷却后最多触发 3 次。
        controller._last_auto_snapshot_at = 0.0
        controller.on_log_error_line("[ERR] second")
        await controller._auto_snapshot_task
        controller._last_auto_snapshot_at = 0.0
        controller.on_log_error_line("[ERR] third")
        await controller._auto_snapshot_task
        assert controller._auto_snapshot_count == 3
        controller._last_auto_snapshot_at = 0.0
        controller.on_log_error_line("[ERR] fourth")
        await asyncio.sleep(0.05)
        assert controller._auto_snapshot_count == 3

        # 关闭开关后不再触发。
        plugin.config.Recorder.AutoSnapshotOnLogError = False
        controller._last_auto_snapshot_at = 0.0
        controller._auto_snapshot_count = 0
        controller.on_log_error_line("[ERR] disabled")
        await asyncio.sleep(0.05)
        assert controller._auto_snapshot_count == 0

    asyncio.run(run())


def test_log_error_line_classifier(recorder_modules):
    import importlib

    log_snapshot = importlib.import_module("bettermas.log_snapshot")
    assert log_snapshot.is_error_log_line(
        "[2025-08-13 10:00:00.000] [ERR] 任务执行异常"
    )
    assert log_snapshot.is_error_log_line("\x1b[31m[ERROR]\x1b[0m boom")
    assert not log_snapshot.is_error_log_line("[INF] 一切正常")
    assert log_snapshot.is_error_log_line("ERROR: failed to connect")
    assert not log_snapshot.is_error_log_line("0 errors found")
    assert log_snapshot.is_error_log_line("Traceback (most recent call last):")
    assert log_snapshot.is_error_log_line("MAS_STEP_FAIL: uid name detail")
    assert not log_snapshot.is_error_log_line("")


def test_log_watcher_only_dispatches_new_error_lines(recorder_modules, monkeypatch):
    import importlib

    log_snapshot = importlib.import_module("bettermas.log_snapshot")

    app_pkg = types.ModuleType("app")
    app_pkg.__path__ = []
    utils_pkg = types.ModuleType("app.utils")
    utils_pkg.__path__ = []
    common_pkg = types.ModuleType("app.utils.common")
    common_pkg.__path__ = []
    log_pkg = types.ModuleType("app.utils.common.log")
    log_pkg.__path__ = []
    monitor_mod = types.ModuleType("app.utils.common.log.monitor")

    class LogMonitor:
        def __init__(self, callback, *args, **kwargs):
            self.callback = callback

    monitor_mod.LogMonitor = LogMonitor
    for name, mod in (
        ("app", app_pkg),
        ("app.utils", utils_pkg),
        ("app.utils.common", common_pkg),
        ("app.utils.common.log", log_pkg),
        ("app.utils.common.log.monitor", monitor_mod),
    ):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(log_snapshot, "_patched_cls", None)

    assert log_snapshot.install_log_watcher() is True
    assert log_snapshot.install_log_watcher() is True

    seen: list[str] = []
    log_snapshot.set_log_error_sink(seen.append)

    async def host_callback(lines, latest_time):
        return None

    async def run():
        monitor = LogMonitor(host_callback)
        await monitor.callback(["[INF] start", "[ERR] first"], None)
        await monitor.callback(["[INF] start", "[ERR] first"], None)
        await monitor.callback(
            ["[INF] start", "[ERR] first", "[INF] more", "[ERROR] second"], None
        )

    try:
        asyncio.run(run())
    finally:
        log_snapshot.set_log_error_sink(None)

    assert seen == ["[ERR] first", "[ERROR] second"]


def test_auto_snapshot_preserves_buffer_for_immediate_failure_replay(
    recorder_modules, monkeypatch, tmp_path
):
    """快照不应清空滚动缓冲：快照完成后立即失败回放仍要能合并到快照前片段。"""
    recorder, control = recorder_modules
    monkeypatch.setattr(control.sys, "platform", "win32")
    monkeypatch.setattr(control, "AUTO_SNAPSHOT_DELAY_SECONDS", 0.0)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    controller = control.RecorderController(plugin, tmp_path / "recorder", worker=True)
    buffer_dir = tmp_path / "recorder" / "buffer-workers" / str(os.getpid())
    runtime = recorder.DaemonRecorder(
        tmp_path / "recorder",
        controller.options(),
        buffer_dir=buffer_dir,
    )
    runtime.buffer_dir.mkdir(parents=True)
    runtime.ready_file.write_text("ok", encoding="utf-8")
    runtime._task = types.SimpleNamespace(done=lambda: False)
    segment_a = runtime.buffer_dir / "seg_000001_1000.mp4"
    segment_b = runtime.buffer_dir / "seg_000002_2000.mp4"
    segment_a.write_bytes(b"a")
    segment_b.write_bytes(b"b")
    controller._runtime = runtime
    controller._state = "running"

    merges: list[list[str]] = []

    def fake_merge(buffer_dir_arg, output, buffer_seconds, fps, executable=None):
        merges.append(sorted(p.name for p in Path(buffer_dir_arg).glob("seg_*.mp4")))
        output.write_bytes(b"mp4")
        return output

    monkeypatch.setattr(recorder, "_merge_for_options", fake_merge)

    async def fake_daemon():
        for _ in range(2):
            deadline = time.monotonic() + 3.0
            while not runtime.save_request.exists():
                assert time.monotonic() < deadline, "save.request timeout"
                await asyncio.sleep(0.01)
            token = runtime.save_request.read_text(encoding="utf-8").strip()
            runtime.save_ready.write_text(token, encoding="utf-8")
            deadline = time.monotonic() + 3.0
            while True:
                done_token = (
                    runtime.save_done.read_text(encoding="utf-8").strip()
                    if runtime.save_done.exists()
                    else ""
                )
                if done_token == token:
                    break
                assert time.monotonic() < deadline, "save.done timeout"
                await asyncio.sleep(0.01)
            for path in (runtime.save_request, runtime.save_ready, runtime.save_done):
                if path.exists():
                    path.unlink()
            runtime.save_ack.write_text(token, encoding="utf-8")

    async def run():
        sim = asyncio.create_task(fake_daemon())
        controller.on_log_error_line("[ERR] subtask failed")
        assert controller._auto_snapshot_task is not None
        await controller._auto_snapshot_task
        snapshot_path = controller._last_snapshot_path
        assert snapshot_path is not None and snapshot_path.is_file()
        # 快照完成到失败回放之间没有新分段写入，快照前的滚动缓冲必须仍在。
        assert segment_a.is_file() and segment_b.is_file()
        result = await controller.save_replay(notify=False)
        await asyncio.wait_for(sim, 2.0)
        return snapshot_path, result

    snapshot_path, result = asyncio.run(run())

    assert result is not None
    assert result.path.is_file()
    assert snapshot_path.is_file()
    assert controller._last_snapshot_path == snapshot_path
    assert controller._last_path == result.path
    assert merges == [
        [segment_a.name, segment_b.name],
        [segment_a.name, segment_b.name],
    ]
    assert not list(buffer_dir.glob("seg_*.mp4"))


def test_auto_snapshot_resets_at_task_boundary(recorder_modules, monkeypatch, tmp_path):
    """同一 runtime 连续两轮任务：第二轮任务应重新获得完整的自动快照次数与冷却。"""
    _recorder, control = recorder_modules
    fake_daemon = _install_fake_daemon(monkeypatch, control)
    monkeypatch.setattr(control.sys, "platform", "win32")
    monkeypatch.setattr(control, "AUTO_SNAPSHOT_DELAY_SECONDS", 0.0)
    plugin, _replay_dir = _plugin_config(tmp_path, Enabled=True)
    task_info = {
        "active": True,
        "executionSession": "main",
        "taskId": "task-1",
        "startedAt": "2026-12-30T10:00:00+08:00",
        "taskSessionSeq": "1",
    }
    plugin._runtime = types.SimpleNamespace(active_task_info=lambda: dict(task_info))
    controller = control.RecorderController(plugin, tmp_path / "recorder")

    async def trigger_and_wait(line: str) -> None:
        controller.on_log_error_line(line)
        assert controller._auto_snapshot_task is not None
        await controller._auto_snapshot_task

    async def run():
        await controller._tick()
        assert controller.snapshot()["state"] == "running"
        assert len(fake_daemon.instances) == 1
        for _ in range(3):
            controller._last_auto_snapshot_at = 0.0
            await trigger_and_wait("[ERR] task-1 failure")
        assert controller._auto_snapshot_count == 3
        controller._last_auto_snapshot_at = 0.0
        controller.on_log_error_line("[ERR] task-1 over limit")
        await asyncio.sleep(0.05)
        assert controller._auto_snapshot_count == 3

        # 同一任务配置再次运行（taskId 不变，但任务会话序号/开始时间变化）也要重置。
        task_info["startedAt"] = "2026-12-30T10:05:00+08:00"
        task_info["taskSessionSeq"] = "2"
        await controller._tick()
        assert len(fake_daemon.instances) == 1
        assert controller.snapshot()["state"] == "running"
        assert controller._auto_snapshot_count == 0
        assert controller._last_auto_snapshot_at == 0.0

        await trigger_and_wait("[ERR] task-2 failure")
        assert controller._auto_snapshot_count == 1
        for _ in range(2):
            controller._last_auto_snapshot_at = 0.0
            await trigger_and_wait("[ERR] task-2 failure")
        assert controller._auto_snapshot_count == 3

    asyncio.run(run())


def test_auto_snapshot_rechecks_switch_before_saving(
    recorder_modules, monkeypatch, tmp_path
):
    """已排队的自动快照在延迟保存前关闭开关后不应再写入快照文件。"""
    _recorder, control = recorder_modules
    _install_fake_daemon(monkeypatch, control)
    monkeypatch.setattr(control.sys, "platform", "win32")
    monkeypatch.setattr(control, "AUTO_SNAPSHOT_DELAY_SECONDS", 0.05)
    plugin, replay_dir = _plugin_config(tmp_path, Enabled=True)
    controller = control.RecorderController(plugin, tmp_path / "recorder", worker=True)
    calls: list[str] = []
    original_save_snapshot = controller.save_snapshot

    async def spy_save_snapshot(*, reason: str = ""):
        calls.append(reason)
        return await original_save_snapshot(reason=reason)

    monkeypatch.setattr(controller, "save_snapshot", spy_save_snapshot)

    async def run():
        await controller._tick()
        assert controller.snapshot()["state"] == "running"
        controller.on_log_error_line("[ERR] about to disable")
        assert controller._auto_snapshot_task is not None
        plugin.config.Recorder.AutoSnapshotOnLogError = False
        await controller._auto_snapshot_task
        await asyncio.sleep(0.05)
        assert calls == []
        assert controller._last_snapshot_path is None
        assert not list(replay_dir.glob("snapshot_*.mp4"))

    asyncio.run(run())


def test_auto_snapshot_discards_queued_snapshot_after_task_switch(
    recorder_modules, monkeypatch, tmp_path
):
    """延迟快照绑定触发时任务范围：A 待保存时切到 B，应丢弃 A 且不吞掉 B 的报错。"""
    _recorder, control = recorder_modules
    _install_fake_daemon(monkeypatch, control)
    monkeypatch.setattr(control.sys, "platform", "win32")
    monkeypatch.setattr(control, "AUTO_SNAPSHOT_DELAY_SECONDS", 0.05)
    plugin, replay_dir = _plugin_config(tmp_path, Enabled=True)
    task_info = {
        "active": True,
        "executionSession": "main",
        "taskId": "task-1",
        "startedAt": "2026-12-30T10:00:00+08:00",
        "taskSessionSeq": "1",
    }
    plugin._runtime = types.SimpleNamespace(active_task_info=lambda: dict(task_info))
    controller = control.RecorderController(plugin, tmp_path / "recorder", worker=True)
    saved_scopes: list[str | None] = []
    original_save_snapshot = controller.save_snapshot

    async def spy_save_snapshot(*, reason: str = ""):
        saved_scopes.append(controller._auto_snapshot_task_scope())
        return await original_save_snapshot(reason=reason)

    monkeypatch.setattr(controller, "save_snapshot", spy_save_snapshot)

    async def run():
        await controller._tick()
        assert controller.snapshot()["state"] == "running"
        controller.on_log_error_line("[ERR] task A failed")
        task_a = controller._auto_snapshot_task
        assert task_a is not None
        first_scope = controller._pending_auto_snapshot_scope

        # A 的延迟保存期间切换到任务 B；B 的报错不能被 A 的挂起任务吞掉。
        task_info["startedAt"] = "2026-12-30T10:00:03+08:00"
        task_info["taskSessionSeq"] = "2"
        controller.on_log_error_line("[ERR] task B failed")
        task_b = controller._auto_snapshot_task
        assert task_b is not None and task_b is not task_a
        second_scope = controller._pending_auto_snapshot_scope
        assert second_scope != first_scope
        assert controller._auto_snapshot_count == 1

        await asyncio.gather(task_a, task_b)
        return second_scope

    second_scope = asyncio.run(run())

    assert saved_scopes == [second_scope]
    assert controller._last_snapshot_path is not None
    assert len(list(replay_dir.glob("snapshot_*.mp4"))) == 1
