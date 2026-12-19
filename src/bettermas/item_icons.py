"""材料图标：按游戏从公开资源下载并缓存物品图标。

原神物品优先使用内置名称 → 资源 ID 映射（Snap.Hutao / Enka.Network），映射缺失或其他游戏
通过 B 站 BWIKI（``wiki.biligame.com``）按游戏分站和物品中文名解析物品页面中的图标原图，
支持原神、崩坏：星穹铁道、明日方舟、重返未来：1999、绝区零、鸣潮、终末地、蔚蓝档案、星塔旅人
等分站。下载过的原图与缩略图缓存在 ``<data_dir>/icons`` 下，后续读取不再联网；拿不到图标
（无映射或网络不可用）时由调用方显示文字占位，不影响汇总功能。
"""

from __future__ import annotations

import base64
import hashlib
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
_BWIKI_BASE = "https://wiki.biligame.com/"
_BWIKI_IMAGE_HOST = "https://patchwiki.biligame.com/"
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

# 游戏 / 脚本别名 → B 站 BWIKI 分站路径
_GAME_WIKIS: dict[str, str] = {
    "ys": "ys",
    "原神": "ys",
    "genshin": "ys",
    "bettergi": "ys",
    "better-genshin-impact": "ys",
    "sr": "sr",
    "hsr": "sr",
    "starrail": "sr",
    "honkaistarrail": "sr",
    "星穹铁道": "sr",
    "崩坏：星穹铁道": "sr",
    "崩坏:星穹铁道": "sr",
    "m7a": "sr",
    "三月七": "sr",
    "march7th": "sr",
    "arknights": "arknights",
    "明日方舟": "arknights",
    "maa": "arknights",
    "maaassistantarknights": "arknights",
    "reverse1999": "reverse1999",
    "重返未来：1999": "reverse1999",
    "重返未来1999": "reverse1999",
    "重返未来": "reverse1999",
    "1999": "reverse1999",
    "m9a": "reverse1999",
    "zzz": "zzz",
    "绝区零": "zzz",
    "zzzod": "zzz",
    "绝区零一条龙": "zzz",
    "wutheringwaves": "wutheringwaves",
    "鸣潮": "wutheringwaves",
    "whimbox": "wutheringwaves",
    "okww": "wutheringwaves",
    "zmd": "zmd",
    "终末地": "zmd",
    "明日方舟：终末地": "zmd",
    "明日方舟终末地": "zmd",
    "maaend": "zmd",
    "endfield": "zmd",
    "ba": "ba",
    "蔚蓝档案": "ba",
    "碧蓝档案": "ba",
    "bluearchive": "ba",
    "baah": "ba",
    "stellasora": "stellasora",
    "星塔旅人": "stellasora",
    "mss": "stellasora",
}
_GAME_WIKI_ITEMS = tuple(
    sorted(_GAME_WIKIS.items(), key=lambda item: -len(item[0]))
)
_GENERIC_WIKI_SKIP = ("maafw", "通用")
# 没有游戏提示时依次尝试的 BWIKI 分站
_FALLBACK_WIKIS = (
    "ys",
    "sr",
    "arknights",
    "reverse1999",
    "zzz",
    "wutheringwaves",
    "zmd",
    "ba",
    "stellasora",
)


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
    """按材料名查找原神图标资源 ID；没有对应图标时返回空字符串。"""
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


def _wiki_slug(hint: str) -> str:
    """把游戏名 / 脚本名 / 软件标识解析成 BWIKI 分站 slug；未识别时返回空字符串。"""
    text = str(hint or "").strip().lower()
    if not text or any(token in text for token in _GENERIC_WIKI_SKIP):
        return ""
    for alias, slug in _GAME_WIKI_ITEMS:
        if alias in text:
            return slug
    return ""


def _icons_root(data_dir: str | os.PathLike[str]) -> Path:
    return Path(data_dir) / "icons"


def _name_key(name: str) -> str:
    return hashlib.sha1(str(name or "").strip().encode("utf-8")).hexdigest()[:20]


def _wiki_icon_path(data_dir: str | os.PathLike[str], name: str, slug: str) -> Path:
    return _icons_root(data_dir) / "wiki" / slug / f"{_name_key(name)}.png"


def _wiki_thumb_path(data_dir: str | os.PathLike[str], name: str, slug: str) -> Path:
    return _icons_root(data_dir) / "wiki" / slug / "thumb" / f"{_name_key(name)}.webp"


def _valid_icon_file(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        return path.is_file() and path.stat().st_size > 64
    except OSError:
        return False


def icon_path(
    data_dir: str | os.PathLike[str], name: str, *, wiki: str = ""
) -> Path | None:
    slug = _wiki_slug(wiki)
    if slug in ("", "ys"):
        icon_id = icon_id_for(name)
        if icon_id:
            return _icons_root(data_dir) / f"{icon_id}.png"
    if slug:
        return _wiki_icon_path(data_dir, name, slug)
    for candidate in _FALLBACK_WIKIS:
        path = _wiki_icon_path(data_dir, name, candidate)
        if _valid_icon_file(path):
            return path
    return None


def thumb_path(
    data_dir: str | os.PathLike[str], name: str, *, wiki: str = ""
) -> Path | None:
    slug = _wiki_slug(wiki)
    if slug in ("", "ys"):
        icon_id = icon_id_for(name)
        if icon_id:
            return _icons_root(data_dir) / "thumb" / f"{icon_id}.webp"
    if slug:
        return _wiki_thumb_path(data_dir, name, slug)
    for candidate in _FALLBACK_WIKIS:
        if _valid_icon_file(_wiki_icon_path(data_dir, name, candidate)):
            return _wiki_thumb_path(data_dir, name, candidate)
    return None


def _missing_marker(data_dir: str | os.PathLike[str], key: str) -> Path:
    return (
        _icons_root(data_dir)
        / "missing"
        / f"{key}.v{_MISSING_MARKER_VERSION}.missing"
    )


def _marker_recent(marker: Path) -> bool:
    try:
        return marker.is_file() and (time.time() - marker.stat().st_mtime) < _MISSING_TTL_SECONDS
    except OSError:
        return False


def _touch_marker(marker: Path) -> None:
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        pass


def _is_recently_missing(data_dir: str | os.PathLike[str], icon_id: str) -> bool:
    return _marker_recent(_missing_marker(data_dir, icon_id))


def _mark_missing(data_dir: str | os.PathLike[str], icon_id: str) -> None:
    _touch_marker(_missing_marker(data_dir, icon_id))


def _wiki_missing_key(name: str, slug: str) -> str:
    return f"wiki-{slug}-{_name_key(name)}"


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


def _fetch_text(url: str, *, timeout: float, referer: str) -> tuple[str, str]:
    headers = {"User-Agent": _USER_AGENT, "Referer": referer}
    for attempt in range(2):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read(4 * 1024 * 1024).decode("utf-8", "replace"), "ok"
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
    return "", "error"


def _bwiki_alt_rank(alt: str, name: str) -> int:
    if alt == name + ".png":
        return 0
    if alt == name:
        return 1
    if alt.endswith(name + ".png"):
        return 2
    if alt.endswith("-" + name) or alt.endswith(" " + name):
        return 3
    return 99


def _bwiki_tag_image_url(tag: str) -> str:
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
        return ""
    return candidate


def _extract_bwiki_image(text: str, name: str) -> str:
    best: tuple[tuple[int, int], str] | None = None
    for tag in _IMG_TAG_RE.findall(text):
        rank = _bwiki_alt_rank(_html_attr(tag, "alt"), name)
        if rank == 99:
            continue
        url = _bwiki_tag_image_url(tag)
        if not url:
            continue
        score = (rank, 1 if "/thumb/" in url else 0)
        if best is None or score < best[0]:
            best = (score, url)
    return best[1] if best else ""


def _bwiki_search_title(slug: str, name: str, *, timeout: float) -> tuple[str, str]:
    query = urllib.parse.urlencode(
        {
            "action": "query",
            "list": "search",
            "srsearch": name,
            "format": "json",
            "srlimit": "8",
        }
    )
    url = f"{_BWIKI_BASE}{slug}/api.php?{query}"
    text, status = _fetch_text(
        url, timeout=timeout, referer=f"{_BWIKI_BASE}{slug}/"
    )
    if status != "ok":
        return "", status
    try:
        payload = json.loads(text)
    except Exception:
        return "", "error"
    for item in payload.get("query", {}).get("search", []) or []:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        if title == name or title.rsplit("/", 1)[-1].strip() == name:
            return title, "ok"
    return "", "missing"


def _bwiki_icon_url(slug: str, name: str, timeout: float = 10.0) -> tuple[str, str]:
    """从指定游戏 BWIKI 的物品页面解析图标地址，返回 (url, status)。"""
    title = str(name or "").strip()
    if not slug or not title:
        return "", "missing"
    base = f"{_BWIKI_BASE}{slug}/"
    page_text, page_status = _fetch_text(
        base + urllib.parse.quote(title, safe="/"),
        timeout=timeout,
        referer=base,
    )
    if page_status == "error":
        return "", "error"
    if page_status == "ok":
        url = _extract_bwiki_image(page_text, title)
        if url:
            return url, "ok"

    # 页面路径不存在或页面里没有同名图标（例如「道具/星声」）时用搜索定位真实词条
    found_title, search_status = _bwiki_search_title(slug, title, timeout=timeout)
    if search_status == "error":
        return "", "error"
    if search_status == "ok" and found_title and found_title != title:
        page_text, page_status = _fetch_text(
            base + urllib.parse.quote(found_title, safe="/"),
            timeout=timeout,
            referer=base,
        )
        if page_status == "error":
            return "", "error"
        if page_status == "ok":
            item_name = found_title.rsplit("/", 1)[-1].strip() or title
            url = _extract_bwiki_image(page_text, item_name)
            if url:
                return url, "ok"
    return "", "missing"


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


def _download_icon_url(
    target: Path, url: str, *, timeout: float, referer: str = ""
) -> str:
    headers = {"User-Agent": _USER_AGENT}
    if referer:
        headers["Referer"] = referer
    for attempt in range(2):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = response.read(4 * 1024 * 1024)
            return _store_icon(target, data)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404, 410):
                return "missing"
            if exc.code >= 500 and attempt == 0:
                time.sleep(0.3)
                continue
            return "error"
        except Exception as exc:
            # Cloudflare / CDN 偶发读取超时，重试一次通常就能拿到
            if _is_timeout_error(exc) and attempt == 0:
                continue
            return "error"
    return "error"


def _fetch_wiki_icon(
    target: Path, name: str, slug: str, timeout: float = 10.0
) -> str:
    url, status = _bwiki_icon_url(slug, name, timeout=timeout)
    if status != "ok" or not url:
        return status
    return _download_icon_url(
        target,
        url,
        timeout=timeout,
        referer=f"{_BWIKI_BASE}{slug}/",
    )


def _fetch_icon(
    target: Path, icon_id: str, name: str = "", timeout: float = 10.0
) -> str:
    """下载原神图标：直连源 + BWIKI 原神分站，返回 ok / missing / error。"""
    saw_missing = False
    saw_error = False
    for url in _icon_urls(icon_id):
        status = _download_icon_url(target, url, timeout=timeout)
        if status == "ok":
            return "ok"
        if status == "missing":
            saw_missing = True
        else:
            saw_error = True
    if name:
        status = _fetch_wiki_icon(target, name, "ys", timeout=timeout)
        if status == "ok":
            return "ok"
        if status == "missing":
            saw_missing = True
        else:
            saw_error = True
    # 一个源明确没有、另一个源网络失败时按 error 处理，避免把可能存在的图标长期标成缺失
    return "missing" if saw_missing and not saw_error else "error"


def _resolve_icon(
    data_dir: str | os.PathLike[str],
    name: str,
    *,
    timeout: float = 10.0,
    allow_download: bool = True,
    wiki: str = "",
) -> tuple[Path | None, str]:
    key = str(name or "").strip()
    if not key:
        return None, "missing"
    slug = _wiki_slug(wiki)

    # 原神内置映射：保留旧缓存路径与 Hutao / Enka 快速直连源
    if slug in ("", "ys"):
        icon_id = icon_id_for(key)
        if icon_id:
            raw = _icons_root(data_dir) / f"{icon_id}.png"
            if _valid_icon_file(raw):
                return raw, "ok"
            if not allow_download:
                return None, "missing"
            marker = _missing_marker(data_dir, icon_id)
            if _marker_recent(marker):
                return None, "missing"
            status = _fetch_icon(raw, icon_id, name=key, timeout=timeout)
            if status == "ok":
                return raw, "ok"
            if status == "missing":
                _touch_marker(marker)
            return None, status

    # 已知游戏：按对应 BWIKI 分站查找
    if slug:
        raw = _wiki_icon_path(data_dir, key, slug)
        if _valid_icon_file(raw):
            return raw, "ok"
        if not allow_download:
            return None, "missing"
        marker = _missing_marker(data_dir, _wiki_missing_key(key, slug))
        if _marker_recent(marker):
            return None, "missing"
        status = _fetch_wiki_icon(raw, key, slug, timeout=timeout)
        if status == "ok":
            return raw, "ok"
        if status == "missing":
            _touch_marker(marker)
        return None, status

    # 没有游戏提示：先命中任意分站的已有缓存，否则依次尝试各分站
    for candidate in _FALLBACK_WIKIS:
        raw = _wiki_icon_path(data_dir, key, candidate)
        if _valid_icon_file(raw):
            return raw, "ok"
    if not allow_download:
        return None, "missing"
    marker = _missing_marker(data_dir, f"wiki-all-{_name_key(key)}")
    if _marker_recent(marker):
        return None, "missing"
    statuses: list[str] = []
    for candidate in _FALLBACK_WIKIS:
        raw = _wiki_icon_path(data_dir, key, candidate)
        status = _fetch_wiki_icon(raw, key, candidate, timeout=timeout)
        if status == "ok":
            return raw, "ok"
        statuses.append(status)
        if status == "error":
            break
    status = "missing" if statuses and all(item == "missing" for item in statuses) else "error"
    if status == "missing":
        _touch_marker(marker)
    return None, status


def ensure_icon(
    data_dir: str | os.PathLike[str],
    name: str,
    *,
    timeout: float = 10.0,
    allow_download: bool = True,
    wiki: str = "",
) -> Path | None:
    """返回缓存的原图路径；缓存缺失且允许联网时下载一次。"""
    raw, _ = _resolve_icon(
        data_dir,
        name,
        timeout=timeout,
        allow_download=allow_download,
        wiki=wiki,
    )
    return raw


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


def icon_data_uri(
    data_dir: str | os.PathLike[str], name: str, *, wiki: str = ""
) -> str:
    """给设置页卡片用的缩略图 data URI；拿不到图标返回空字符串（不联网）。"""
    raw = icon_path(data_dir, name, wiki=wiki)
    if raw is None or not raw.is_file():
        return ""
    thumb = thumb_path(data_dir, name, wiki=wiki)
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
    names: Iterable[str | tuple[str, str]],
    *,
    max_workers: int = 10,
    budget_seconds: float = _PREFETCH_BUDGET_SECONDS,
    wiki: str = "",
) -> int:
    """批量补齐缺失图标；首次下载失败（断网 / 被拦截）时立刻放弃，避免拖慢读取。

    ``names`` 可以是材料名字符串，也可以是 ``(材料名, 游戏/软件提示)`` 元组。
    """
    pending: list[tuple[str, str]] = []
    seen: set[tuple[str, ...]] = set()
    for entry in names:
        if isinstance(entry, (tuple, list)) and len(entry) >= 2:
            name = str(entry[0] or "").strip()
            hint = str(entry[1] or "").strip()
        else:
            name = str(entry or "").strip()
            hint = str(wiki or "").strip()
        if not name:
            continue
        slug = _wiki_slug(hint)
        if slug in ("", "ys"):
            icon_id = icon_id_for(name)
            if icon_id:
                if _valid_icon_file(_icons_root(data_dir) / f"{icon_id}.png"):
                    continue
                if _marker_recent(_missing_marker(data_dir, icon_id)):
                    continue
                dedup_key = ("icon", icon_id)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                pending.append((name, hint))
                continue
        if slug:
            if _valid_icon_file(_wiki_icon_path(data_dir, name, slug)):
                continue
            if _marker_recent(_missing_marker(data_dir, _wiki_missing_key(name, slug))):
                continue
            dedup_key = ("wiki", slug, name)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            pending.append((name, hint))
            continue
        if any(
            _valid_icon_file(_wiki_icon_path(data_dir, name, candidate))
            for candidate in _FALLBACK_WIKIS
        ):
            continue
        if _marker_recent(_missing_marker(data_dir, f"wiki-all-{_name_key(name)}")):
            continue
        dedup_key = ("auto", name)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        pending.append((name, hint))
    if not pending:
        return 0

    _ABORT.clear()
    deadline = time.monotonic() + max(1.0, float(budget_seconds))
    downloaded = 0
    lock = threading.Lock()

    def _work(pair: tuple[str, str]) -> None:
        nonlocal downloaded
        name, hint = pair
        if _ABORT.is_set() or time.monotonic() > deadline:
            return
        raw, status = _resolve_icon(
            data_dir,
            name,
            timeout=10.0,
            allow_download=True,
            wiki=hint,
        )
        with lock:
            if status == "ok" and raw is not None:
                downloaded += 1
            elif status == "error" and downloaded == 0:
                # 网络异常且没有任何成功：多半是网络不可用，停止后续请求
                _ABORT.set()

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(pending)))) as pool:
        list(pool.map(_work, pending))
    return downloaded