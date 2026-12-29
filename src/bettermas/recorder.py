"""内置轻录屏后端的构建、分段缓冲与片段合并。"""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from auto_mas_core.host.utils import ProcessRunner, get_logger

logger = get_logger("BetterMas")

_PACKAGE_DIR = Path(__file__).resolve().parent
_VENDOR_DIR = _PACKAGE_DIR / "vendor" / "light_recorder"
_SOURCE_FILES = ("Capture.cs", "Media.cs", "Sound.cs", "Merge.cs", "Headless.cs")


class RecorderError(RuntimeError):
    """内置录屏后端无法启动或保存视频。"""


def _require_cv2() -> Any:
    """延迟加载 OpenCV：仅在读取 / 合并视频时需要，不阻塞插件导入。"""
    try:
        import cv2
    except ImportError as exc:
        raise RecorderError(
            "缺少 OpenCV 依赖（opencv-python），无法读取或合并录屏"
        ) from exc
    return cv2


_RESOLUTION_HEIGHTS = {
    "original": 0,
    "1440p": 1440,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
}


def resolution_max_height(resolution: str) -> int:
    """返回分辨率预设对应的最大画面高度，0 表示原始分辨率。"""
    return max(0, int(_RESOLUTION_HEIGHTS.get(resolution, 0)))


CAPTURE_MODE_FULLSCREEN = "fullscreen"
CAPTURE_MODE_WINDOW = "window"
CAPTURE_MODES = frozenset({CAPTURE_MODE_FULLSCREEN, CAPTURE_MODE_WINDOW})

BUFFER_SECONDS_OPTIONS = (60, 180, 300, 600)
BUFFER_SECONDS_MIN = BUFFER_SECONDS_OPTIONS[0]
BUFFER_SECONDS_MAX = BUFFER_SECONDS_OPTIONS[-1]

FPS_OPTIONS = (30, 60, 90, 120)


def normalize_fps(value: Any) -> int:
    """规范化录制帧率：仅保留 30/60/90/120 档位，旧档位或其他值回退 30。"""
    try:
        fps = int(round(float(value)))
    except (TypeError, ValueError):
        return FPS_OPTIONS[0]
    return fps if fps in FPS_OPTIONS else FPS_OPTIONS[0]


def normalize_capture_mode(value: Any) -> str:
    """规范化录制范围配置值，未知值回退为全屏。"""
    mode = str(value or "").strip().lower()
    return mode if mode in CAPTURE_MODES else CAPTURE_MODE_FULLSCREEN


def normalize_buffer_seconds(value: Any) -> int:
    """规范化缓冲时长：仅保留 1/3/5/10 分钟档位（60/180/300/600 秒）。

    旧配置的 30-240 秒档位就近迁移到新档位，等距时取较长档（如 120→180、240→300）。
    """
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return BUFFER_SECONDS_MIN
    if not math.isfinite(seconds):
        return BUFFER_SECONDS_MIN
    return min(
        BUFFER_SECONDS_OPTIONS,
        key=lambda option: (abs(option - seconds), -option),
    )


def _capture_args(capture_mode: str, window_processes: tuple[str, ...] = ()) -> list[str]:
    """生成控制录制范围的无界面录制器参数。"""
    mode = normalize_capture_mode(capture_mode)
    args = ["--capture-mode", mode]
    names = tuple(
        str(name).strip() for name in (window_processes or ()) if str(name).strip()
    )
    if mode == CAPTURE_MODE_WINDOW and names:
        args.extend(["--window-processes", ",".join(names)])
    return args


def _source_digest() -> str:
    digest = hashlib.sha256()
    for name in _SOURCE_FILES:
        source = _VENDOR_DIR / name
        if not source.is_file():
            raise RecorderError(f"内置录屏源码不完整：缺少 {name}")
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


@dataclass(frozen=True)
class RecorderOptions:
    buffer_seconds: int = 60
    segment_seconds: int = 8
    fps: int = 30
    resolution: str = "original"
    capture_mode: str = CAPTURE_MODE_FULLSCREEN
    window_processes: tuple[str, ...] = ()
    show_cursor: bool = True
    record_system_audio: bool = False
    hardware_encoding: bool = True


@dataclass(frozen=True)
class ReplayResult:
    path: Path
    archive_mode: Literal["copy", "move"]


_RECORDING_PREFIXES = ("replay_", "snapshot_", "test_")
_RECORDING_SUFFIXES = {".mp4", ".mkv", ".mov", ".ts"}


def _safe_recording_reason(reason: Any) -> str:
    """把快照原因清洗成文件名安全片段（只保留字母、数字、中文、下划线与连字符）。"""
    text = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "-", str(reason or "").strip())
    return text.strip("-_")[:24].strip("-_")


def prune_recordings(
    directory: Path,
    *,
    mode: str,
    retention_days: int | None = None,
    max_bytes: int | None = None,
    now: float | None = None,
    protected: tuple[Path, ...] = (),
) -> list[Path]:
    """按保留天数或总容量清理最老的录像文件，仅处理本插件生成的录像。"""
    if mode not in {"time", "size"}:
        return []
    root = Path(directory)
    try:
        if not root.is_dir():
            return []
        protected_paths = {
            os.path.normcase(os.path.abspath(str(Path(item))))
            for item in protected
        }
        entries: list[tuple[Path, os.stat_result]] = []
        for candidate in root.iterdir():
            try:
                name = candidate.name.lower()
                if (
                    not name.startswith(_RECORDING_PREFIXES)
                    or candidate.suffix.lower() not in _RECORDING_SUFFIXES
                    or not candidate.is_file()
                ):
                    continue
                entries.append((candidate, candidate.stat()))
            except OSError:
                continue
    except OSError:
        return []
    entries.sort(key=lambda item: (item[1].st_mtime, item[0].name.lower()))
    deleted: list[Path] = []
    if mode == "time":
        if retention_days is None:
            return []
        cutoff = (time.time() if now is None else float(now)) - max(1, int(retention_days)) * 86400
        for path, stat_result in entries:
            if os.path.normcase(os.path.abspath(str(path))) in protected_paths:
                continue
            if stat_result.st_mtime >= cutoff:
                continue
            try:
                path.unlink()
                deleted.append(path)
                logger.info("bettermas: 自动清理过期录屏 %s", path.name)
            except OSError:
                continue
        return deleted
    if max_bytes is None or max_bytes <= 0:
        return []
    total = sum(int(stat_result.st_size) for _path, stat_result in entries)
    for path, stat_result in entries:
        if total <= max_bytes:
            break
        if os.path.normcase(os.path.abspath(str(path))) in protected_paths:
            continue
        try:
            path.unlink()
        except OSError:
            continue
        total -= int(stat_result.st_size)
        deleted.append(path)
        logger.info("bettermas: 自动清理最老录屏 %s", path.name)
    return deleted


def _compiler_candidates() -> list[Path]:
    windows = Path(os.environ.get("WINDIR", r"C:\Windows"))
    names = ("Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
    names32 = ("Microsoft.NET", "Framework", "v4.0.30319", "csc.exe")
    candidates = [windows.joinpath(*names), windows.joinpath(*names32)]
    found = shutil.which("csc.exe") or shutil.which("csc")
    if found:
        candidates.append(Path(found))
    return candidates


def find_compiler() -> Path | None:
    for candidate in _compiler_candidates():
        if candidate.is_file():
            return candidate
    return None


async def compile_cli(target_root: Path) -> Path:
    """用 Windows 自带的 .NET Framework 编译器从内置源码构建无界面录制器。"""
    if sys.platform != "win32":
        raise RecorderError("内置录屏仅支持 Windows")
    compiler = find_compiler()
    if compiler is None:
        raise RecorderError("未找到 .NET Framework 4.x 编译器 csc.exe")
    digest = _source_digest()
    output_dir = target_root / "bin"
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "LightRecorderCli.exe"
    marker = output_dir / "LightRecorderCli.sha256"
    try:
        if (
            output.is_file()
            and output.stat().st_size > 0
            and marker.is_file()
            and marker.read_text(encoding="utf-8").strip() == digest
        ):
            return output
    except OSError:
        pass
    temp = output.with_name("LightRecorderCli.build.exe")
    try:
        if temp.exists():
            temp.unlink()
    except OSError:
        pass
    sources = [str(_VENDOR_DIR / name) for name in _SOURCE_FILES]
    result = await ProcessRunner.run_process(
        str(compiler),
        "/nologo",
        "/target:exe",
        "/platform:x64",
        "/unsafe",
        "/optimize+",
        "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll",
        f"/out:{temp}",
        *sources,
        timeout=60,
    )
    if result.returncode != 0 or not temp.is_file() or temp.stat().st_size <= 0:
        detail = (result.stderr or result.stdout or f"退出码 {result.returncode}").strip()
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise RecorderError(f"内置录屏源码编译失败：{detail}")
    if output.exists():
        output.unlink()
    temp.replace(output)
    try:
        marker.write_text(digest, encoding="utf-8")
    except OSError:
        pass
    logger.info(f"内置录屏已从内置源码编译完成: {output}")
    return output


async def ensure_executable(data_dir: Path) -> Path:
    """返回可直接执行的 LightRecorderCli，必要时从内置源码编译并缓存。"""
    return await compile_cli(data_dir)


def _video_probe(path: Path) -> tuple[int, float, int, int]:
    """读取片段帧数、帧率与画面尺寸；无法打开时返回 0。"""
    cv2 = _require_cv2()
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            return 0, 0.0, 0, 0
        frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        return frames, fps, width, height
    finally:
        capture.release()


def collect_recent_segments(
    buffer_dir: Path, buffer_seconds: int, fallback_fps: int
) -> list[Path]:
    """按时间顺序挑选覆盖最近 buffer_seconds 秒的分段。"""
    files = sorted(buffer_dir.glob("seg_*.mp4"), key=lambda p: p.name)
    if not files:
        return []
    durations: list[tuple[Path, float]] = []
    for path in files:
        frames, fps, _width, _height = _video_probe(path)
        if frames <= 0:
            continue
        effective_fps = fps if fps > 0 else float(fallback_fps)
        duration = frames / max(1.0, effective_fps)
        if duration <= 0:
            continue
        durations.append((path, duration))
    if not durations:
        return []
    selected: list[Path] = []
    total = 0.0
    for path, duration in reversed(durations):
        selected.append(path)
        total += duration
        if total >= max(0.2, float(buffer_seconds)):
            break
    selected.reverse()
    return selected


def _target_video_size(segments: list[Path]) -> tuple[int, int] | None:
    """取最近一段有效片段的分辨率，窗口模式切换目标后仍保持清晰度。"""
    for segment in reversed(segments):
        frames, _fps, width, height = _video_probe(segment)
        if frames > 0 and width > 0 and height > 0:
            return width, height
    return None


def _try_native_merge(
    executable: Path, segments: list[Path], temp: Path, timeout: float
) -> bool:
    """调用内置 C# 合并器；成功时保留视频音轨并返回 True，失败则回退 OpenCV。"""
    command = [
        str(executable),
        "--merge",
        str(temp),
        *(str(Path(segment)) for segment in segments),
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
    except Exception as exc:  # noqa: BLE001 - 合并器异常时回退到 OpenCV 合并
        logger.warning("bettermas: 内置录屏原生合并失败，回退 OpenCV：%s", exc)
        return False
    if result.returncode == 0 and temp.is_file() and temp.stat().st_size > 0:
        return True
    detail = (result.stderr or result.stdout or f"退出码 {result.returncode}").strip()
    logger.warning("bettermas: 内置录屏原生合并失败，回退 OpenCV：%s", detail)
    try:
        if temp.exists():
            temp.unlink()
    except OSError:
        pass
    return False


def merge_video_segments(
    segments: list[Path],
    output: Path,
    fps: int,
    *,
    executable: Path | None = None,
    native_timeout: float = 600.0,
) -> Path:
    """把分段片段按顺序合并为一个 MP4 文件；优先透传原始视频/音轨，必要时缩放并回退 OpenCV。"""
    if not segments:
        raise RecorderError("没有可合并的录屏片段")
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(output.stem + ".tmp.mp4")
    for path in (temp, output):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass

    if executable is not None:
        try:
            if _try_native_merge(Path(executable), segments, temp, native_timeout):
                out_frames, out_fps, out_w, out_h = _video_probe(temp)
                if out_frames > 0 and out_fps > 0 and out_w > 0 and out_h > 0:
                    os.replace(temp, output)
                    return output
                logger.warning("bettermas: 原生合并结果无效，回退 OpenCV 合并")
        except Exception as exc:  # noqa: BLE001 - 原生合并校验失败时回退
            logger.warning("bettermas: 原生合并结果校验失败，回退 OpenCV：%s", exc)
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass

    cv2 = _require_cv2()
    writer: Any = None
    size: tuple[int, int] | None = _target_video_size(segments)
    frames = 0
    try:
        for segment in segments:
            capture = cv2.VideoCapture(str(segment))
            if not capture.isOpened():
                capture.release()
                continue
            while True:
                ok, frame = capture.read()
                if not ok or frame is None or frame.size == 0:
                    break
                height, width = frame.shape[:2]
                if size is None:
                    size = (width, height)
                if writer is None:
                    writer = cv2.VideoWriter(
                        str(temp),
                        cv2.VideoWriter_fourcc(*"mp4v"),
                        float(fps),
                        size,
                    )
                    if not writer.isOpened():
                        raise RecorderError("无法创建合并后的视频文件")
                if (width, height) != size:
                    shrinking = width * height > size[0] * size[1]
                    frame = cv2.resize(
                        frame,
                        size,
                        interpolation=cv2.INTER_AREA if shrinking else cv2.INTER_LINEAR,
                    )
                writer.write(frame)
                frames += 1
            capture.release()
    finally:
        if writer is not None:
            writer.release()
    if frames <= 0 or not temp.is_file() or temp.stat().st_size <= 0:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise RecorderError("录屏片段中没有可用画面")
    os.replace(temp, output)
    out_frames, out_fps, out_w, out_h = _video_probe(output)
    if out_frames <= 0 or out_fps <= 0 or out_w <= 0 or out_h <= 0:
        raise RecorderError("合并后的录屏文件无效")
    return output


async def record_once(
    executable: Path,
    output: Path,
    *,
    seconds: float,
    fps: int,
    resolution: str,
    capture_mode: str = CAPTURE_MODE_FULLSCREEN,
    window_processes: tuple[str, ...] = (),
    show_cursor: bool,
    record_system_audio: bool = False,
    hardware_encoding: bool,
) -> Path:
    """调用无界面录制器录制一段测试视频。"""
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        if output.exists():
            output.unlink()
    except OSError:
        pass
    try:
        result = await ProcessRunner.run_process(
            str(executable),
            "--output",
            str(output),
            "--seconds",
            f"{seconds:.2f}",
            "--fps",
            str(fps),
            "--max-height",
            str(resolution_max_height(resolution)),
            *_capture_args(capture_mode, window_processes),
            "--cursor",
            "1" if show_cursor else "0",
            "--system-audio",
            "1" if record_system_audio else "0",
            "--hw",
            "1" if hardware_encoding else "0",
            timeout=float(seconds) + 25,
        )
    except TimeoutError as exc:
        raise RecorderError("测试录制超时") from exc
    if result.returncode != 0 or not output.is_file() or output.stat().st_size <= 0:
        detail = (result.stderr or result.stdout or f"退出码 {result.returncode}").strip()
        raise RecorderError(detail or "内置录屏未能生成视频")
    frames, fps_value, _w, _h = _video_probe(output)
    if frames <= 0 or fps_value <= 0:
        raise RecorderError("内置录屏生成的文件无法读取")
    return output


class DaemonRecorder:
    """管理一个持续分段录制的无界面内置录屏进程。"""

    def __init__(
        self,
        data_dir: Path,
        options: RecorderOptions,
        *,
        buffer_dir: Path | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.options = options
        self.buffer_dir = (
            Path(buffer_dir) if buffer_dir is not None else data_dir / "buffer"
        )
        self.replays_dir = data_dir / "replays"
        self.ready_file = self.buffer_dir / "ready"
        self.stop_request = self.buffer_dir / "stop.request"
        self.save_request = self.buffer_dir / "save.request"
        self.save_ready = self.buffer_dir / "save.ready"
        self.save_done = self.buffer_dir / "save.done"
        self.save_ack = self.buffer_dir / "save.ack"
        self.error_file = self.buffer_dir / "error.txt"
        self._task: asyncio.Task | None = None
        self._save_lock: asyncio.Lock | None = None
        self._error: str = ""
        self._exe: Path | None = None

    def _save_mutex(self) -> asyncio.Lock:
        if self._save_lock is None:
            self._save_lock = asyncio.Lock()
        return self._save_lock

    @staticmethod
    def _write_control(path: Path, text: str) -> None:
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)

    def _read_control(self, path: Path) -> str:
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            pass
        return ""

    @property
    def running(self) -> bool:
        return (
            self._task is not None
            and not self._task.done()
            and self.ready_file.is_file()
        )

    def is_alive(self) -> bool:
        return self._task is not None and not self._task.done()

    def _read_error_file(self) -> str:
        try:
            if self.error_file.is_file():
                return self.error_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            pass
        return ""

    def consume_error(self) -> str:
        """读取后台录制进程的错误信息，不抛出。"""
        detail = self._read_error_file()
        if self._task is not None:
            if self._task.done():
                if self._task.cancelled():
                    detail = detail or "内置录屏进程已停止"
                else:
                    exc = self._task.exception()
                    if exc is not None:
                        detail = detail or f"{type(exc).__name__}: {exc}"
                    else:
                        try:
                            result = self._task.result()
                        except Exception as error:  # pragma: no cover - defensive
                            detail = detail or str(error)
                        else:
                            if result.returncode != 0:
                                detail = detail or (
                                    result.stderr or result.stdout or f"退出码 {result.returncode}"
                                ).strip()
                            elif not detail:
                                detail = "内置录屏进程已退出"
        return detail or "内置录屏进程已退出"

    async def start(self) -> None:
        if sys.platform != "win32":
            raise RecorderError("内置录屏仅支持 Windows")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.replays_dir.mkdir(parents=True, exist_ok=True)
        if self.buffer_dir.exists():
            shutil.rmtree(self.buffer_dir, ignore_errors=True)
        self.buffer_dir.mkdir(parents=True, exist_ok=True)
        executable = await ensure_executable(self.data_dir)
        self._exe = executable
        segment = max(2, min(self.options.segment_seconds, self.options.buffer_seconds))
        args = (
            "--daemon",
            "--dir",
            str(self.buffer_dir),
            "--seconds",
            str(self.options.buffer_seconds),
            "--segment-seconds",
            str(segment),
            "--fps",
            str(self.options.fps),
            "--max-height",
            str(resolution_max_height(self.options.resolution)),
            *_capture_args(
                self.options.capture_mode, self.options.window_processes
            ),
            "--cursor",
            "1" if self.options.show_cursor else "0",
            "--system-audio",
            "1" if self.options.record_system_audio else "0",
            "--hw",
            "1" if self.options.hardware_encoding else "0",
        )
        self._task = asyncio.create_task(
            ProcessRunner.run_process(
                str(executable),
                *args,
                timeout=7 * 24 * 3600,
                if_merge_std=True,
            ),
            name="light-recorder-process",
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 12.0
        while loop.time() < deadline:
            if self.ready_file.is_file():
                return
            if self._task.done():
                detail = self.consume_error()
                raise RecorderError(detail)
            await asyncio.sleep(0.1)
        await self.stop()
        raise RecorderError("内置录屏启动超时")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            try:
                self.stop_request.parent.mkdir(parents=True, exist_ok=True)
                self.stop_request.write_text("stop", encoding="utf-8")
            except OSError:
                pass
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=7.0)
            except TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            except asyncio.CancelledError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise
            except Exception:
                pass
        elif task is not None:
            # 吸收后台任务异常，避免停止流程出现未取回异常。
            try:
                task.exception()
            except (asyncio.CancelledError, Exception):
                pass
        shutil.rmtree(self.buffer_dir, ignore_errors=True)

    async def save_replay(self, output_dir: Path | None = None) -> Path:
        """让后台进程收尾当前分段，并将最近 buffer_seconds 秒合并为单个 MP4。"""
        return await self._flush_buffer(
            output_dir, prefix="replay", clear_segments=True
        )

    async def save_snapshot(
        self, output_dir: Path | None = None, *, reason: str = ""
    ) -> Path:
        """保存最近缓冲为快照文件（``snapshot_`` 前缀），不参与失败回放的归档。

        快照不是任务结束时的最终回放，必须保留滚动缓冲分段：否则快照完成到任务失败之间
        若没有新分段写入，失败回放会缺少快照前的画面，甚至因缓冲为空而保存失败。
        旧分段交由后台录制进程按缓冲时长自动裁剪（依赖 `vendor/light_recorder/Headless.cs`
        按 `startMs` 的时间裁剪逻辑；升级录制器时需保持该清理逻辑，避免旧分段长期堆积）。
        """
        return await self._flush_buffer(
            output_dir, prefix="snapshot", reason=reason, clear_segments=False
        )

    async def _flush_buffer(
        self,
        output_dir: Path | None = None,
        *,
        prefix: str = "replay",
        reason: str = "",
        clear_segments: bool = True,
    ) -> Path:
        if not self.running:
            raise RecorderError(self.consume_error() if self._task is not None else "内置录屏尚未启动")
        target_dir = Path(output_dir) if output_dir is not None else self.replays_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        safe_reason = _safe_recording_reason(reason)
        output = target_dir / (
            f"{prefix}_{stamp}" + (f"_{safe_reason}" if safe_reason else "") + ".mp4"
        )
        async with self._save_mutex():
            # 每次保存使用唯一 token 握手：save.request / save.ready / save.done / save.ack
            # 都携带同一 token，避免连续保存时上一轮清理尚未结束就删掉新的握手文件。
            token = f"{time.time_ns()}-{os.getpid()}"
            for path in (
                self.save_request,
                self.save_ready,
                self.save_done,
                self.save_ack,
            ):
                try:
                    if path.exists():
                        path.unlink()
                except OSError:
                    pass
            request_written = False
            try:
                self._write_control(self.save_request, token)
                request_written = True
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 12.0
                while loop.time() < deadline:
                    if self._read_control(self.save_ready) == token:
                        break
                    if self._task is None or self._task.done():
                        raise RecorderError(self.consume_error())
                    await asyncio.sleep(0.05)
                else:
                    raise RecorderError("等待内置录屏保存片段超时")
                output = await asyncio.to_thread(
                    _merge_for_options,
                    self.buffer_dir,
                    output,
                    self.options.buffer_seconds,
                    self.options.fps,
                    self._exe,
                )
                if clear_segments:
                    # 合并成功后清空缓冲分段；此时后台进程正等待 save.done，不会写入新分段。
                    for segment in self.buffer_dir.glob("seg_*.mp4"):
                        try:
                            segment.unlink()
                        except OSError:
                            pass
                return output
            finally:
                if request_written:
                    await self._finish_save_handshake(token)

    async def _finish_save_handshake(self, token: str) -> None:
        """写入带 token 的完成信号，并等待 daemon 清理握手文件后确认。"""
        try:
            self._write_control(self.save_done, token)
        except OSError:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while loop.time() < deadline:
            if self._read_control(self.save_ack) == token:
                try:
                    if self.save_ack.exists():
                        self.save_ack.unlink()
                except OSError:
                    pass
                return
            if self._task is None or self._task.done() or self.stop_request.exists():
                return
            await asyncio.sleep(0.03)
        logger.warning("bettermas: 等待内置录屏确认保存握手超时")


def _merge_for_options(
    buffer_dir: Path,
    output: Path,
    buffer_seconds: int,
    fps: int,
    executable: Path | None = None,
) -> Path:
    segments = collect_recent_segments(buffer_dir, buffer_seconds, fps)
    if not segments:
        raise RecorderError("缓冲中还没有可用的录屏片段")
    return merge_video_segments(segments, output, fps, executable=executable)