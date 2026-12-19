"""材料图标：内置原神物品名 → 图标 ID 映射，运行时按需下载并缓存到插件数据目录。

图标素材来自公开的 Enka.Network UI 资源（``UI_ItemIcon_*.png`` / ``UI_AnimalIcon_*.png``）。
下载过的原图与缩略图会缓存在 ``<data_dir>/icons`` 下，后续读取不再联网；
拿不到图标（无映射或网络不可用）时由调用方显示文字占位，不影响汇总功能。
"""

from __future__ import annotations

import base64
import io
import json
import os
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable

_ICON_BASE_URL = "https://enka.network/ui/{icon_id}.png"
_MAP_FILE = Path(__file__).with_name("item_icons.json")
_MAP_LOCK = threading.Lock()
_MAP: dict[str, str] | None = None
_ABORT = threading.Event()
# 批量下载时的总时限，超时后剩余材料先用文字占位，下次读取再补
_PREFETCH_BUDGET_SECONDS = 25.0
_MISSING_TTL_SECONDS = 7 * 24 * 3600
_TRADITIONAL_SWAP = str.maketrans("毀橫殘師", "毁横残师")


def _load_map() -> dict[str, str]:
    global _MAP
    if _MAP is None:
        with _MAP_LOCK:
            if _MAP is None:
                try:
                    raw = json.loads(_MAP_FILE.read_text(encoding="utf-8"))
                    _MAP = {
                        str(name): str(icon)
                        for name, icon in (raw.items() if isinstance(raw, dict) else [])
                        if str(name).strip() and str(icon).strip()
                    }
                except Exception:
                    _MAP = {}
    return _MAP


def icon_id_for(name: str) -> str:
    """按材料名查找图标资源 ID；没有对应图标时返回空字符串。"""
    key = str(name or "").strip()
    if not key:
        return ""
    mapping = _load_map()
    icon = mapping.get(key)
    if icon:
        return icon
    normalized = key.translate(_TRADITIONAL_SWAP)
    if normalized != key:
        icon = mapping.get(normalized)
        if icon:
            return icon
    return ""


def _icons_root(data_dir: str | os.PathLike[str]) -> Path:
    return Path(data_dir) / "icons"


def icon_path(data_dir: str | os.PathLike[str], name: str) -> Path | None:
    icon_id = icon_id_for(name)
    if not icon_id:
        return None
    return _icons_root(data_dir) / f"{icon_id}.png"


def thumb_path(data_dir: str | os.PathLike[str], name: str) -> Path | None:
    icon_id = icon_id_for(name)
    if not icon_id:
        return None
    return _icons_root(data_dir) / "thumb" / f"{icon_id}.webp"


def _missing_marker(data_dir: str | os.PathLike[str], icon_id: str) -> Path:
    return _icons_root(data_dir) / "missing" / f"{icon_id}.missing"


def _is_recently_missing(data_dir: str | os.PathLike[str], icon_id: str) -> bool:
    try:
        marker = _missing_marker(data_dir, icon_id)
        return marker.is_file() and (time.time() - marker.stat().st_mtime) < _MISSING_TTL_SECONDS
    except OSError:
        return False


def _mark_missing(data_dir: str | os.PathLike[str], icon_id: str) -> None:
    try:
        marker = _missing_marker(data_dir, icon_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        pass


def _fetch_icon(target: Path, icon_id: str, timeout: float = 6.0) -> str:
    """下载单个图标：返回 ok / missing（资源站没有这张图）/ error（网络等问题）。"""
    try:
        request = urllib.request.Request(
            _ICON_BASE_URL.format(icon_id=icon_id),
            headers={"User-Agent": "Mozilla/5.0 (BetterMas log summary)"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(4 * 1024 * 1024)
        if len(data) < 64 or not data.startswith(b"\x89PNG"):
            return "missing"
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(target.suffix + f".{threading.get_ident()}.tmp")
        temp.write_bytes(data)
        os.replace(temp, target)
        return "ok"
    except urllib.error.HTTPError as exc:
        return "missing" if exc.code in (403, 404, 410) else "error"
    except Exception:
        return "error"


def ensure_icon(
    data_dir: str | os.PathLike[str],
    name: str,
    *,
    timeout: float = 6.0,
    allow_download: bool = True,
) -> Path | None:
    """返回缓存的原图路径；缓存缺失且允许联网时下载一次。"""
    raw = icon_path(data_dir, name)
    if raw is None:
        return None
    try:
        if raw.is_file() and raw.stat().st_size > 64:
            return raw
    except OSError:
        pass
    if not allow_download:
        return None
    icon_id = icon_id_for(name)
    if not icon_id:
        return None
    if _is_recently_missing(data_dir, icon_id):
        return None
    status = _fetch_icon(raw, icon_id, timeout=timeout)
    if status == "ok":
        return raw
    if status == "missing":
        _mark_missing(data_dir, icon_id)
    return None


def _ensure_thumb(raw: Path, thumb: Path) -> bool:
    try:
        if thumb.is_file() and thumb.stat().st_size > 32:
            return True
        from PIL import Image  # type: ignore

        with Image.open(raw) as image:
            rgba = image.convert("RGBA")
            rgba.thumbnail((72, 72), Image.LANCZOS)
            thumb.parent.mkdir(parents=True, exist_ok=True)
            temp = thumb.with_suffix(f".{threading.get_ident()}.tmp")
            rgba.save(temp, format="WEBP", quality=86, method=4)
            os.replace(temp, thumb)
        return True
    except Exception:
        return False


def icon_data_uri(data_dir: str | os.PathLike[str], name: str) -> str:
    """给设置页卡片用的缩略图 data URI；拿不到图标返回空字符串（不联网）。"""
    raw = icon_path(data_dir, name)
    if raw is None or not raw.is_file():
        return ""
    thumb = thumb_path(data_dir, name)
    try:
        if thumb is not None and _ensure_thumb(raw, thumb):
            encoded = base64.b64encode(thumb.read_bytes()).decode("ascii")
            return f"data:image/webp;base64,{encoded}"
        encoded = base64.b64encode(raw.read_bytes()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    except OSError:
        return ""


def prefetch_icons(
    data_dir: str | os.PathLike[str],
    names: Iterable[str],
    *,
    max_workers: int = 16,
    budget_seconds: float = _PREFETCH_BUDGET_SECONDS,
) -> int:
    """批量补齐缺失图标；首次下载失败（断网 / 被拦截）时立刻放弃，避免拖慢读取。"""
    pending: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for name in names:
        icon_id = icon_id_for(name)
        if not icon_id or icon_id in seen:
            continue
        seen.add(icon_id)
        raw = _icons_root(data_dir) / f"{icon_id}.png"
        try:
            if raw.is_file() and raw.stat().st_size > 64:
                continue
        except OSError:
            pass
        if _is_recently_missing(data_dir, icon_id):
            continue
        pending.append((raw, icon_id))
    if not pending:
        return 0

    _ABORT.clear()
    deadline = time.monotonic() + max(1.0, float(budget_seconds))
    downloaded = 0
    lock = threading.Lock()

    def _work(pair: tuple[Path, str]) -> None:
        nonlocal downloaded
        raw, icon_id = pair
        if _ABORT.is_set() or time.monotonic() > deadline:
            return
        status = _fetch_icon(raw, icon_id, timeout=6.0)
        with lock:
            if status == "ok":
                downloaded += 1
            elif status == "missing":
                _mark_missing(data_dir, icon_id)
            elif status == "error" and downloaded == 0:
                # 网络异常且没有任何成功：多半是网络不可用，停止后续请求
                _ABORT.set()

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(pending)))) as pool:
        list(pool.map(_work, pending))
    return downloaded