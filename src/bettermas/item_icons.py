"""材料图标：内置原神物品名 → 图标 ID 映射，运行时按需下载并缓存到插件数据目录。

图标素材优先来自 Snap.Hutao 公开静态资源站（``api.snaphutaorp.org/static/raw``，覆盖较新的
6.x 物品）和 Enka.Network UI 资源（``UI_ItemIcon_*.png`` / ``UI_AnimalIcon_*.png``），
两者都缺失时回退到 B 站原神 Wiki（BWIKI，按物品中文名解析页面中的图标原图）。
下载过的原图与缩略图会缓存在 ``<data_dir>/icons`` 下，后续读取不再联网；拿不到图标
（无映射或网络不可用）时由调用方显示文字占位，不影响汇总功能。
"""

from __future__ import annotations

import base64
import html
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable

_HUTAO_ITEM_ICON_URL = "https://api.snaphutaorp.org/static/raw/ItemIcon/{icon_id}.png"
_ENKA_UI_URL = "https://enka.network/ui/{icon_id}.png"
_BWIKI_PAGE_URL = "https://wiki.biligame.com/ys/"
_BWIKI_IMAGE_HOST = "https://patchwiki.biligame.com/"
_BWIKI_REFERER = "https://wiki.biligame.com/ys/"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.I)
_MAP_FILE = Path(__file__).with_name("item_icons.json")
_MAP_LOCK = threading.Lock()
_MAP: dict[str, str] | None = None
_ABORT = threading.Event()
# 批量下载时的总时限，超时后剩余材料先用文字占位，下次读取再补
_PREFETCH_BUDGET_SECONDS = 30.0
_MISSING_TTL_SECONDS = 7 * 24 * 3600
# 增加新图标源后递增，旧的 missing 标记自动失效，便于补回之前 404 的图标
_MISSING_MARKER_VERSION = 4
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
    return (
        _icons_root(data_dir)
        / "missing"
        / f"{icon_id}.v{_MISSING_MARKER_VERSION}.missing"
    )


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


def _icon_urls(icon_id: str) -> tuple[str, ...]:
    """按优先级返回直链下载地址：Snap.Hutao（物品图标优先），其次 Enka。"""
    enka = _ENKA_UI_URL.format(icon_id=icon_id)
    if icon_id.startswith("UI_ItemIcon_"):
        return (_HUTAO_ITEM_ICON_URL.format(icon_id=icon_id), enka)
    return (enka,)


def _is_timeout_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return isinstance(exc, TimeoutError) or "timed out" in text or "timeout" in text


def _html_attr(tag: str, name: str) -> str:
    match = re.search(
        r"""\b%s\s*=\s*(?:"([^"]*)"|'([^']*)')""" % re.escape(name),
        tag,
        re.I,
    )
    if not match:
        return ""
    value = match.group(1) if match.group(1) is not None else match.group(2)
    return html.unescape(value or "")


def _bwiki_icon_url(name: str, timeout: float = 10.0) -> tuple[str, str]:
    """从 B 站原神 Wiki 的物品页面解析图标原图地址，返回 (url, status)。"""
    title = str(name or "").strip()
    if not title:
        return "", "missing"
    page_url = _BWIKI_PAGE_URL + urllib.parse.quote(title)
    headers = {"User-Agent": _USER_AGENT, "Referer": _BWIKI_REFERER}
    text = ""
    for attempt in range(2):
        try:
            request = urllib.request.Request(page_url, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                text = response.read(4 * 1024 * 1024).decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404, 410):
                return "", "missing"
            if exc.code >= 500 and attempt == 0:
                time.sleep(0.3)
                continue
            return "", "error"
        except Exception as exc:
            if _is_timeout_error(exc) and attempt == 0:
                continue
            return "", "error"
    if not text:
        return "", "missing"

    best: tuple[tuple[int, int], str] | None = None
    for tag in _IMG_TAG_RE.findall(text):
        alt = _html_attr(tag, "alt")
        if alt == title + ".png":
            rank = 0
        elif alt == title:
            rank = 1
        else:
            continue
        candidate = ""
        srcset = _html_attr(tag, "srcset").strip()
        if srcset:
            parts = srcset.split(",")[0].strip().split()
            if parts:
                candidate = parts[0]
        if candidate.startswith("//"):
            candidate = "https:" + candidate
        if not candidate or "/thumb/" in candidate:
            src = _html_attr(tag, "src")
            if src.startswith("//"):
                src = "https:" + src
            if src and "/thumb/" not in src:
                candidate = src
            elif not candidate:
                candidate = src
        if not candidate.startswith(_BWIKI_IMAGE_HOST):
            continue
        score = (rank, 1 if "/thumb/" in candidate else 0)
        if best is None or score < best[0]:
            best = (score, candidate)
    if best is None:
        return "", "missing"
    return best[1], "ok"


def _store_icon(target: Path, data: bytes) -> str:
    """校验并写入图标缓存（WebP 自动转换为 PNG），返回 ok / missing / error。"""
    is_png = data.startswith(b"\x89PNG")
    is_webp = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if len(data) < 64 or not (is_png or is_webp):
        return "missing"
    if not is_png:
        # 部分源提供 WebP，缓存仍统一保存为 PNG 以兼容后续读取
        try:
            from PIL import Image  # type: ignore

            with Image.open(io.BytesIO(data)) as image:
                buffer = io.BytesIO()
                image.convert("RGBA").save(buffer, format="PNG")
                data = buffer.getvalue()
        except Exception:
            return "error"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(
            target.suffix + f".{threading.get_ident()}.tmp"
        )
        temp.write_bytes(data)
        os.replace(temp, target)
    except OSError:
        return "error"
    return "ok"


def _fetch_icon(
    target: Path, icon_id: str, name: str = "", timeout: float = 10.0
) -> str:
    """下载单个图标：返回 ok / missing（所有源都没有）/ error（网络等问题）。"""
    saw_missing = False
    saw_error = False
    headers = {"User-Agent": _USER_AGENT}
    for url in _icon_urls(icon_id):
        for attempt in range(2):
            try:
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    data = response.read(4 * 1024 * 1024)
                status = _store_icon(target, data)
                if status == "ok":
                    return "ok"
                if status == "missing":
                    saw_missing = True
                    break
                saw_error = True
                break
            except urllib.error.HTTPError as exc:
                if exc.code in (403, 404, 410):
                    saw_missing = True
                    break
                saw_error = True
                if exc.code >= 500 and attempt == 0:
                    time.sleep(0.3)
                    continue
                break
            except Exception as exc:
                saw_error = True
                # Cloudflare / CDN 偶发读取超时，重试一次通常就能拿到
                if _is_timeout_error(exc) and attempt == 0:
                    continue
                break

    if name:
        bwiki_url, page_status = _bwiki_icon_url(name, timeout=timeout)
        if page_status == "missing":
            saw_missing = True
        elif page_status == "error":
            saw_error = True
        elif bwiki_url:
            headers = {"User-Agent": _USER_AGENT, "Referer": _BWIKI_REFERER}
            for attempt in range(2):
                try:
                    request = urllib.request.Request(bwiki_url, headers=headers)
                    with urllib.request.urlopen(request, timeout=timeout) as response:
                        data = response.read(4 * 1024 * 1024)
                    status = _store_icon(target, data)
                    if status == "ok":
                        return "ok"
                    if status == "missing":
                        saw_missing = True
                        break
                    saw_error = True
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code in (403, 404, 410):
                        saw_missing = True
                        break
                    saw_error = True
                    if exc.code >= 500 and attempt == 0:
                        time.sleep(0.3)
                        continue
                    break
                except Exception as exc:
                    saw_error = True
                    if _is_timeout_error(exc) and attempt == 0:
                        continue
                    break

    # 一个源明确没有、另一个源网络失败时按 error 处理，避免把可能存在的图标长期标成缺失
    return "missing" if saw_missing and not saw_error else "error"


def ensure_icon(
    data_dir: str | os.PathLike[str],
    name: str,
    *,
    timeout: float = 10.0,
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
    status = _fetch_icon(raw, icon_id, name=name, timeout=timeout)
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
    max_workers: int = 10,
    budget_seconds: float = _PREFETCH_BUDGET_SECONDS,
) -> int:
    """批量补齐缺失图标；首次下载失败（断网 / 被拦截）时立刻放弃，避免拖慢读取。"""
    pending: list[tuple[Path, str, str]] = []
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
        pending.append((raw, icon_id, str(name).strip()))
    if not pending:
        return 0

    _ABORT.clear()
    deadline = time.monotonic() + max(1.0, float(budget_seconds))
    downloaded = 0
    lock = threading.Lock()

    def _work(pair: tuple[Path, str, str]) -> None:
        nonlocal downloaded
        raw, icon_id, name = pair
        if _ABORT.is_set() or time.monotonic() > deadline:
            return
        status = _fetch_icon(raw, icon_id, name=name, timeout=10.0)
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