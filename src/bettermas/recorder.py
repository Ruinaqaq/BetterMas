"""内置轻录屏后端的构建、分段缓冲与片段合并。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cv2
from auto_mas_core.host.utils import ProcessRunner, get_logger

logger = get_logger("BetterMas")

_PACKAGE_DIR = Path(__file__).resolve().parent
_VENDOR_DIR = _PACKAGE_DIR / "vendor" / "light_recorder"
_SOURCE_FILES = ("Capture.cs", "Media.cs", "Sound.cs", "Headless.cs")


class RecorderError(RuntimeError):
    """内置录屏后端无法启动或保存视频。"""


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
    buffer_seconds: int = 30
    segment_seconds: int = 8
    fps: int = 30
    resolution: str = "original"
    show_cursor: bool = True
    hardware_encoding: bool = True


@dataclass(frozen=True)
class ReplayResult:
    path: Path
    archive_mode: Literal["copy", "move"]


_RECORDING_PREFIXES = ("replay_", "test_")
_RECORDING_SUFFIXES = {".mp4", ".mkv", ".mov", ".ts"}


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


def merge_video_segments(
    segments: list[Path], output: Path, fps: int
) -> Path:
    """把分段片段按顺序重编码为一个 MP4 文件。"""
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
    writer: cv2.VideoWriter | None = None
    size: tuple[int, int] | None = None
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
                if writer is None:
                    size = (width, height)
                    writer = cv2.VideoWriter(
                        str(temp),
                        cv2.VideoWriter_fourcc(*"mp4v"),
                        float(fps),
                        size,
                    )
                    if not writer.isOpened():
                        raise RecorderError("无法创建合并后的视频文件")
                if (width, height) != size:
                    continue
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
    show_cursor: bool,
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
            "--cursor",
            "1" if show_cursor else "0",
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
        self.error_file = self.buffer_dir / "error.txt"
        self._task: asyncio.Task | None = None
        self._error: str = ""
        self._exe: Path | None = None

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
            "--cursor",
            "1" if self.options.show_cursor else "0",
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
        if not self.running:
            raise RecorderError(self.consume_error() if self._task is not None else "内置录屏尚未启动")
        target_dir = Path(output_dir) if output_dir is not None else self.replays_dir
        for path in (self.save_request, self.save_ready, self.save_done):
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        output = target_dir / f"replay_{stamp}.mp4"
        try:
            self.save_request.write_text("save", encoding="utf-8")
        except OSError as exc:
            raise RecorderError(f"无法请求内置录屏保存片段：{exc}") from exc
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 12.0
        while loop.time() < deadline:
            if self.save_ready.is_file():
                break
            if self._task is None or self._task.done():
                raise RecorderError(self.consume_error())
            await asyncio.sleep(0.05)
        else:
            raise RecorderError("等待内置录屏保存片段超时")
        try:
            output = await asyncio.to_thread(
                _merge_for_options,
                self.buffer_dir,
                output,
                self.options.buffer_seconds,
                self.options.fps,
            )
            # 合并成功后清空缓冲分段；此时后台进程正等待 save.done，不会写入新分段。
            for segment in self.buffer_dir.glob("seg_*.mp4"):
                try:
                    segment.unlink()
                except OSError:
                    pass
            return output
        finally:
            try:
                self.save_done.write_text("done", encoding="utf-8")
            except OSError:
                pass


def _merge_for_options(buffer_dir: Path, output: Path, buffer_seconds: int, fps: int) -> Path:
    segments = collect_recent_segments(buffer_dir, buffer_seconds, fps)
    if not segments:
        raise RecorderError("缓冲中还没有可用的录屏片段")
    return merge_video_segments(segments, output, fps)